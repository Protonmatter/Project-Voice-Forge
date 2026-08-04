"""Benchmark the render pipeline's orchestration overhead and concurrency.

By default this uses a FakeBackend with configurable synthetic latency, so it
measures voforge's own scheduling (semaphore fan-out, cache checks, retries)
rather than any model. Opt into a real local backend to measure end-to-end
real-time factor:

    python benchmarks/bench_render.py                          # fake, 100 lines
    python benchmarks/bench_render.py --lines 500 --latency-ms 50 --jobs 8
    python benchmarks/bench_render.py --backend kokoro --lines 5
"""
import argparse
import asyncio
import pathlib
import sys
import tempfile
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))


def build_lines(count):
    return [{"who": "narrator", "text": f"Benchmark line number {index}."}
            for index in range(count)]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--backend", default="fake",
                        help="fake (default) or a real backend name, e.g. kokoro")
    parser.add_argument("--lines", type=int, default=100)
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--latency-ms", type=float, default=20.0,
                        help="synthetic per-line latency for the fake backend")
    args = parser.parse_args()

    from voforge.backends import FakeBackend, make_backend
    from voforge.core import render

    if args.backend == "fake":
        latency = args.latency_ms / 1000

        class SlowFake(FakeBackend):
            async def synth(self, *call):
                await asyncio.sleep(latency)
                await super().synth(*call)

        backend = SlowFake()
        cast = {"narrator": {"voice": "bench-voice"}}
    else:
        backend = make_backend(args.backend)
        cast = {"narrator": {"voice": "af_heart"}}

    lines = build_lines(args.lines)
    with tempfile.TemporaryDirectory() as td:
        started = time.perf_counter()
        counts = asyncio.run(render(lines, cast, td, jobs=args.jobs,
                                    backend=backend, log=lambda *a: None))
        elapsed = time.perf_counter() - started

    per_line = elapsed / max(1, args.lines)
    print(f"backend={args.backend} lines={args.lines} jobs={args.jobs}")
    print(f"wall {elapsed:.3f}s — {per_line * 1000:.1f} ms/line, counts {counts}")
    if args.backend == "fake":
        ideal = args.latency_ms / 1000 * args.lines / args.jobs
        print(f"ideal concurrent floor {ideal:.3f}s — overhead {elapsed - ideal:+.3f}s")


if __name__ == "__main__":
    main()
