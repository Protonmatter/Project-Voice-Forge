"""Benchmark the mastering/metrics hot path: pure Python vs the numpy path.

Run from the repository root (numpy required to see both paths):

    python benchmarks/bench_mastering.py            # full sweep
    python benchmarks/bench_mastering.py --smoke    # one short signal

The signal is deterministic (seeded noise + sine), so runs are comparable.
"""
import argparse
import math
import os
import pathlib
import random
import sys
import tempfile
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))


def build_signal(seconds, sample_rate):
    rng = random.Random(0xB0)
    count = int(seconds * sample_rate)
    return [
        0.4 * math.sin(2 * math.pi * 180 * index / sample_rate)
        + rng.uniform(-0.35, 0.35)
        for index in range(count)
    ]


def run_once(signal, sample_rate, workdir):
    from voforge.audio import MasteringSettings, master_samples, pcm16_metrics, write_pcm16_mono

    settings = MasteringSettings(input_gain_db=3.0, sample_rate=22050)
    started = time.perf_counter()
    delivery, _ = master_samples(signal, sample_rate, settings)
    out = workdir / "bench.wav"
    write_pcm16_mono(out, delivery, settings.sample_rate)
    metrics = pcm16_metrics(out)
    return time.perf_counter() - started, metrics


def timed(signal, sample_rate, pure, workdir):
    env_key = "VOFORGE_PURE_PYTHON"
    previous = os.environ.get(env_key)
    os.environ[env_key] = "1" if pure else ""
    if not pure:
        os.environ.pop(env_key, None)
    try:
        best = min(run_once(signal, sample_rate, workdir)[0] for _ in range(3))
    finally:
        if previous is None:
            os.environ.pop(env_key, None)
        else:
            os.environ[env_key] = previous
    return best


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--smoke", action="store_true", help="single short signal")
    args = parser.parse_args()

    try:
        import numpy  # noqa: F401
        have_numpy = True
    except ImportError:
        have_numpy = False
        print("numpy not installed — only the pure-Python path will run\n")

    sample_rate = 24000
    durations = [5] if args.smoke else [5, 30, 120]
    print(f"{'signal':>10} {'pure (s)':>10} {'numpy (s)':>10} {'speedup':>8}")
    with tempfile.TemporaryDirectory() as td:
        workdir = pathlib.Path(td)
        for seconds in durations:
            signal = build_signal(seconds, sample_rate)
            pure = timed(signal, sample_rate, True, workdir)
            if have_numpy:
                fast = timed(signal, sample_rate, False, workdir)
                print(f"{seconds:>9}s {pure:>10.3f} {fast:>10.3f} {pure / fast:>7.1f}x")
            else:
                print(f"{seconds:>9}s {pure:>10.3f} {'-':>10} {'-':>8}")


if __name__ == "__main__":
    main()
