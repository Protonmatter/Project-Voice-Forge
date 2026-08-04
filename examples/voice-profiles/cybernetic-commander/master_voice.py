"""Deterministically master a dry voice render with the profile's A/B preset.

The utility requires an FFmpeg build containing the Rubber Band and EBU R128
filters. It keeps generated audio under the profile's ignored ``out/`` tree by
convention, calibrates short-form loudness from measured output, and writes a
machine-readable manifest next to the mastered WAV.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence


REQUIRED_FILTERS = (
    "rubberband",
    "equalizer",
    "acompressor",
    "asoftclip",
    "loudnorm",
    "aresample",
)


@dataclass(frozen=True)
class MasteringPreset:
    """Auditable defaults for the Cybernetic Commander A/B master."""

    tempo_scale: float = 0.93
    pitch_semitones: float = -0.75
    chest_frequency_hz: float = 115.0
    chest_gain_db: float = 1.7
    chest_q: float = 0.85
    mud_frequency_hz: float = 310.0
    mud_gain_db: float = -2.2
    mud_q: float = 1.10
    presence_frequency_hz: float = 3200.0
    presence_gain_db: float = 1.5
    presence_q: float = 0.80
    upper_presence_frequency_hz: float = 4700.0
    upper_presence_gain_db: float = 0.9
    upper_presence_q: float = 1.10
    compressor_threshold: float = 0.05
    compressor_ratio: float = 3.0
    compressor_attack_ms: float = 8.0
    compressor_release_ms: float = 110.0
    compressor_makeup_db: float = 2.0
    saturation_threshold: float = 0.85
    saturation_output: float = 0.98
    saturation_parameter: float = 0.8
    saturation_oversample: int = 4
    target_lufs: float = -16.5
    true_peak_ceiling_dbtp: float = -1.0
    true_peak_safety_db: float = 0.1
    loudness_tolerance_lu: float = 0.05
    max_loudness_passes: int = 4
    sample_rate_hz: int = 24000

    def validate(self) -> None:
        if not 0.01 <= self.tempo_scale <= 100:
            raise ValueError("tempo_scale must be between 0.01 and 100")
        if not -24 <= self.pitch_semitones <= 24:
            raise ValueError("pitch_semitones must be between -24 and 24")
        if not -70 <= self.target_lufs <= -5:
            raise ValueError("target_lufs must be between -70 and -5")
        if not -9 <= self.true_peak_ceiling_dbtp <= 0:
            raise ValueError("true_peak_ceiling_dbtp must be between -9 and 0")
        if self.true_peak_safety_db < 0:
            raise ValueError("true_peak_safety_db cannot be negative")
        if self.loudness_tolerance_lu <= 0:
            raise ValueError("loudness_tolerance_lu must be positive")
        if self.max_loudness_passes < 1:
            raise ValueError("max_loudness_passes must be at least one")
        if self.sample_rate_hz != 24000:
            raise ValueError("this delivery preset requires 24 kHz output")

    @property
    def pitch_scale(self) -> float:
        return 2.0 ** (self.pitch_semitones / 12.0)

    @property
    def normalizer_peak_ceiling_dbtp(self) -> float:
        return self.true_peak_ceiling_dbtp - self.true_peak_safety_db


def _run(command: Sequence[str]) -> subprocess.CompletedProcess:
    result = subprocess.run(
        list(command), capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "unknown FFmpeg error")[-6000:]
        raise RuntimeError("FFmpeg failed:\n{}".format(detail))
    return result


def resolve_ffmpeg(explicit: Optional[str] = None) -> str:
    """Resolve FFmpeg without downloading or mutating the environment."""

    candidates = [explicit, os.environ.get("VOFORGE_FFMPEG"), shutil.which("ffmpeg")]
    try:
        import imageio_ffmpeg  # type: ignore

        candidates.append(imageio_ffmpeg.get_ffmpeg_exe())
    except (ImportError, RuntimeError):
        pass
    for candidate in candidates:
        if not candidate:
            continue
        resolved = shutil.which(candidate) or candidate
        path = Path(resolved)
        if path.is_file():
            return str(path.resolve())
    raise FileNotFoundError(
        "FFmpeg was not found; pass --ffmpeg, set VOFORGE_FFMPEG, or install "
        "voforge[media]"
    )


def validate_ffmpeg_filters(ffmpeg: str) -> None:
    output = _run([ffmpeg, "-hide_banner", "-filters"]).stdout
    missing = [name for name in REQUIRED_FILTERS if not re.search(
        r"\b{}\b".format(re.escape(name)), output
    )]
    if missing:
        raise RuntimeError(
            "FFmpeg is missing required filters: {}".format(", ".join(missing))
        )


def ffmpeg_identity(ffmpeg: str) -> Dict[str, object]:
    first_line = _run([ffmpeg, "-version"]).stdout.splitlines()
    return {
        "executable": Path(ffmpeg).name,
        "version": first_line[0] if first_line else "unknown",
        "requiredFilters": list(REQUIRED_FILTERS),
    }


def build_transform_filter(preset: MasteringPreset) -> str:
    """Return the deterministic pre-loudness filter chain."""

    preset.validate()
    makeup = 10.0 ** (preset.compressor_makeup_db / 20.0)
    return ",".join(
        [
            (
                "rubberband=tempo={tempo:.12g}:pitch={pitch:.12g}:"
                "formant=preserved:transients=crisp:detector=compound:"
                "phase=laminar:window=standard:smoothing=off:pitchq=quality"
            ).format(tempo=preset.tempo_scale, pitch=preset.pitch_scale),
            "equalizer=f={:.12g}:t=q:w={:.12g}:g={:.12g}:precision=f64".format(
                preset.chest_frequency_hz, preset.chest_q, preset.chest_gain_db
            ),
            "equalizer=f={:.12g}:t=q:w={:.12g}:g={:.12g}:precision=f64".format(
                preset.mud_frequency_hz, preset.mud_q, preset.mud_gain_db
            ),
            "equalizer=f={:.12g}:t=q:w={:.12g}:g={:.12g}:precision=f64".format(
                preset.presence_frequency_hz,
                preset.presence_q,
                preset.presence_gain_db,
            ),
            "equalizer=f={:.12g}:t=q:w={:.12g}:g={:.12g}:precision=f64".format(
                preset.upper_presence_frequency_hz,
                preset.upper_presence_q,
                preset.upper_presence_gain_db,
            ),
            (
                "acompressor=threshold={threshold:.12g}:ratio={ratio:.12g}:"
                "attack={attack:.12g}:release={release:.12g}:"
                "makeup={makeup:.12g}:knee=2.8:link=average:detection=rms:mix=1"
            ).format(
                threshold=preset.compressor_threshold,
                ratio=preset.compressor_ratio,
                attack=preset.compressor_attack_ms,
                release=preset.compressor_release_ms,
                makeup=makeup,
            ),
            (
                "asoftclip=type=tanh:threshold={threshold:.12g}:"
                "output={output:.12g}:param={parameter:.12g}:oversample={oversample}"
            ).format(
                threshold=preset.saturation_threshold,
                output=preset.saturation_output,
                parameter=preset.saturation_parameter,
                oversample=preset.saturation_oversample,
            ),
            "aresample={}".format(preset.sample_rate_hz),
        ]
    )


def parse_loudnorm_json(stderr: str) -> Dict[str, str]:
    blocks = re.findall(r'\{\s*"input_i".*?\}', stderr, flags=re.DOTALL)
    if not blocks:
        raise ValueError("FFmpeg output did not contain loudnorm JSON")
    parsed = json.loads(blocks[-1])
    required = (
        "input_i",
        "input_tp",
        "input_lra",
        "input_thresh",
        "target_offset",
    )
    missing = [key for key in required if key not in parsed]
    if missing:
        raise ValueError("loudnorm JSON is missing: {}".format(", ".join(missing)))
    return parsed


def measure_loudness(
    ffmpeg: str,
    source: Path,
    target_lufs: float,
    true_peak_dbtp: float,
) -> Dict[str, str]:
    loudnorm = "loudnorm=I={}:LRA=7:TP={}:print_format=json".format(
        target_lufs, true_peak_dbtp
    )
    result = _run(
        [
            ffmpeg,
            "-hide_banner",
            "-nostdin",
            "-i",
            str(source),
            "-af",
            loudnorm,
            "-f",
            "null",
            os.devnull,
        ]
    )
    return parse_loudnorm_json(result.stderr)


def build_second_pass_filter(
    preset: MasteringPreset, setpoint_lufs: float, measured: Dict[str, str]
) -> str:
    return (
        "loudnorm=I={target}:LRA=7:TP={peak}:measured_I={input_i}:"
        "measured_LRA={input_lra}:measured_TP={input_tp}:"
        "measured_thresh={input_thresh}:offset={offset}:"
        "linear=true:print_format=json,aresample={rate}"
    ).format(
        target=setpoint_lufs,
        peak=preset.normalizer_peak_ceiling_dbtp,
        input_i=measured["input_i"],
        input_lra=measured["input_lra"],
        input_tp=measured["input_tp"],
        input_thresh=measured["input_thresh"],
        offset=measured["target_offset"],
        rate=preset.sample_rate_hz,
    )


def next_loudness_setpoint(
    current_setpoint: float,
    target_lufs: float,
    measured_lufs: float,
    previous_setpoint: Optional[float] = None,
    previous_measured_lufs: Optional[float] = None,
) -> float:
    """Compensate EBU output, interpolating when measurements bracket target."""

    if previous_setpoint is not None and previous_measured_lufs is not None:
        previous_error = previous_measured_lufs - target_lufs
        current_error = measured_lufs - target_lufs
        denominator = measured_lufs - previous_measured_lufs
        if previous_error * current_error <= 0 and abs(denominator) > 1e-9:
            return previous_setpoint + (
                (target_lufs - previous_measured_lufs)
                * (current_setpoint - previous_setpoint)
                / denominator
            )
    return current_setpoint + (target_lufs - measured_lufs)


def inspect_pcm_wav(path: Path) -> Dict[str, object]:
    """Read RIFF format metadata, including WAVE_FORMAT_EXTENSIBLE PCM24."""

    with path.open("rb") as stream:
        if stream.read(4) != b"RIFF":
            raise ValueError("expected a RIFF WAV file")
        stream.read(4)
        if stream.read(4) != b"WAVE":
            raise ValueError("expected a WAVE file")
        fmt = None
        data_size = None
        while True:
            header = stream.read(8)
            if not header:
                break
            if len(header) != 8:
                raise ValueError("truncated WAV chunk header")
            chunk_id, chunk_size = struct.unpack("<4sI", header)
            payload = stream.read(chunk_size)
            if len(payload) != chunk_size:
                raise ValueError("truncated WAV chunk")
            if chunk_size % 2:
                stream.read(1)
            if chunk_id == b"fmt ":
                if len(payload) < 16:
                    raise ValueError("invalid WAV fmt chunk")
                fmt = struct.unpack_from("<HHIIHH", payload)
                format_tag = fmt[0]
                if format_tag == 0xFFFE:
                    if len(payload) < 40:
                        raise ValueError("invalid extensible WAV fmt chunk")
                    format_tag = struct.unpack_from("<H", payload, 24)[0]
                if format_tag != 1:
                    raise ValueError("expected integer PCM WAV output")
            elif chunk_id == b"data":
                data_size = chunk_size
        if fmt is None or data_size is None:
            raise ValueError("WAV is missing fmt or data chunk")
    _, channels, sample_rate, _, block_align, bits_per_sample = fmt
    if not block_align:
        raise ValueError("WAV block alignment cannot be zero")
    frames = data_size // block_align
    return {
        "container": "WAV",
        "channels": channels,
        "sampleRateHz": sample_rate,
        "bitsPerSample": bits_per_sample,
        "frames": frames,
        "durationSeconds": round(frames / float(sample_rate), 6),
        "bytes": path.stat().st_size,
    }


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_json_atomic(path: Path, document: Dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(path.parent),
            prefix=".{}-".format(path.name),
            suffix=".tmp",
            delete=False,
        ) as stream:
            temporary = Path(stream.name)
            stream.write(json.dumps(document, indent=2) + "\n")
        os.replace(str(temporary), str(path))
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def _manifest_path(path: Path, manifest_parent: Path) -> str:
    try:
        return os.path.relpath(str(path), str(manifest_parent))
    except ValueError:
        return path.name


def master_voice(
    source: Path,
    output: Path,
    manifest: Path,
    ffmpeg: str,
    preset: MasteringPreset,
    force: bool = False,
) -> Dict[str, object]:
    """Render, calibrate, validate, and atomically publish one local master."""

    preset.validate()
    source = source.resolve()
    output = output.resolve()
    manifest = manifest.resolve()
    if not source.is_file():
        raise FileNotFoundError("input WAV does not exist: {}".format(source))
    if source == output:
        raise ValueError("input and output paths must differ")
    if output.suffix.lower() != ".wav":
        raise ValueError("output must use a .wav extension")
    if not force and (output.exists() or manifest.exists()):
        raise FileExistsError("output or manifest exists; pass --force to replace it")
    validate_ffmpeg_filters(ffmpeg)
    ffmpeg_record = ffmpeg_identity(ffmpeg)
    output.parent.mkdir(parents=True, exist_ok=True)
    transform_filter = build_transform_filter(preset)
    attempts: List[Dict[str, object]] = []

    with tempfile.TemporaryDirectory(prefix="voforge-master-", dir=str(output.parent)) as td:
        temporary = Path(td)
        pre_master = temporary / "pre-master-f32.wav"
        _run(
            [
                ffmpeg,
                "-hide_banner",
                "-nostdin",
                "-y",
                "-i",
                str(source),
                "-af",
                transform_filter,
                "-ar",
                str(preset.sample_rate_hz),
                "-ac",
                "1",
                "-c:a",
                "pcm_f32le",
                str(pre_master),
            ]
        )
        setpoint = preset.target_lufs
        previous_setpoint = None
        previous_measured_lufs = None
        accepted = None
        for attempt_number in range(1, preset.max_loudness_passes + 1):
            first_pass = measure_loudness(
                ffmpeg,
                pre_master,
                setpoint,
                preset.normalizer_peak_ceiling_dbtp,
            )
            second_pass = build_second_pass_filter(preset, setpoint, first_pass)
            candidate = temporary / "candidate-{}.wav".format(attempt_number)
            _run(
                [
                    ffmpeg,
                    "-hide_banner",
                    "-nostdin",
                    "-y",
                    "-i",
                    str(pre_master),
                    "-af",
                    second_pass,
                    "-ar",
                    str(preset.sample_rate_hz),
                    "-ac",
                    "1",
                    "-c:a",
                    "pcm_s24le",
                    str(candidate),
                ]
            )
            verification = measure_loudness(
                ffmpeg,
                candidate,
                preset.target_lufs,
                preset.true_peak_ceiling_dbtp,
            )
            measured_lufs = float(verification["input_i"])
            measured_peak = float(verification["input_tp"])
            error = preset.target_lufs - measured_lufs
            attempt = {
                "attempt": attempt_number,
                "setpointLufs": round(setpoint, 4),
                "measuredLufs": measured_lufs,
                "measuredTruePeakDbtp": measured_peak,
                "errorLu": round(error, 4),
                "secondPassFilter": second_pass,
            }
            attempts.append(attempt)
            if (
                abs(error) <= preset.loudness_tolerance_lu
                and measured_peak <= preset.true_peak_ceiling_dbtp + 0.01
            ):
                accepted = (candidate, verification)
                break
            calibrated = next_loudness_setpoint(
                setpoint,
                preset.target_lufs,
                measured_lufs,
                previous_setpoint,
                previous_measured_lufs,
            )
            previous_setpoint = setpoint
            previous_measured_lufs = measured_lufs
            setpoint = calibrated
        if accepted is None:
            raise RuntimeError(
                "master did not meet loudness/true-peak gates after {} passes: {}".format(
                    preset.max_loudness_passes, json.dumps(attempts, sort_keys=True)
                )
            )
        candidate, verification = accepted
        output_format = inspect_pcm_wav(candidate)
        if (
            output_format["sampleRateHz"] != preset.sample_rate_hz
            or output_format["channels"] != 1
            or output_format["bitsPerSample"] != 24
        ):
            raise RuntimeError("mastered output does not satisfy 24 kHz mono PCM24")
        os.replace(str(candidate), str(output))

    document: Dict[str, object] = {
        "schemaVersion": 1,
        "profile": "cybernetic-commander",
        "input": {
            "path": _manifest_path(source, manifest.parent),
            "sha256": sha256_file(source),
        },
        "output": {
            "path": _manifest_path(output, manifest.parent),
            "sha256": sha256_file(output),
            **output_format,
            "integratedLufsMeasured": float(verification["input_i"]),
            "truePeakDbtpMeasured": float(verification["input_tp"]),
            "loudnessRangeLuMeasured": float(verification["input_lra"]),
            "loudnessGatePassed": abs(
                preset.target_lufs - float(verification["input_i"])
            )
            <= preset.loudness_tolerance_lu,
            "truePeakGatePassed": float(verification["input_tp"])
            <= preset.true_peak_ceiling_dbtp + 0.01,
        },
        "preset": {
            **asdict(preset),
            "pitchScale": round(preset.pitch_scale, 12),
            "normalizerPeakCeilingDbtp": preset.normalizer_peak_ceiling_dbtp,
        },
        "transformFilter": transform_filter,
        "loudnessCalibration": attempts,
        "ffmpeg": ffmpeg_record,
        "qa": {
            "status": "requires dry/mastered A/B, ASR comparison, and human review",
            "knownRisk": (
                "formant-preserving time/pitch processing can reduce intelligibility "
                "even when loudness and peak gates pass"
            ),
        },
    }
    _write_json_atomic(manifest, document)
    return document


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Master a dry Cybernetic Commander WAV and record evidence."
    )
    parser.add_argument("input", type=Path, help="dry input WAV")
    parser.add_argument("output", type=Path, help="mastered PCM24 WAV")
    parser.add_argument(
        "--manifest", type=Path, help="output manifest; defaults beside the WAV"
    )
    parser.add_argument("--ffmpeg", help="path to an FFmpeg executable")
    parser.add_argument("--force", action="store_true", help="replace existing outputs")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    manifest = args.manifest or args.output.with_suffix(".json")
    ffmpeg = resolve_ffmpeg(args.ffmpeg)
    document = master_voice(
        args.input,
        args.output,
        manifest,
        ffmpeg,
        MasteringPreset(),
        force=args.force,
    )
    print(json.dumps({"output": document["output"], "manifest": str(manifest)}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
