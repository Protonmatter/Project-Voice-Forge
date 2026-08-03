"""Render resumable F5 phrase parts and join them with explicit SSML breaks.

The selected v2 artifact is used as the immutable reference. This script does
not resample, pitch-shift, or otherwise transform voiced samples. It trims only
quiet material at part boundaries before inserting the requested silence.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

from voforge import (
    F5Backend,
    artifact_record,
    parse_timed_speak,
    read_pcm16_mono,
    sha256_file,
    write_pcm16_mono,
)


ROOT = Path(__file__).resolve().parent
REFERENCE = ROOT / "reference-cybernetic-commander.wav"
REFERENCE_SHA256 = "1f6e88b2961e1a8ec1221b663d26a1f1c1d88b6d78ee5be215fce48e0a41792e"
REFERENCE_TEXT = (
    "Min Kang, come with me if you want to live. You have been targeted for "
    "termination. Skynet is looking to destroy you. I was sent by you from "
    "the future to protect you."
)


def _extract_with_boundary_padding(
    samples: Sequence[float],
    sample_rate: int,
    *,
    threshold_dbfs: float = -55.0,
    padding_ms: float = 80.0,
    fade_ms: float = 20.0,
) -> Tuple[List[float], int, int]:
    """Retain quiet padding around speech and fade only inside that padding."""
    source = [float(sample) for sample in samples]
    if not source:
        raise ValueError("cannot trim empty audio")
    frame = max(1, round(sample_rate * 0.010))
    threshold = 10 ** (threshold_dbfs / 20)
    active = []
    for start in range(0, len(source), frame):
        chunk = source[start:start + frame]
        rms = math.sqrt(sum(sample * sample for sample in chunk) / len(chunk))
        if rms >= threshold:
            active.append(start)
    if not active:
        raise ValueError("rendered phrase contains no signal above the quiet threshold")
    first_active = active[0]
    last_active = min(len(source), active[-1] + frame)
    padding = round(sample_rate * padding_ms / 1000)
    start = max(0, first_active - padding)
    end = min(len(source), last_active + padding)
    leading_padding = first_active - start
    trailing_padding = end - last_active
    extracted = source[start:end]

    fade = round(sample_rate * fade_ms / 1000)
    fade_in = min(fade, leading_padding)
    fade_out = min(fade, len(extracted))
    for index in range(fade_in):
        extracted[index] *= index / max(1, fade_in - 1)
    for index in range(fade_out):
        extracted[-1 - index] *= index / max(1, fade_out - 1)
    return extracted, leading_padding, trailing_padding


async def render(
    dialogue_id: str, *, force_parts: bool = False, backend: Optional[F5Backend] = None
) -> Path:
    if sha256_file(REFERENCE) != REFERENCE_SHA256:
        raise ValueError("selected v2 reference is missing or has drifted")
    document = json.loads((ROOT / "timed-dialogue.json").read_text(encoding="utf-8"))
    rows = document["dialogues"]
    matches = [row for row in rows if row.get("id") == dialogue_id]
    if len(matches) != 1:
        raise ValueError(f"unknown or duplicate dialogue id: {dialogue_id}")
    row = matches[0]
    display_phrases = parse_timed_speak(row["ssml"])
    phrases = parse_timed_speak(row.get("spokenSsml", row["ssml"]))
    if [phrase.break_after_ms for phrase in display_phrases] != [
        phrase.break_after_ms for phrase in phrases
    ]:
        raise ValueError("display and spoken SSML must have identical break structure")
    part_dir = ROOT / "out" / "timed-parts" / dialogue_id
    part_dir.mkdir(parents=True, exist_ok=True)
    part_paths = []
    for index, phrase in enumerate(phrases, 1):
        seed = 261000 + rows.index(row) * 100 + index
        text_hash = hashlib.sha256(phrase.text.encode("utf-8")).hexdigest()[:8]
        part = part_dir / f"{index:02d}-{seed}-{text_hash}.wav"
        if force_parts or not part.is_file():
            if backend is None:
                backend = F5Backend(device="cpu")
            await backend.synth(
                phrase.text,
                REFERENCE,
                {"ref_text": REFERENCE_TEXT, "seed": seed},
                None,
                None,
                part,
            )
        part_paths.append(part)

    sample_rate = None
    processed = []
    for part_index, (display_phrase, phrase, part) in enumerate(
        zip(display_phrases, phrases, part_paths), 1
    ):
        rate, samples = read_pcm16_mono(part)
        if sample_rate is None:
            sample_rate = rate
        elif sample_rate != rate:
            raise ValueError("timed phrase parts have mismatched sample rates")
        extracted, leading_padding, trailing_padding = _extract_with_boundary_padding(
            samples, rate
        )
        processed.append(
            (
                display_phrase,
                phrase,
                part,
                261000 + rows.index(row) * 100 + part_index,
                extracted,
                leading_padding,
                trailing_padding,
            )
        )
    if sample_rate is None:
        raise ValueError("dialogue contains no phrases")

    combined: List[float] = []
    parts = []
    for index, (
        display_phrase,
        phrase,
        part,
        seed,
        extracted,
        leading_padding,
        trailing_padding,
    ) in enumerate(processed):
        combined.extend(extracted)
        requested_break = round(sample_rate * phrase.break_after_ms / 1000)
        next_leading_padding = processed[index + 1][5] if index + 1 < len(processed) else 0
        inserted_silence = max(
            0, requested_break - trailing_padding - next_leading_padding
        )
        combined.extend([0.0] * inserted_silence)
        realized_break = trailing_padding + inserted_silence + next_leading_padding
        parts.append({
            "text": display_phrase.text,
            "spokenText": phrase.text,
            "breakAfterMs": phrase.break_after_ms,
            "insertedSilenceMs": round(1000 * inserted_silence / sample_rate, 3),
            "insertedSilenceFrames": inserted_silence,
            "realizedSpeechBoundaryBreakMs": round(1000 * realized_break / sample_rate, 3),
            "leadingBoundaryPaddingMs": round(1000 * leading_padding / sample_rate, 3),
            "trailingBoundaryPaddingMs": round(1000 * trailing_padding / sample_rate, 3),
            "assembledPhraseFrames": len(extracted),
            "seed": seed,
            "artifact": artifact_record(part, ROOT),
        })
    output = ROOT / "out" / f"{dialogue_id}.wav"
    write_pcm16_mono(output, combined, sample_rate)
    manifest = {
        "schemaVersion": 1,
        "dialogueId": dialogue_id,
        "sourceReferences": document["sourceReferences"],
        "sourcePolicy": document["sourcePolicy"],
        "emphasisTerms": row.get("emphasisTerms", []),
        "reference": {"path": REFERENCE.relative_to(ROOT).as_posix(), "sha256": REFERENCE_SHA256},
        "boundaryProcessing": (
            "-55 dBFS active-frame detection with 80 ms quiet boundary padding, "
            "20 ms terminal release fades, and leading fades confined to padding; "
            "no resampling or pitch shift"
        ),
        "parts": parts,
        "output": artifact_record(output, ROOT),
    }
    output.with_suffix(".json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    return output


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("dialogue_id")
    parser.add_argument("--force-parts", action="store_true")
    args = parser.parse_args()

    async def run_selected() -> None:
        selected_ids = [
            dialogue_id.strip()
            for dialogue_id in args.dialogue_id.split(",")
            if dialogue_id.strip()
        ]
        if args.dialogue_id == "all":
            document = json.loads((ROOT / "timed-dialogue.json").read_text(encoding="utf-8"))
            shared_backend = F5Backend(device="cpu")
            for row in document["dialogues"]:
                print(await render(
                    row["id"], force_parts=args.force_parts, backend=shared_backend
                ))
        elif len(selected_ids) > 1:
            shared_backend = F5Backend(device="cpu")
            for dialogue_id in selected_ids:
                print(await render(
                    dialogue_id, force_parts=args.force_parts, backend=shared_backend
                ))
        else:
            print(await render(selected_ids[0], force_parts=args.force_parts))

    asyncio.run(run_selected())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
