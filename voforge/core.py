"""voforge core: line loading, validation, naming, and the render pipeline."""
import asyncio, csv, hashlib, json, os, pathlib, re

from .tones import resolve, voice_of

LINE_KEYS = {"who", "text", "spokenText", "id", "tone", "style", "styledegree",
             "rate", "pitch", "volume", "seed"}
CAST_KEYS = {"voice", "ref", "ref_text", "voice_id", "consent", "lang", "tone", "style",
             "styledegree", "rate", "pitch", "volume"}


class ConsentError(Exception):
    """A cloned speaker was used without an explicit consent declaration."""


def check_consent(cast, cloning):
    """Cloning a real person's voice requires "consent": true on the speaker.

    voforge will not synthesize from a reference recording otherwise. This is
    a deliberate speed bump, not a security control — but it keeps accidental
    or careless cloning out of a build pipeline.
    """
    if not cloning:
        return []
    bad = []
    for who, spec in cast.items():
        if who.startswith("_") or not isinstance(spec, dict):
            continue
        if (spec.get("ref") or spec.get("voice_id")) and spec.get("consent") is not True:
            bad.append(who)
    return bad


def djb2(s: str) -> str:
    h = 5381
    for b in s.encode("utf-8"):
        h = ((h * 33) ^ b) & 0xFFFFFFFF
    return format(h, "08x")


def clean(text: str, subs) -> str:
    for pat, repl in subs or []:
        text = re.sub(pat, repl, text)
    return re.sub(r"\s+", " ", text).strip()


def load_lines(path: pathlib.Path):
    if path.suffix.lower() == ".csv":
        with path.open(encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        return [{k: v for k, v in r.items() if k in LINE_KEYS and v} for r in rows]
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise SystemExit("lines file must be a JSON array")
    return data


def validate(lines, cast):
    """Fail fast with every problem listed, not just the first."""
    problems = []
    speakers = {k for k in cast if not k.startswith("_")}
    has_default = isinstance(cast.get("_default"), dict) and "voice" in cast["_default"]
    for i, line in enumerate(lines):
        where = f"line {i+1}"
        if not isinstance(line, dict) or "who" not in line or "text" not in line:
            problems.append(f"{where}: needs at least {{who, text}}")
            continue
        if line["who"] not in speakers and not has_default:
            problems.append(f"{where}: speaker {line['who']!r} not in cast and no _default")
        if "spokenText" in line and (
            not isinstance(line["spokenText"], str) or not line["spokenText"].strip()
        ):
            problems.append(f"{where}: spokenText must be a non-empty string")
        unknown = set(line) - LINE_KEYS
        if unknown:
            problems.append(f"{where}: unknown keys {sorted(unknown)}")
    for who, spec in cast.items():
        if who.startswith("_") and who not in ("_default", "_subs", "_tones"):
            problems.append(f"cast: unknown special key {who!r}")
        if who in ("_subs", "_tones"):
            continue
        if isinstance(spec, dict):
            if not (spec.get("voice") or spec.get("ref") or spec.get("voice_id")):
                problems.append(f"cast: speaker {who!r} has no voice/ref/voice_id")
            unknown = set(spec) - CAST_KEYS
            if unknown:
                problems.append(f"cast: speaker {who!r} unknown keys {sorted(unknown)}")
            ref = spec.get("ref")
            if ref and not pathlib.Path(ref).exists():
                problems.append(f"cast: speaker {who!r} reference not found: {ref}")
    return problems


def out_name(line, mode, seq):
    if mode == "id":
        if not line.get("id"):
            raise SystemExit(f"--name id requires an id on every line: {line}")
        return line["id"]
    if mode == "seq":
        return f"{seq:04d}"
    return djb2(line["who"] + "|" + line.get("spokenText", line["text"]))


CACHE_FILENAME = ".voforge-cache.json"


def render_fingerprint(who, text, voice, prosody, style, degree, backend_name, fmt):
    """Hash of everything that shapes one rendered file.

    The output *filename* stays djb2(who|text) — that is the runtime lookup
    contract shared with runtime/voforge.js, VoForge.cs, and voforge.gd. This
    fingerprint additionally covers the resolved voice, prosody (including
    tone deltas, cloning seeds, ref_text, and lang), style, backend, and
    container, so edits that keep the filename still invalidate stale audio.
    """
    payload = {"who": who, "text": text, "voice": str(voice), "prosody": prosody,
               "style": style, "degree": degree, "backend": backend_name, "fmt": fmt}
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


class RenderCache:
    """Sidecar mapping filename → render fingerprint inside the output dir.

    A file is only "kept" when it exists AND its fingerprint matches. Files
    with no sidecar entry (packs rendered before the sidecar existed) are kept
    as-is so an upgrade never triggers a surprise mass re-render; --force
    re-renders everything and refreshes every fingerprint.
    """

    def __init__(self, out_dir):
        self.path = pathlib.Path(out_dir) / CACHE_FILENAME
        self.entries = {}
        self._dirty = False
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("entries"), dict):
                self.entries = {str(k): str(v) for k, v in data["entries"].items()}
        except (OSError, ValueError):
            self.entries = {}

    def get(self, filename):
        return self.entries.get(filename)

    def put(self, filename, fingerprint):
        if self.entries.get(filename) != fingerprint:
            self.entries[filename] = fingerprint
            self._dirty = True

    def save(self):
        if not self._dirty:
            return
        payload = {"comment": "voforge render fingerprints — delete to treat all files as unverified",
                   "entries": dict(sorted(self.entries.items()))}
        temporary = self.path.parent / (self.path.name + ".tmp")
        temporary.write_text(json.dumps(payload, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(str(temporary), str(self.path))
        self._dirty = False


async def _render_one(backend, line, name, cast, out_dir, force, fmt, sem, log, cache=None):
    path = out_dir / f"{name}.{fmt}"
    exists = path.exists()
    cloning = getattr(backend, "clones", False)
    speaker = cast.get(line["who"]) or cast.get("_default")
    if not speaker or not voice_of(speaker, cloning):
        if exists and not force:
            return "kept"
        log(f"  no voice for speaker '{line['who']}' and no _default — skipped")
        return "failed"
    text = clean(line.get("spokenText", line["text"]), cast.get("_subs"))
    if not text:
        return "kept"
    try:
        voice, prosody, style, degree = resolve(line, speaker, cast, backend.styles, cloning)
    except ValueError as e:
        if exists and not force:
            return "kept"
        log(f"  {name}: {e}")
        return "failed"
    fingerprint = render_fingerprint(line["who"], text, voice, prosody, style, degree,
                                     getattr(backend, "name", ""), fmt)
    if exists and not force:
        stored = cache.get(path.name) if cache is not None else None
        if stored is None or stored == fingerprint:
            return "kept"   # matching render, or a legacy file with no record
    for attempt in range(3):
        try:
            async with sem:
                await backend.synth(text, voice, prosody, style, degree, path)
            if cache is not None:
                cache.put(path.name, fingerprint)
            return "made"
        except Exception as e:
            if attempt == 2:
                log(f"  FAILED {line['who']} {name}: {e}")
                return "failed"
            # back off without holding a render slot
            await asyncio.sleep(2 * (attempt + 1))
    return "failed"


def plan(lines, cast, out_dir, name_mode="hash", fmt="mp3", backend_styles=False,
         cloning=False, ext=None, backend_name=None):
    """Dry-run: what would render, what exists, how each line resolves.

    With ``backend_name`` the rows also carry staleness: ``"stale": True``
    when the file exists but was rendered from different inputs, and
    ``"stale": "unknown"`` for files that predate the render cache.
    """
    fmt = ext or fmt
    out_dir = pathlib.Path(out_dir)
    cache = RenderCache(out_dir) if backend_name is not None else None
    rows, seen = [], set()
    for i, line in enumerate(lines):
        name = out_name(line, name_mode, i + 1)
        if name in seen:
            continue
        seen.add(name)
        speaker = cast.get(line["who"]) or cast.get("_default") or {}
        entry = {"name": name, "who": line["who"],
                 "exists": (out_dir / f"{name}.{fmt}").exists()}
        if line.get("spokenText") and line["spokenText"] != line["text"]:
            entry["spokenText"] = clean(line["spokenText"], cast.get("_subs"))
        if voice_of(speaker, cloning):
            try:
                v, p, s, d = resolve(line, speaker, cast, backend_styles, cloning)
                entry.update(voice=v, prosody=p, style=s)
                if entry["exists"] and cache is not None:
                    text = clean(line.get("spokenText", line["text"]), cast.get("_subs"))
                    stored = cache.get(f"{name}.{fmt}")
                    if stored is None:
                        entry["stale"] = "unknown"
                    elif stored != render_fingerprint(line["who"], text, v, p, s, d,
                                                      backend_name, fmt):
                        entry["stale"] = True
            except ValueError as e:
                entry["error"] = str(e)
        else:
            entry["error"] = "no voice"
        rows.append(entry)
    return rows


async def render(lines, cast, out_dir, name_mode="hash", jobs=4, force=False,
                 fmt=None, log=print, backend=None):
    """Render every unique line. Returns dict of result counts."""
    if backend is None:
        from .backends import EdgeBackend
        backend = EdgeBackend()
    fmt = fmt or getattr(backend, "ext", "mp3")   # honest container per backend
    missing = check_consent(cast, getattr(backend, "clones", False))
    if missing:
        raise ConsentError(
            "cloned voices require explicit permission — add \"consent\": true to "
            f"these cast entries once you have the right to use them: {', '.join(missing)}")
    out_dir = pathlib.Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    cache = RenderCache(out_dir)
    unique, seen = [], set()
    for i, line in enumerate(lines):
        name = out_name(line, name_mode, i + 1)
        if name in seen:
            continue
        seen.add(name)
        unique.append((line, name))
    sem = asyncio.Semaphore(jobs)
    results = await asyncio.gather(
        *(_render_one(backend, l, n, cast, out_dir, force, fmt, sem, log, cache)
          for l, n in unique))
    cache.save()
    counts = {r: results.count(r) for r in ("made", "kept", "failed")}
    size = sum(f.stat().st_size for f in out_dir.glob(f"*.{fmt}"))
    log(f"{len(unique)} unique lines — made {counts['made']}, kept {counts['kept']}, "
        f"failed {counts['failed']}; pack {size/1e6:.1f} MB")
    return counts
