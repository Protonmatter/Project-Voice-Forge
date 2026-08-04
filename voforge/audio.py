"""Deterministic mono PCM16 mastering and provenance helpers.

Synthesis backends may return floating-point samples at arbitrary rates. These
helpers normalize delivery before quantization so clipping cannot be hidden in
an already-saturated PCM file.

When numpy is importable (it arrives transitively with every torch-backed
backend, or via ``pip install 'voforge[perf]'``) the sample-level passes run
vectorized. The numpy path is bit-exact with the pure-Python path: identical
IEEE-754 elementwise operations, an exact int64 sum for RMS, and the same
half-to-even rounding — so evidence metrics do not depend on which path ran.
Set ``VOFORGE_PURE_PYTHON=1`` to force the pure-Python path.
"""
from __future__ import annotations

import hashlib
import math
import os
import sys
import wave
from array import array
from collections import deque
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Dict, List, Sequence, Tuple, Union

try:
    import numpy as _np
except ImportError:  # the base install carries no heavy dependencies
    _np = None


Number = Union[int, float]


def _use_numpy() -> bool:
    return _np is not None and os.environ.get("VOFORGE_PURE_PYTHON") != "1"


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


def float_samples(samples) -> List[float]:
    """Flatten backend output (list, array, tensor-derived) to a float list."""
    if _use_numpy():
        return _np.asarray(samples, dtype=_np.float64).reshape(-1).tolist()
    return [float(sample) for sample in samples]


def peak_magnitude(samples: Sequence[float]) -> float:
    """The absolute peak of a float waveform (0 for an empty one)."""
    if _use_numpy() and len(samples):
        return float(_np.abs(_np.asarray(samples, dtype=_np.float64)).max())
    return max(map(abs, samples), default=0)


def read_pcm16_mono(path: Union[str, Path]) -> Tuple[int, List[float]]:
    path = Path(path)
    with wave.open(str(path), "rb") as source:
        if source.getnchannels() != 1 or source.getsampwidth() != 2:
            raise ValueError(f"expected mono PCM16 WAV: {path}")
        sample_rate = source.getframerate()
        payload = source.readframes(source.getnframes())
    if _use_numpy():
        decoded = _np.frombuffer(payload, dtype="<i2").astype(_np.float64) / 32768.0
        return sample_rate, decoded.tolist()
    return sample_rate, [sample / 32768.0 for sample in _pcm16_array(payload)]


def _encode_pcm16_py(samples: Sequence[float]) -> array:
    return array(
        "h",
        [round(max(-1.0, min(32767 / 32768, float(sample))) * 32768) for sample in samples],
    )


def _encode_pcm16_np(samples: Sequence[float]) -> bytes:
    values = _np.asarray(samples, dtype=_np.float64)
    # Match the pure path exactly: min(ceiling, s) keeps the ceiling when s is
    # NaN (the comparison is False), so replace NaN before clipping.
    ceiling = 32767 / 32768
    values = _np.where(_np.isnan(values), ceiling, values)
    values = _np.clip(values, -1.0, ceiling) * 32768
    return _np.rint(values).astype("<i2").tobytes()


def write_pcm16_mono(path: Union[str, Path], samples: Sequence[float], sample_rate: int) -> None:
    if sample_rate <= 0:
        raise ValueError("sample_rate must be positive")
    if _use_numpy():
        payload = _encode_pcm16_np(samples)
    else:
        encoded = _encode_pcm16_py(samples)
        if sys.byteorder != "little":
            encoded.byteswap()
        payload = encoded.tobytes()
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as target:
        target.setnchannels(1)
        target.setsampwidth(2)
        target.setframerate(sample_rate)
        target.writeframes(payload)


def _resample_linear_py(samples: Sequence[float], ratio: float, output_length: int) -> List[float]:
    output: List[float] = []
    for index in range(output_length):
        position = index * ratio
        left = min(int(position), len(samples) - 1)
        right = min(left + 1, len(samples) - 1)
        fraction = position - left
        output.append(float(samples[left]) + (float(samples[right]) - float(samples[left])) * fraction)
    return output


def _resample_linear_np(samples, ratio: float, output_length: int):
    values = _np.asarray(samples, dtype=_np.float64)
    positions = _np.arange(output_length, dtype=_np.float64) * ratio
    left = _np.minimum(positions.astype(_np.int64), len(values) - 1)
    right = _np.minimum(left + 1, len(values) - 1)
    fraction = positions - left
    return values[left] + (values[right] - values[left]) * fraction


def resample_linear(samples: Sequence[float], source_rate: int, target_rate: int) -> List[float]:
    """Deterministic linear resampling suitable for spoken-word delivery."""
    if source_rate <= 0 or target_rate <= 0:
        raise ValueError("sample rates must be positive")
    if not len(samples):
        return []
    if source_rate == target_rate:
        return [float(sample) for sample in samples]
    output_length = max(1, round(len(samples) * target_rate / source_rate))
    ratio = source_rate / target_rate
    if _use_numpy():
        return _resample_linear_np(samples, ratio, output_length).tolist()
    return _resample_linear_py(samples, ratio, output_length)


def _limiter_envelope(required: Sequence[float], release_coefficient: float) -> Tuple[List[float], float]:
    """The limiter's sequential attack/release recursion (shared by both paths)."""
    envelope = 1.0
    minimum_envelope = 1.0
    envelopes: List[float] = []
    for value in required:
        if value < envelope:
            envelope = value
        else:
            envelope += (value - envelope) * release_coefficient
        if envelope < minimum_envelope:
            minimum_envelope = envelope
        envelopes.append(envelope)
    return envelopes, minimum_envelope


def _limit_py(samples, lookahead, ceiling, release_coefficient):
    boosted = list(samples)
    magnitudes = [abs(sample) for sample in boosted]
    window: deque = deque()

    def add(index: int) -> None:
        while window and magnitudes[window[-1]] <= magnitudes[index]:
            window.pop()
        window.append(index)

    for index in range(min(len(samples), lookahead + 1)):
        add(index)
    required: List[float] = []
    for index in range(len(boosted)):
        while window and window[0] < index:
            window.popleft()
        future_index = index + lookahead
        if future_index < len(samples) and (not window or future_index > window[-1]):
            add(future_index)
        future_peak = magnitudes[window[0]] if window else magnitudes[index]
        required.append(min(1.0, ceiling / max(future_peak, 1e-12)))
    envelopes, minimum_envelope = _limiter_envelope(required, release_coefficient)
    output = [
        max(-ceiling, min(ceiling, sample * envelope))
        for sample, envelope in zip(boosted, envelopes)
    ]
    peak = max(map(abs, output), default=0)
    return output, minimum_envelope, peak


def _sliding_forward_max(magnitudes, window_size: int):
    """future[i] = max(magnitudes[i : i + window_size]) clipped to the array end."""
    count = len(magnitudes)
    suffix = _np.maximum.accumulate(magnitudes[::-1])[::-1]
    if count <= window_size:
        return suffix
    head = _np.lib.stride_tricks.sliding_window_view(magnitudes, window_size).max(axis=1)
    return _np.concatenate([head, suffix[count - window_size + 1:]])


def _limit_np(samples, lookahead, ceiling, release_coefficient):
    boosted = _np.asarray(samples, dtype=_np.float64)
    magnitudes = _np.abs(boosted)
    future_peak = _sliding_forward_max(magnitudes, lookahead + 1)
    required = _np.minimum(1.0, ceiling / _np.maximum(future_peak, 1e-12))
    envelopes, minimum_envelope = _limiter_envelope(required.tolist(), release_coefficient)
    output = _np.clip(boosted * _np.asarray(envelopes, dtype=_np.float64), -ceiling, ceiling)
    peak = float(_np.abs(output).max()) if len(output) else 0
    return output.tolist(), minimum_envelope, peak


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
    if not len(samples):
        return [], {"minimumLimiterGainDb": 0.0, "outputPeakDbfs": -240.0}
    gain = 10 ** (input_gain_db / 20)
    lookahead = max(1, round(sample_rate * lookahead_ms / 1000))
    ceiling = 10 ** (peak_limit_dbfs / 20)
    release_coefficient = 1 - math.exp(-1 / max(1, sample_rate * release_ms / 1000))
    if _use_numpy():
        boosted = _np.asarray(samples, dtype=_np.float64) * gain
        output, minimum_envelope, peak = _limit_np(boosted, lookahead, ceiling, release_coefficient)
    else:
        boosted = [float(sample) * gain for sample in samples]
        output, minimum_envelope, peak = _limit_py(boosted, lookahead, ceiling, release_coefficient)
    return output, {
        "minimumLimiterGainDb": round(20 * math.log10(max(minimum_envelope, 1e-12)), 6),
        "outputPeakDbfs": round(20 * math.log10(max(peak, 1e-12)), 4),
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
    if _use_numpy():
        # abs() before widening would overflow int16 at -32768; widen first.
        samples = _np.frombuffer(payload, dtype="<i2").astype(_np.int64)
        magnitudes = _np.abs(samples)
        peak = int(magnitudes.max()) if len(magnitudes) else 0
        exact = int((magnitudes >= 32767).sum())
        near = int((magnitudes >= 32700).sum())
        square_sum = int(_np.dot(samples, samples))  # exact in int64
        count = len(samples)
    else:
        samples = _pcm16_array(payload)
        magnitudes = [abs(sample) for sample in samples]
        peak = max(magnitudes, default=0)
        exact = sum(value >= 32767 for value in magnitudes)
        near = sum(value >= 32700 for value in magnitudes)
        square_sum = sum(sample * sample for sample in samples)
        count = len(samples)
    rms = math.sqrt(square_sum / max(1, count)) / 32768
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
        "nearClipPercent": round(100 * near / max(1, count), 6),
    }


def artifact_record(
    path: Union[str, Path],
    base_dir: Union[str, Path, None] = None,
    *,
    precomputed_metrics: Union[Dict[str, Number], None] = None,
    precomputed_sha256: Union[str, None] = None,
) -> Dict[str, object]:
    """Provenance record for a rendered artifact.

    Backends that mastered the file in-process already hold its metrics and
    hash; passing them here skips a redundant full decode of the WAV.
    """
    path = Path(path)
    display = path.relative_to(Path(base_dir)).as_posix() if base_dir is not None else path.as_posix()
    metrics = precomputed_metrics if precomputed_metrics is not None else pcm16_metrics(path)
    digest = precomputed_sha256 if precomputed_sha256 is not None else sha256_file(path)
    return {"path": display, "bytes": path.stat().st_size, "sha256": digest, **metrics}
