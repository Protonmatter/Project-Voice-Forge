r"""Rebuild the Cybernetic Commander F5 reference from its authorized sources.

Run from the repository root with the pinned F5 environment:

    ..\f5tts-venv\Scripts\python.exe \
        examples\voice-profiles\cybernetic-commander\build_reference.py

The source clips are preserved byte-for-byte. This script decodes each one,
applies conservative peak-safe mastering, selects the preferred coherent
performance, and writes a mono 24 kHz PCM16 reference plus a hash-bound manifest.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Dict, List, Sequence, Tuple

import soundfile as sf

from voforge import __version__ as voforge_version
from voforge.audio import (
    MasteringSettings,
    artifact_record,
    master_samples,
    sha256_file,
    write_pcm16_mono,
)


ROOT = Path(__file__).resolve().parent
REFERENCE = ROOT / "reference-cybernetic-commander.wav"
MANIFEST = ROOT / "reference-manifest.json"
EXPECTED_SOUNDFILE = "0.14.0"
EXPECTED_LIBSNDFILE = "1.2.2"
SETTINGS = MasteringSettings(
    input_gain_db=-2.5,
    peak_limit_dbfs=-3.0,
    lookahead_ms=5.0,
    release_ms=80.0,
    sample_rate=24000,
)
SOURCES: Sequence[Tuple[str, str, str]] = (
    (
        "generated-directive.mp3",
        "generated-primary",
        "Min Kang, come with me if you want to live. You have been targeted for "
        "termination. Skynet is looking to destroy you. I was sent by you from "
        "the future to protect you.",
    ),
    (
        "generated-night-walk.mp3",
        "generated-comparison",
        "Min Kang, nice night for a walk. Your clothes. Give them to me.",
    ),
    (
        "source-clothes-request.mp3",
        "source-comparison",
        "Your clothes. Give them to me. Now.",
    ),
    (
        "source-night-walk.mp3",
        "source-comparison",
        "Nice night for a walk.",
    ),
)


def _decode(path: Path) -> Tuple[List[float], int, Dict[str, object]]:
    waveform, sample_rate = sf.read(path, dtype="float32", always_2d=True)
    mono = waveform.mean(axis=1)
    samples = [float(value) for value in mono]
    peak = max((abs(value) for value in samples), default=0.0)
    rms = math.sqrt(sum(value * value for value in samples) / max(1, len(samples)))
    return samples, int(sample_rate), {
        "channels": int(waveform.shape[1]),
        "sampleRate": int(sample_rate),
        "frames": int(waveform.shape[0]),
        "durationSeconds": round(len(samples) / sample_rate, 3),
        "peakDbfs": round(20 * math.log10(max(peak, 1e-12)), 4),
        "rmsDbfs": round(20 * math.log10(max(rms, 1e-12)), 3),
        "exactClipSamples": sum(abs(value) >= 1.0 for value in samples),
    }


def build() -> Dict[str, object]:
    soundfile_version = getattr(sf, "__version__", "")
    libsndfile_version = getattr(sf, "__libsndfile_version__", "")
    if soundfile_version != EXPECTED_SOUNDFILE:
        raise RuntimeError(
            f"soundfile version drift: expected {EXPECTED_SOUNDFILE}, got {soundfile_version}"
        )
    if libsndfile_version != EXPECTED_LIBSNDFILE:
        raise RuntimeError(
            f"libsndfile version drift: expected {EXPECTED_LIBSNDFILE}, got {libsndfile_version}"
        )

    reference_samples: List[float] = []
    reference_transcripts: List[str] = []
    source_records: List[Dict[str, object]] = []
    for filename, role, transcript in SOURCES:
        source = ROOT / "sources" / filename
        if not source.is_file():
            raise FileNotFoundError(source)
        decoded, sample_rate, metrics = _decode(source)
        delivery, mastering = master_samples(decoded, sample_rate, SETTINGS)
        if role == "generated-primary":
            reference_samples.extend(delivery)
            reference_transcripts.append(transcript)
        source_records.append(
            {
                "path": source.relative_to(ROOT).as_posix(),
                "role": role,
                "bytes": source.stat().st_size,
                "sha256": sha256_file(source),
                "transcript": transcript,
                "decoded": metrics,
                "mastering": mastering,
            }
        )

    if not reference_samples or not reference_transcripts:
        raise RuntimeError("at least one generated-primary source must be selected")
    write_pcm16_mono(REFERENCE, reference_samples, SETTINGS.sample_rate)
    reference_text = " ".join(reference_transcripts)
    manifest: Dict[str, object] = {
        "schemaVersion": 1,
        "profile": "cybernetic-commander",
        "referenceText": reference_text,
        "transcriptMethod": {
            "engine": "openai/whisper-tiny.en",
            "reviewStatus": "ASR-assisted and manually normalized",
            "releaseReviewRequired": True,
        },
        "build": {
            "voforgeVersion": voforge_version,
            "soundfileVersion": soundfile_version,
            "libsndfileVersion": libsndfile_version,
            "mastering": SETTINGS.record(),
        },
        "selectionPolicy": {
            "selectedRole": "generated-primary",
            "reason": "user-selected v2 performance with per-line rhotic spelling controls",
            "otherSources": "remaining clips retained as hash-bound comparison evidence",
        },
        "sources": source_records,
        "reference": artifact_record(REFERENCE, ROOT),
    }
    MANIFEST.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return manifest


if __name__ == "__main__":
    result = build()
    print(json.dumps(result["reference"], indent=2, sort_keys=True))
