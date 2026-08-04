"""Strict parsing for the small SSML timing subset used by local TTS workflows."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import List


_TIME = re.compile(r"^(\d+(?:\.\d+)?)(ms|s)$")


@dataclass(frozen=True)
class TimedPhrase:
    text: str
    break_after_ms: int = 0


def _milliseconds(value: str) -> int:
    match = _TIME.fullmatch(value.strip())
    if not match:
        raise ValueError(f"unsupported break time {value!r}; use ms or s")
    amount = float(match.group(1))
    milliseconds = round(amount * (1000 if match.group(2) == "s" else 1))
    if not 0 <= milliseconds <= 60_000:
        raise ValueError("break time must be between 0 and 60000 ms")
    return milliseconds


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def parse_timed_speak(document: str) -> List[TimedPhrase]:
    """Parse ``<speak>`` text containing only empty ``<break time=.../>`` tags."""
    if not isinstance(document, str) or not document.strip():
        raise ValueError("SSML document must be a non-empty string")
    if "<!DOCTYPE" in document.upper() or "<!ENTITY" in document.upper():
        raise ValueError("DTD and entity declarations are not allowed")
    try:
        root = ET.fromstring(document)
    except ET.ParseError as exc:
        raise ValueError(f"invalid SSML: {exc}") from exc
    if root.tag != "speak" or root.attrib:
        raise ValueError("SSML root must be an attribute-free <speak> element")

    pending = root.text or ""
    phrases: List[TimedPhrase] = []
    for child in root:
        if child.tag != "break" or set(child.attrib) != {"time"}:
            raise ValueError("only <break time=\"...\"/> is supported inside <speak>")
        if list(child) or (child.text and child.text.strip()):
            raise ValueError("break elements must be empty")
        phrase = _clean(pending)
        if not phrase:
            raise ValueError("each break must follow non-empty spoken text")
        phrases.append(TimedPhrase(phrase, _milliseconds(child.attrib["time"])))
        pending = child.tail or ""
    final = _clean(pending)
    if final:
        phrases.append(TimedPhrase(final, 0))
    if not phrases:
        raise ValueError("SSML document contains no spoken text")
    return phrases
