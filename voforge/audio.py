"""Deterministic mono PCM16 mastering and provenance helpers.

Synthesis backends may return floating-point samples at arbitrary rates. These
helpers normalize delivery before quantization so clipping cannot be hidden in
an already-saturated PCM file.
"""
from __future__ import annotations

import hashlib
import math
import sys
import wave
from array import array
from collections import deque
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Dict, List, Sequence, Tuple, Union


Number = Union[int, float]


@dataclass(frozen=True)
class MasteringSettings:
    """Deterministic delivery settings for synthesized floating-point audio."""

    input_gain_db: float = 0.0
    peak_limit_dbfs: float = -1.0
    lookahead_ms: float = 5.0
    release_ms: float = 80.0
    sample_rate: int = 22050

    def validate(self) -> None:
        values = (self.input_gain_db, self.peak_limit_dbfs, self.lookahead_ms, self.release_ms)
        if not all(math.isfinite(value) for value in values):
            raise ValueError("mastering settings must be finite")
        if self.peak_limit_dbfs > 0:
            raise ValueError("peak_limit_dbfs cannot exceed 0 dBFS")
        if self.lookahead_ms < 0 or self.release_ms <= 0:
            raise ValueError("lookahead must be non-negative and release must be positive")
        if self.sample_rate <= 0:
            raise ValueError("sample_rate must be positive")

    def record(self) -> Dict[str, Number]:
        return asdict(self)


def sha256_file(path: Union[str, Path]) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _pcm16_array(payload: bytes) -> array:
    samples = array("h")
    samples.frombytes(payload)
    if sys.byteorder != "little":
        samples.byteswap()
    return samples


def read_pcm16_mono(path: Union[str, Path]) -> Tuple[int, List[float]]:
    path = Path(path)
    with wave.open(str(path), "rb") as source:
        if source.getnchannels() != 1 or source.getsampwidth() != 2:
            raise ValueError(f"expected mono PCM16 WAV: {path}")
        sample_rate = source.getframerate()
        payload = source.readframes(source.getnframes())
    return sample_rate, [sample / 32768.0 for sample in _pcm16_array(payload)]


def write_pcm16_mono(path: Union[str, Path], samples: Sequence[float], sample_rate: int) -> None:
    if sample_rate <= 0:
        raise ValueError("sample_rate must be positive")
    encoded = array(
        "h",
        [round(max(-1.0, min(32767 / 32768, float(sample))) * 32768) for sample in samples],
    )
    if sys.byteorder != "little":
        encoded.byteswap()
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as target:
        target.setnchannels(1)
        target.setsampwidth(2)
        target.setframerate(sample_rate)
        target.writeframes(encoded.tobytes())


def resample_linear(samples: Sequence[float], source_rate: int, target_rate: int) -> List[float]:
    """Deterministic linear resampling suitable for spoken-word delivery."""
    if source_rate <= 0 or target_rate <= 0:
        raise ValueError("sample rates must be positive")
    if not samples:
        return []
    if source_rate == target_rate:
        return [float(sample) for sample in samples]
    output_length = max(1, round(len(samples) * target_rate / source_rate))
    ratio = source_rate / target_rate
    output: List[float] = []
    for index in range(output_length):
        position = index * ratio
        left = min(int(position), len(samples) - 1)
        right = min(left + 1, len(samples) - 1)
        fraction = position - left
        output.append(float(samples[left]) + (float(samples[right]) - float(samples[left])) * fraction)
    return output


def lookahead_limit(
    samples: Sequence[float],
    sample_rate: int,
    *,
    input_gain_db: float,
    peak_limit_dbfs: float,
    lookahead_ms: float,
    release_ms: float,
) -> Tuple[List[float], Dict[str, float]]:
    """Apply deterministic gain and look-ahead limiting before PCM quantization."""
    settings = MasteringSettings(
        input_gain_db=input_gain_db,
        peak_limit_dbfs=peak_limit_dbfs,
        lookahead_ms=lookahead_ms,
        release_ms=release_ms,
        sample_rate=sample_rate,
    )
    settings.validate()
    if not samples:
        return [], {"minimumLimiterGainDb": 0.0, "outputPeakDbfs": -240.0}
    boosted = [float(sample) * (10 ** (input_gain_db / 20)) for sample in samples]
    magnitudes = [abs(sample) for sample in boosted]
    lookahead = max(1, round(sample_rate * lookahead_ms / 1000))
    ceiling = 10 ** (peak_limit_dbfs / 20)
    window: deque[int] = deque()

    def add(index: int) -> None:
        while window and magnitudes[window[-1]] <= magnitudes[index]:
            window.pop()
        window.append(index)

    for index in range(min(len(samples), lookahead + 1)):
        add(index)
    release_coefficient = 1 - math.exp(-1 / max(1, sample_rate * release_ms / 1000))
    envelope = 1.0
    minimum_envelope = 1.0
    output: List[float] = []
    for index, sample in enumerate(boosted):
        while window and window[0] < index:
            window.popleft()
        future_index = index + lookahead
        if future_index < len(samples) and (not window or future_index > window[-1]):
            add(future_index)
        future_peak = magnitudes[window[0]] if window else abs(sample)
        required = min(1.0, ceiling / max(future_peak, 1e-12))
        if required < envelope:
            envelope = required
        else:
            envelope += (required - envelope) * release_coefficient
        minimum_envelope = min(minimum_envelope, envelope)
        output.append(max(-ceiling, min(ceiling, sample * envelope)))
    return output, {
        "minimumLimiterGainDb": round(20 * math.log10(max(minimum_envelope, 1e-12)), 6),
        "outputPeakDbfs": round(20 * math.log10(max(max(map(abs, output), default=0), 1e-12)), 4),
    }


def master_samples(
    samples: Sequence[float], source_rate: int, settings: MasteringSettings
) -> Tuple[List[float], Dict[str, Number]]:
    """Limit a floating waveform, then resample it to the delivery rate."""
    settings.validate()
    limited, limiter = lookahead_limit(
        samples,
        source_rate,
        input_gain_db=settings.input_gain_db,
        peak_limit_dbfs=settings.peak_limit_dbfs,
        lookahead_ms=settings.lookahead_ms,
        release_ms=settings.release_ms,
    )
    delivery = resample_linear(limited, source_rate, settings.sample_rate)
    return delivery, {**settings.record(), **limiter}


def pcm16_metrics(path: Union[str, Path]) -> Dict[str, Number]:
    """Return clipping, loudness, duration, and format evidence for a WAV."""
    path = Path(path)
    with wave.open(str(path), "rb") as source:
        channels = source.getnchannels()
        sample_width = source.getsampwidth()
        sample_rate = source.getframerate()
        frames = source.getnframes()
        payload = source.readframes(frames)
    if channels != 1 or sample_width != 2:
        raise ValueError(f"expected mono PCM16 WAV: {path}")
    samples = _pcm16_array(payload)
    magnitudes = [abs(sample) for sample in samples]
    peak = max(magnitudes, default=0)
    exact = sum(value >= 32767 for value in magnitudes)
    near = sum(value >= 32700 for value in magnitudes)
    rms = math.sqrt(sum(sample * sample for sample in samples) / max(1, len(samples))) / 32768
    return {
        "channels": channels,
        "sampleWidthBytes": sample_width,
        "sampleRate": sample_rate,
        "frames": frames,
        "durationSeconds": round(frames / sample_rate, 3),
        "peakDbfs": round(20 * math.log10(max(peak / 32768, 1e-12)), 4),
        "rmsDbfs": round(20 * math.log10(max(rms, 1e-12)), 3),
        "exactClipSamples": exact,
        "nearClipSamples": near,
        "nearClipPercent": round(100 * near / max(1, len(samples)), 6),
    }


def artifact_record(path: Union[str, Path], base_dir: Union[str, Path, None] = None) -> Dict[str, object]:
    path = Path(path)
    display = path.relative_to(Path(base_dir)).as_posix() if base_dir is not None else path.as_posix()
    return {"path": display, "bytes": path.stat().st_size, "sha256": sha256_file(path), **pcm16_metrics(path)}
