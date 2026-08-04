"""Project-Her: a licensed, evidence-producing orchestration layer for VOForge.

Project-Her does not relicense model weights, stock voices, references, or
generated assets.  Instead, every project declares those boundaries alongside
the selected model and voice revisions, then records them in each render run.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Dict, List, Mapping, Optional

from . import __version__
from .audio import artifact_record, sha256_file
from .backends import BACKENDS
from .core import check_consent, load_lines, plan, render, validate
from .evidence import canonical_source_sha256


PROJECT_HER_SCHEMA_VERSION = 1
PROJECT_HER_VERSION = "0.1.0"
INTENDED_USES = {"evaluation", "non-commercial", "commercial"}
SECRET_KEYS = {
    "apikey", "token", "password", "secret", "clientsecret", "accesskey",
    "refreshtoken", "privatekey",
}
SELECTOR_KEYS = {
    "voice": "voice",
    "ref": "ref",
    "refText": "ref_text",
    "voiceId": "voice_id",
    "lang": "lang",
    "tone": "tone",
    "style": "style",
    "styleDegree": "styledegree",
    "rate": "rate",
    "pitch": "pitch",
    "volume": "volume",
}

BACKEND_CAPABILITIES: Dict[str, Dict[str, Any]] = {
    "edge": {"local": False, "network": True, "clones": False, "styles": False, "ext": "mp3"},
    "azure": {"local": False, "network": True, "clones": False, "styles": True, "ext": "mp3"},
    "xtts": {"local": True, "network": "first-model-download", "clones": True, "styles": False, "ext": "wav"},
    "f5": {"local": True, "network": "first-model-download", "clones": True, "styles": False, "ext": "wav"},
    "kokoro": {"local": True, "network": "first-model-download", "clones": False, "styles": False, "ext": "wav"},
    "elevenlabs": {"local": False, "network": True, "clones": True, "styles": False, "ext": "mp3"},
    "fake": {"local": True, "network": False, "clones": False, "styles": True, "ext": "mp3", "testingOnly": True},
}


class ProjectHerError(ValueError):
    """A Project-Her project is invalid or cannot be safely executed."""


def _canonical_json(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _json_hash(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value)).hexdigest()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _secret_paths(value: Any, prefix: str = "") -> List[str]:
    found: List[str] = []
    if isinstance(value, Mapping):
        for key, child in value.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            normalized_key = "".join(
                character for character in str(key).lower() if character.isalnum()
            )
            if normalized_key in SECRET_KEYS:
                found.append(path)
            found.extend(_secret_paths(child, path))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            found.extend(_secret_paths(child, f"{prefix}[{index}]"))
    return found


def _is_sha256(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(character in "0123456789abcdefABCDEF" for character in value)
    )


def project_her_capabilities() -> Dict[str, Any]:
    """Return stable, side-effect-free backend and policy capabilities."""

    return {
        "name": "Project-Her",
        "version": PROJECT_HER_VERSION,
        "schemaVersion": PROJECT_HER_SCHEMA_VERSION,
        "voforgeVersion": __version__,
        "backends": [
            {"name": name, **BACKEND_CAPABILITIES[name]}
            for name in sorted(BACKEND_CAPABILITIES)
        ],
        "intendedUses": sorted(INTENDED_USES),
        "licenseBoundary": (
            "The Project-Her harness license does not replace model, checkpoint, "
            "voice, reference, service, or generated-asset licenses."
        ),
        "mcp": {"transport": "stdio", "renderDefault": "disabled"},
    }


class ProjectHerHarness:
    """Load, validate, plan, and render one root-confined Project-Her project."""

    def __init__(self, config_path: Path, config: Mapping[str, Any]):
        self.config_path = Path(config_path).resolve()
        self.root = self.config_path.parent
        self.config: Dict[str, Any] = dict(config)
        # validate() hashes every cloned reference; cache per input fingerprint
        self._validation_cache: Optional[tuple] = None

    @classmethod
    def load(cls, config_path: os.PathLike) -> "ProjectHerHarness":
        path = Path(config_path).resolve()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except OSError as exc:
            raise ProjectHerError(f"cannot read project config: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise ProjectHerError(f"project config is not valid JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise ProjectHerError("project config must be a JSON object")
        return cls(path, data)

    def _resolve(self, value: Any, label: str, *, must_exist: bool = False) -> Path:
        if not isinstance(value, str) or not value.strip():
            raise ProjectHerError(f"{label} must be a non-empty relative path")
        portable_paths = (PurePosixPath(value), PureWindowsPath(value))
        if any(path.is_absolute() or ".." in path.parts for path in portable_paths):
            raise ProjectHerError(f"{label} must be relative to the project directory")
        candidate = (self.root / value).resolve()
        try:
            candidate.relative_to(self.root)
        except ValueError as exc:
            raise ProjectHerError(f"{label} escapes the project directory: {value}") from exc
        if must_exist and not candidate.is_file():
            raise ProjectHerError(f"{label} does not exist: {value}")
        return candidate

    @property
    def intended_use(self) -> str:
        return str(self.config.get("intendedUse", ""))

    @property
    def backend_name(self) -> str:
        model = self.config.get("model")
        return str(model.get("backend", "")) if isinstance(model, dict) else ""

    @property
    def lines_path(self) -> Path:
        return self._resolve(self.config.get("lines"), "lines", must_exist=True)

    @property
    def output_dir(self) -> Path:
        output = self.config.get("output")
        value = output.get("directory", "out") if isinstance(output, dict) else "out"
        return self._resolve(value, "output.directory")

    def _license_problems(self, value: Any, label: str, enforce_use: bool = True) -> List[str]:
        if not isinstance(value, dict):
            return [f"{label} must be an object"]
        problems: List[str] = []
        if not isinstance(value.get("id"), str) or not value["id"].strip():
            problems.append(f"{label}.id must be a non-empty license identifier")
        if not isinstance(value.get("source"), str) or not value["source"].strip():
            problems.append(f"{label}.source must identify the governing terms")
        uses = value.get("allowedUses")
        if enforce_use:
            if not isinstance(uses, list) or not uses:
                problems.append(f"{label}.allowedUses must be a non-empty array")
            else:
                unknown = sorted(set(map(str, uses)) - INTENDED_USES)
                if unknown:
                    problems.append(f"{label}.allowedUses has unknown values {unknown}")
                if self.intended_use not in uses:
                    problems.append(
                        f"{label} does not allow intended use {self.intended_use!r}"
                    )
        return problems

    def _voice_cast(self) -> Dict[str, Dict[str, Any]]:
        voices = self.config.get("voices")
        if not isinstance(voices, dict):
            raise ProjectHerError("voices must be an object")
        cast: Dict[str, Dict[str, Any]] = {}
        for voice_id, profile in voices.items():
            if not isinstance(profile, dict):
                raise ProjectHerError(f"voices.{voice_id} must be an object")
            selector = profile.get("selector")
            if not isinstance(selector, dict):
                raise ProjectHerError(f"voices.{voice_id}.selector must be an object")
            unknown = sorted(set(selector) - set(SELECTOR_KEYS))
            if unknown:
                raise ProjectHerError(f"voices.{voice_id}.selector has unknown keys {unknown}")
            spec = {SELECTOR_KEYS[key]: value for key, value in selector.items()}
            if "ref" in spec:
                spec["ref"] = str(self._resolve(spec["ref"], f"voices.{voice_id}.selector.ref", must_exist=True))
            consent = profile.get("consent", {})
            if isinstance(consent, dict):
                spec["consent"] = consent.get("granted") is True
            cast[str(voice_id)] = spec
        return cast

    def _validation_fingerprint(self) -> str:
        """Cheap digest of everything validate() reads: the in-memory config
        plus the size/mtime of the lines file and every reference file."""
        parts = [_json_hash(self.config)]
        try:
            stat = self.lines_path.stat()
            parts.append(f"lines:{stat.st_mtime_ns}:{stat.st_size}")
        except (ProjectHerError, OSError):
            parts.append("lines:unreadable")
        voices = self.config.get("voices")
        if isinstance(voices, dict):
            for voice_id, profile in sorted(voices.items()):
                selector = profile.get("selector") if isinstance(profile, dict) else None
                ref = selector.get("ref") if isinstance(selector, dict) else None
                if not ref:
                    continue
                try:
                    stat = self._resolve(ref, "ref", must_exist=True).stat()
                    parts.append(f"ref:{voice_id}:{stat.st_mtime_ns}:{stat.st_size}")
                except (ProjectHerError, OSError):
                    parts.append(f"ref:{voice_id}:unreadable")
        return "|".join(parts)

    def validate(self) -> List[str]:
        fingerprint = self._validation_fingerprint()
        if self._validation_cache is not None and self._validation_cache[0] == fingerprint:
            return list(self._validation_cache[1])
        problems = self._validate_uncached()
        self._validation_cache = (fingerprint, list(problems))
        return problems

    def _validate_uncached(self) -> List[str]:
        problems: List[str] = []
        if self.config.get("schemaVersion") != PROJECT_HER_SCHEMA_VERSION:
            problems.append(f"schemaVersion must be {PROJECT_HER_SCHEMA_VERSION}")
        unknown_top = sorted(
            set(self.config) - {
                "$schema", "schemaVersion", "project", "intendedUse", "model",
                "voices", "lines", "output", "mcp",
            }
        )
        if unknown_top:
            problems.append(f"project config has unknown keys {unknown_top}")
        secrets = _secret_paths(self.config)
        if secrets:
            problems.append(
                "project config must not contain secrets; use environment variables: "
                + ", ".join(secrets)
            )
        if self.intended_use not in INTENDED_USES:
            problems.append(f"intendedUse must be one of {sorted(INTENDED_USES)}")

        project = self.config.get("project")
        if not isinstance(project, dict):
            problems.append("project must be an object")
        else:
            unknown = sorted(set(project) - {"id", "name", "license"})
            if unknown:
                problems.append(f"project has unknown keys {unknown}")
            for key in ("id", "name"):
                if not isinstance(project.get(key), str) or not project[key].strip():
                    problems.append(f"project.{key} must be a non-empty string")
            problems.extend(self._license_problems(project.get("license"), "project.license", False))

        model = self.config.get("model")
        if not isinstance(model, dict):
            problems.append("model must be an object")
        else:
            unknown = sorted(
                set(model) - {
                    "id", "backend", "revision", "source", "sha256", "license", "options"
                }
            )
            if unknown:
                problems.append(f"model has unknown keys {unknown}")
            for key in ("id", "revision", "source"):
                if not isinstance(model.get(key), str) or not model[key].strip():
                    problems.append(f"model.{key} must be a non-empty string")
            backend_name = model.get("backend")
            if backend_name not in BACKENDS:
                problems.append(f"model.backend must be one of {sorted(BACKENDS)}")
            options = model.get("options", {})
            if not isinstance(options, dict):
                problems.append("model.options must be an object")
            if model.get("sha256") is not None and not _is_sha256(model.get("sha256")):
                problems.append("model.sha256 must be a 64-character hexadecimal SHA-256")
            problems.extend(self._license_problems(model.get("license"), "model.license"))

        voices = self.config.get("voices")
        if not isinstance(voices, dict) or not voices:
            problems.append("voices must be a non-empty object")
        else:
            for voice_id, profile in voices.items():
                label = f"voices.{voice_id}"
                if not isinstance(profile, dict):
                    problems.append(f"{label} must be an object")
                    continue
                unknown_profile = sorted(
                    set(profile) - {
                        "backend", "kind", "revision", "source", "supersedes",
                        "sourceSha256", "license", "selector", "consent",
                    }
                )
                if unknown_profile:
                    problems.append(f"{label} has unknown keys {unknown_profile}")
                if profile.get("kind") not in ("stock", "clone"):
                    problems.append(f"{label}.kind must be 'stock' or 'clone'")
                for key in ("revision", "source"):
                    if not isinstance(profile.get(key), str) or not profile[key].strip():
                        problems.append(f"{label}.{key} must be a non-empty string")
                if profile.get("backend", self.backend_name) != self.backend_name:
                    problems.append(f"{label}.backend must match model.backend")
                problems.extend(self._license_problems(profile.get("license"), f"{label}.license"))
                selector = profile.get("selector")
                if not isinstance(selector, dict):
                    problems.append(f"{label}.selector must be an object")
                    continue
                unknown = sorted(set(selector) - set(SELECTOR_KEYS))
                if unknown:
                    problems.append(f"{label}.selector has unknown keys {unknown}")
                if not any(selector.get(key) for key in ("voice", "ref", "voiceId")):
                    problems.append(f"{label}.selector needs voice, ref, or voiceId")
                if profile.get("kind") == "clone":
                    consent = profile.get("consent")
                    if not isinstance(consent, dict) or consent.get("granted") is not True:
                        problems.append(f"{label}.consent.granted must be true for cloned voices")
                    elif not isinstance(consent.get("evidence"), str) or not consent["evidence"].strip():
                        problems.append(f"{label}.consent.evidence must identify the consent record")
                if selector.get("ref"):
                    try:
                        reference = self._resolve(
                            selector["ref"], f"{label}.selector.ref", must_exist=True
                        )
                        if (
                            profile.get("kind") == "clone"
                            and not _is_sha256(profile.get("sourceSha256"))
                        ):
                            problems.append(f"{label}.sourceSha256 must pin the cloned reference")
                        if (
                            profile.get("kind") == "clone"
                            and _is_sha256(profile.get("sourceSha256"))
                            and sha256_file(reference).lower()
                            != str(profile["sourceSha256"]).lower()
                        ):
                            problems.append(f"{label}.sourceSha256 does not match the reference")
                    except ProjectHerError as exc:
                        problems.append(str(exc))

        output = self.config.get("output")
        if not isinstance(output, dict):
            problems.append("output must be an object")
        else:
            unknown = sorted(
                set(output) - {"directory", "name", "jobs", "force", "manifest"}
            )
            if unknown:
                problems.append(f"output has unknown keys {unknown}")
            if output.get("name", "id") not in ("hash", "id", "seq"):
                problems.append("output.name must be hash, id, or seq")
            jobs = output.get("jobs", 1)
            if not isinstance(jobs, int) or isinstance(jobs, bool) or not 1 <= jobs <= 32:
                problems.append("output.jobs must be an integer from 1 through 32")
            manifest_name = output.get("manifest", "project-her-run.json")
            if (
                not isinstance(manifest_name, str)
                or not manifest_name.strip()
                or Path(manifest_name).name != manifest_name
                or "/" in manifest_name
                or "\\" in manifest_name
            ):
                problems.append("output.manifest must be a filename within output.directory")
            try:
                self.output_dir
            except ProjectHerError as exc:
                problems.append(str(exc))

        mcp = self.config.get("mcp", {})
        if not isinstance(mcp, dict) or not isinstance(mcp.get("allowRender", False), bool):
            problems.append("mcp.allowRender must be boolean")

        try:
            lines_path = self.lines_path
            lines = load_lines(lines_path)
        except (ProjectHerError, OSError, json.JSONDecodeError, SystemExit) as exc:
            problems.append(str(exc))
            lines = []
        try:
            cast = self._voice_cast()
        except ProjectHerError as exc:
            problems.append(str(exc))
            cast = {}
        if lines and cast:
            if len(lines) > 10000:
                problems.append("lines may contain at most 10000 entries")
            problems.extend(validate(lines, cast))
            name_mode = output.get("name", "id") if isinstance(output, dict) else "id"
            if name_mode == "id":
                for index, line in enumerate(lines, 1):
                    if not isinstance(line, dict) or not line.get("id"):
                        problems.append(f"line {index}: output.name id requires an id")
            if self.backend_name == "f5":
                for index, line in enumerate(lines, 1):
                    speaker = cast.get(line.get("who"), {}) if isinstance(line, dict) else {}
                    if not isinstance(speaker.get("ref_text"), str) or not speaker["ref_text"].strip():
                        problems.append(f"line {index}: F5 speaker needs an exact refText transcript")
                    if not isinstance(line.get("seed"), int) or isinstance(line.get("seed"), bool):
                        problems.append(f"line {index}: F5 requires an integer seed")
            unconsented = check_consent(cast, self.backend_name in ("xtts", "f5", "elevenlabs"))
            if unconsented:
                problems.append("cloned voices lack consent: " + ", ".join(unconsented))
        return sorted(set(problems))

    def ensure_valid(self) -> None:
        problems = self.validate()
        if problems:
            raise ProjectHerError("; ".join(problems))

    def public_summary(self, *, include_consent_evidence: bool = False) -> Dict[str, Any]:
        self.ensure_valid()
        project = self.config["project"]
        model = self.config["model"]
        voices = self.config["voices"]
        voice_rows = []
        for voice_id, profile in sorted(voices.items()):
            row = {
                "id": voice_id,
                "kind": profile["kind"],
                "revision": profile["revision"],
                "source": profile["source"],
                "license": profile["license"],
            }
            if profile.get("supersedes"):
                row["supersedes"] = profile["supersedes"]
            if profile.get("sourceSha256"):
                row["sourceSha256"] = profile["sourceSha256"]
            if profile.get("kind") == "clone":
                consent = profile.get("consent", {})
                row["consent"] = {"granted": consent.get("granted") is True}
                if include_consent_evidence:
                    row["consent"]["evidence"] = consent.get("evidence")
                else:
                    row["consent"]["evidenceRecorded"] = bool(consent.get("evidence"))
            voice_rows.append(row)
        return {
            "project": {"id": project["id"], "name": project["name"], "license": project["license"]},
            "intendedUse": self.intended_use,
            "model": {
                key: model[key]
                for key in ("id", "backend", "revision", "source", "sha256", "license")
                if key in model
            },
            "voices": voice_rows,
            "configSha256": canonical_source_sha256(self.config_path),
            "mcpRenderConfigured": bool(self.config.get("mcp", {}).get("allowRender", False)),
        }

    def plan(self) -> Dict[str, Any]:
        self.ensure_valid()
        lines = load_lines(self.lines_path)
        cast = self._voice_cast()
        output = self.config["output"]
        capability = BACKEND_CAPABILITIES[self.backend_name]
        rows = plan(
            lines,
            cast,
            self.output_dir,
            output.get("name", "id"),
            backend_styles=bool(capability["styles"]),
            cloning=bool(capability["clones"]),
            ext=str(capability["ext"]),
            backend_name=self.backend_name,
        )
        for row in rows:
            if "voice" in row:
                row["voice"] = Path(str(row["voice"])).name if capability["clones"] else row["voice"]
        return {"summary": self.public_summary(), "rows": rows}

    def _make_backend(self):
        model = self.config["model"]
        options = model.get("options", {})
        try:
            return BACKENDS[self.backend_name](**options)
        except TypeError as exc:
            raise ProjectHerError(f"invalid model.options for {self.backend_name}: {exc}") from exc
        except SystemExit as exc:
            raise ProjectHerError(str(exc)) from exc

    async def render_async(self, *, force: Optional[bool] = None,
                           backend=None) -> Dict[str, Any]:
        self.ensure_valid()
        started = _utc_now()
        lines = load_lines(self.lines_path)
        cast = self._voice_cast()
        output = self.config["output"]
        if backend is None:
            backend = self._make_backend()
        synth_records = getattr(backend, "records", None)
        if not isinstance(synth_records, dict):
            synth_records = {}
        # A cached backend keeps records from earlier renders; only records
        # written during THIS render are trusted over a fresh disk read.
        prior_records = {key: id(value) for key, value in synth_records.items()}
        logs: List[str] = []
        counts = await render(
            lines,
            cast,
            self.output_dir,
            output.get("name", "id"),
            output.get("jobs", 1),
            output.get("force", False) if force is None else bool(force),
            backend=backend,
            log=logs.append,
        )
        capability = BACKEND_CAPABILITIES[self.backend_name]
        ext = getattr(backend, "ext", capability["ext"])
        rows = plan(lines, cast, self.output_dir, output.get("name", "id"),
                    backend_styles=bool(capability["styles"]),
                    cloning=bool(capability["clones"]), ext=ext,
                    backend_name=self.backend_name)
        artifacts: List[Dict[str, Any]] = []
        for row in sorted(rows, key=lambda value: value["name"]):
            path = self.output_dir / f"{row['name']}.{ext}"
            if not path.is_file():
                continue
            if path.suffix.lower() == ".wav":
                stored = synth_records.get(str(path))
                fresh = isinstance(stored, dict) and id(stored) != prior_records.get(str(path))
                if fresh and "output" in stored and "sha256" in stored:
                    # the backend mastered this file in-process; skip re-decoding
                    record = artifact_record(
                        path, self.root,
                        precomputed_metrics=stored["output"],
                        precomputed_sha256=stored["sha256"],
                    )
                else:
                    record = artifact_record(path, self.root)
            else:
                record = {
                    "path": path.relative_to(self.root).as_posix(),
                    "bytes": path.stat().st_size,
                    "sha256": sha256_file(path),
                }
            artifacts.append(record)
        sources = {
            "configSha256": canonical_source_sha256(self.config_path),
            "linesSha256": canonical_source_sha256(self.lines_path),
            "voiceRegistrySha256": _json_hash(self.config["voices"]),
        }
        run_id = _json_hash({"sources": sources, "artifacts": artifacts})[:20]
        manifest = {
            "schemaVersion": 1,
            "runId": run_id,
            "status": "failed" if counts.get("failed") else "complete",
            "startedUtc": started,
            "completedUtc": _utc_now(),
            "projectHerVersion": PROJECT_HER_VERSION,
            "voforgeVersion": __version__,
            "summary": self.public_summary(include_consent_evidence=True),
            "sources": sources,
            "counts": counts,
            "artifacts": artifacts,
            "log": logs,
        }
        self.output_dir.mkdir(parents=True, exist_ok=True)
        manifest_name = output.get("manifest", "project-her-run.json")
        manifest_path = self._resolve(
            str(Path(output.get("directory", "out")) / manifest_name),
            "output.manifest",
        )
        temporary = manifest_path.with_suffix(manifest_path.suffix + ".tmp")
        temporary.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(str(temporary), str(manifest_path))
        return {
            "runId": run_id,
            "status": manifest["status"],
            "counts": counts,
            "manifest": manifest_path.relative_to(self.root).as_posix(),
            "artifacts": artifacts,
        }

    def render(self, *, force: Optional[bool] = None, backend=None) -> Dict[str, Any]:
        return asyncio.run(self.render_async(force=force, backend=backend))


def scaffold_project(directory: os.PathLike) -> List[Path]:
    """Create a conservative Edge-backed starter without overwriting files."""

    root = Path(directory).resolve()
    root.mkdir(parents=True, exist_ok=True)
    config_path = root / "project-her.json"
    lines_path = root / "lines.json"
    for path in (config_path, lines_path):
        if path.exists():
            raise ProjectHerError(f"refusing to overwrite existing file: {path}")
    terms = {
        "id": "LicenseRef-Microsoft-Services-Agreement",
        "source": "https://www.microsoft.com/servicesagreement",
        "allowedUses": ["evaluation"],
        "reviewRequired": True,
    }
    config = {
        "schemaVersion": PROJECT_HER_SCHEMA_VERSION,
        "project": {
            "id": "hello-project-her",
            "name": "Hello Project-Her",
            "license": {
                "id": "MIT",
                "source": "https://opensource.org/license/mit",
            },
        },
        "intendedUse": "evaluation",
        "model": {
            "id": "edge-neural-service",
            "backend": "edge",
            "revision": "service-managed",
            "source": "https://learn.microsoft.com/azure/ai-services/speech-service/",
            "license": terms,
            "options": {},
        },
        "voices": {
            "narrator": {
                "backend": "edge",
                "kind": "stock",
                "revision": "service-managed",
                "source": "Microsoft Edge neural voice catalog",
                "license": terms,
                "selector": {"voice": "en-US-AriaNeural"},
            }
        },
        "lines": "lines.json",
        "output": {"directory": "out", "name": "id", "jobs": 1, "force": False},
        "mcp": {"allowRender": False},
    }
    lines = [
        {"id": "welcome", "who": "narrator", "text": "Project Her is ready."}
    ]
    config_path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    lines_path.write_text(json.dumps(lines, indent=2) + "\n", encoding="utf-8")
    return [config_path, lines_path]
