"""Hash, PCM gate, and additive promotion helpers for reviewed voice assets."""
from __future__ import annotations

import hashlib
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Union

from .audio import artifact_record, pcm16_metrics, sha256_file


PathLike = Union[str, Path]


@dataclass(frozen=True)
class PcmGate:
    """Required delivery format and clipping limits for a PCM16 artifact."""

    channels: int = 1
    sample_width_bytes: int = 2
    sample_rate: Optional[int] = None
    maximum_peak_dbfs: float = -1.0
    maximum_exact_clip_samples: int = 0
    maximum_near_clip_samples: int = 0

    def validate(self) -> None:
        if self.channels <= 0 or self.sample_width_bytes <= 0:
            raise ValueError("PCM gate channel count and sample width must be positive")
        if self.sample_rate is not None and self.sample_rate <= 0:
            raise ValueError("PCM gate sample rate must be positive")
        if self.maximum_peak_dbfs > 0:
            raise ValueError("PCM gate peak cannot exceed 0 dBFS")
        if self.maximum_exact_clip_samples < 0 or self.maximum_near_clip_samples < 0:
            raise ValueError("PCM gate clip limits cannot be negative")


def canonical_source_sha256(path: PathLike) -> str:
    """Hash a text source after canonical LF newline normalization."""

    payload = Path(path).read_bytes().replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    return hashlib.sha256(payload).hexdigest()


def candidate_record(
    path: PathLike,
    *,
    root: Optional[PathLike] = None,
    candidate_id: Optional[str] = None,
    differentiator: Optional[str] = None,
) -> Dict[str, object]:
    """Build machine-readable immutable-candidate evidence for a WAV file."""

    record = artifact_record(path, root)
    if candidate_id is not None:
        record["candidateId"] = str(candidate_id)
    if differentiator is not None:
        record["differentiator"] = str(differentiator)
    return record


def validate_pcm_artifact(
    path: PathLike,
    expected_hash: str,
    gate: PcmGate,
    *,
    label: str = "artifact",
) -> List[str]:
    """Return all hash/format gate failures; an empty list means accepted."""

    gate.validate()
    candidate = Path(path)
    if not candidate.is_file():
        return [f"{label}: file does not exist: {candidate}"]
    failures: List[str] = []
    actual_hash = sha256_file(candidate)
    if actual_hash.lower() != str(expected_hash).lower():
        failures.append(
            f"{label}: SHA-256 mismatch (expected {expected_hash}, got {actual_hash})"
        )
    try:
        metrics = pcm16_metrics(candidate)
    except (OSError, ValueError) as exc:
        failures.append(f"{label}: invalid PCM16 WAV ({exc})")
        return failures
    expected = {
        "channels": gate.channels,
        "sampleWidthBytes": gate.sample_width_bytes,
    }
    if gate.sample_rate is not None:
        expected["sampleRate"] = gate.sample_rate
    for key, value in expected.items():
        if metrics[key] != value:
            failures.append(f"{label}: {key} must be {value}, got {metrics[key]}")
    if metrics["peakDbfs"] > gate.maximum_peak_dbfs:
        failures.append(
            f"{label}: peak {metrics['peakDbfs']} dBFS exceeds "
            f"{gate.maximum_peak_dbfs} dBFS"
        )
    if metrics["exactClipSamples"] > gate.maximum_exact_clip_samples:
        failures.append(
            f"{label}: exact clipped samples {metrics['exactClipSamples']} exceed "
            f"{gate.maximum_exact_clip_samples}"
        )
    if metrics["nearClipSamples"] > gate.maximum_near_clip_samples:
        failures.append(
            f"{label}: near-clipped samples {metrics['nearClipSamples']} exceed "
            f"{gate.maximum_near_clip_samples}"
        )
    return failures


def promote_artifact(
    candidate: PathLike,
    runtime: PathLike,
    expected_hash: str,
    *,
    rollback: Optional[PathLike] = None,
    expected_rollback_hash: Optional[str] = None,
    gate: Optional[PcmGate] = None,
) -> str:
    """Add an approved artifact without overwriting a different runtime file.

    Returns ``"created"`` for a new copy or ``"unchanged"`` when the exact
    reviewed bytes are already present. Existing different runtime bytes fail
    closed; callers must choose a versioned path instead of erasing provenance.
    """

    source = Path(candidate).resolve()
    target = Path(runtime).resolve()
    rollback_path = Path(rollback).resolve() if rollback is not None else None
    if source == target or (rollback_path is not None and source == rollback_path):
        raise ValueError("candidate, runtime, and rollback paths must be distinct")
    if rollback_path is not None and rollback_path == target:
        raise ValueError("candidate, runtime, and rollback paths must be distinct")
    failures = validate_pcm_artifact(
        source, expected_hash, gate or PcmGate(), label="candidate"
    )
    if failures:
        raise ValueError("; ".join(failures))
    if rollback_path is not None:
        if expected_rollback_hash is None:
            raise ValueError("expected_rollback_hash is required with rollback")
        if not rollback_path.is_file():
            raise ValueError(f"rollback file does not exist: {rollback_path}")
        rollback_hash = sha256_file(rollback_path)
        if rollback_hash.lower() != expected_rollback_hash.lower():
            raise ValueError(
                "rollback SHA-256 mismatch "
                f"(expected {expected_rollback_hash}, got {rollback_hash})"
            )
    if target.exists():
        if not target.is_file():
            raise ValueError(f"runtime target is not a file: {target}")
        if sha256_file(target).lower() == expected_hash.lower():
            return "unchanged"
        raise ValueError("runtime target already exists with different bytes")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    copied_hash = sha256_file(target)
    if copied_hash.lower() != expected_hash.lower():
        target.unlink(missing_ok=True)
        raise RuntimeError(
            f"runtime verification failed (expected {expected_hash}, got {copied_hash})"
        )
    return "created"
