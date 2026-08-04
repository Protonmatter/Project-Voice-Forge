"""voforge command-line interface."""
import argparse, asyncio, json, pathlib, sys

from .backends import make_backend
from .core import ConsentError, check_consent, load_lines, plan, render, validate
from .tones import TONES


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="voforge",
        description="Batch neural voice-over generator with tones and emotional styles.")
    ap.add_argument("--lines", type=pathlib.Path, help="JSON array or CSV of {who,text,...}")
    ap.add_argument("--cast", type=pathlib.Path, help="cast sheet JSON")
    ap.add_argument("--out", type=pathlib.Path, default=pathlib.Path("vo"))
    ap.add_argument("--name", choices=("hash", "id", "seq"), default="hash")
    ap.add_argument("--backend", choices=("edge", "azure", "xtts", "f5", "kokoro", "elevenlabs"),
                    default="edge",
                    help="edge: free stock voices, tones · azure: true emotional "
                         "styles · xtts: local voice cloning from a reference "
                         "recording · f5: seeded local cloning with an exact "
                         "reference transcript · kokoro: local stock voices · "
                         "elevenlabs: hosted cloning/synthesis")
    ap.add_argument("--extract-ref", nargs=2, metavar=("MEDIA", "OUT_WAV"),
                    help="pull a cloning reference out of any audio/video file")
    ap.add_argument("--record-ref", metavar="OUT_WAV",
                    help="record a cloning reference from the microphone")
    ap.add_argument("--start", type=float, help="--extract-ref start seconds")
    ap.add_argument("--duration", type=float, default=20,
                    help="--extract-ref / --record-ref length in seconds (default 20)")
    ap.add_argument("--device", help="--record-ref input device name")
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--backend-options", metavar="JSON",
                    help="backend constructor options as a JSON object, e.g. "
                         '\'{"device": "auto", "infer_settings": {"nfe_step": 16}}\'')
    ap.add_argument("--force", action="store_true", help="re-render existing files")
    ap.add_argument("--dry-run", action="store_true",
                    help="show what would render (voice/tone/style per line), touch nothing")
    ap.add_argument("--list-voices", nargs="?", const="", metavar="FILTER",
                    help="list available voices (optionally filtered)")
    ap.add_argument("--list-tones", action="store_true", help="list built-in tone presets")
    ap.add_argument("--audition", nargs=2, metavar=("VOICE", "TEXT"),
                    help="render one sample to <out>/audition.<backend extension> (honors --tone)")
    ap.add_argument("--tone", help="tone preset for --audition")
    a = ap.parse_args(argv)

    backend_options = {}
    if a.backend_options:
        try:
            backend_options = json.loads(a.backend_options)
        except json.JSONDecodeError as e:
            print(f"voforge: --backend-options is not valid JSON: {e}", file=sys.stderr)
            return 2
        if not isinstance(backend_options, dict):
            print("voforge: --backend-options must be a JSON object", file=sys.stderr)
            return 2

    if a.extract_ref:
        from .refs import extract_ref
        src, out = a.extract_ref
        p = extract_ref(src, out, start=a.start, duration=a.duration)
        print(f"wrote {p} — use it as a speaker's \"ref\" with --backend xtts")
        return 0

    if a.record_ref:
        from .refs import record_ref
        p = record_ref(a.record_ref, seconds=int(a.duration), device=a.device)
        print(f"wrote {p} — use it as a speaker's \"ref\" with --backend xtts")
        return 0

    if a.list_tones:
        for name, delta in TONES.items():
            print(f"{name:9} {delta or '(base voice)'}")
        return 0

    if a.list_voices is not None:
        import edge_tts
        voices = asyncio.run(edge_tts.list_voices())
        for v in voices:
            if a.list_voices.lower() in v["ShortName"].lower():
                tags = ", ".join(v.get("VoiceTag", {}).get("VoicePersonalities", []))
                print(f'{v["ShortName"]:34} {v["Gender"]:7} {tags}')
        return 0

    if a.audition:
        if a.backend == "f5":
            print("voforge: F5 audition needs a lines/cast pair with ref_text and seed",
                  file=sys.stderr)
            return 2
        voice, text = a.audition
        backend = make_backend(a.backend, **backend_options)
        line = {"who": "_audition", "text": text}
        if a.tone:
            line["tone"] = a.tone
        cast = {"_audition": {"voice": voice}}
        a.out.mkdir(parents=True, exist_ok=True)
        from .tones import resolve
        v, p, s, d = resolve(line, cast["_audition"], cast, backend.styles)
        audition_path = a.out / f"audition.{backend.ext}"
        asyncio.run(backend.synth(text, v, p, s, d, audition_path))
        print(f"wrote {audition_path}  prosody={p}")
        return 0

    if not a.lines or not a.cast:
        ap.error("--lines and --cast are required (or use --list-voices / "
                 "--list-tones / --audition / --extract-ref / --record-ref)")

    try:
        lines = load_lines(a.lines)
        cast = json.loads(a.cast.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        print(f"voforge: {e}", file=sys.stderr)
        return 2

    problems = validate(lines, cast)
    if problems:
        print("voforge: input problems:", file=sys.stderr)
        for p in problems:
            print("  " + p, file=sys.stderr)
        return 2

    cloning = a.backend in ("xtts", "f5", "elevenlabs")
    ext = {"xtts": "wav", "f5": "wav", "kokoro": "wav"}.get(a.backend, "mp3")
    if a.backend == "f5":
        for index, line in enumerate(lines, 1):
            speaker = cast.get(line.get("who")) or cast.get("_default") or {}
            ref_text = speaker.get("ref_text") if isinstance(speaker, dict) else None
            if not isinstance(ref_text, str) or not ref_text.strip():
                problems.append(f"line {index}: F5 speaker needs an exact ref_text transcript")
            if not isinstance(line.get("seed"), int) or isinstance(line.get("seed"), bool):
                problems.append(f"line {index}: F5 requires an integer seed")
        if problems:
            print("voforge: input problems:", file=sys.stderr)
            for p in problems:
                print("  " + p, file=sys.stderr)
            return 2
    # refuse unconsented clones before loading an expensive model / touching an API
    unconsented = check_consent(cast, cloning)
    if unconsented:
        print("voforge: cloned voices require explicit permission — add "
              '"consent": true to these cast entries once you have the right '
              f"to use them: {', '.join(unconsented)}", file=sys.stderr)
        return 2
    if a.dry_run:
        rows = plan(lines, cast, a.out, a.name,
                    backend_styles=(a.backend == "azure"), cloning=cloning, ext=ext,
                    backend_name=a.backend)
        todo = 0
        for r in rows:
            if r.get("error"):
                state = "error "
            elif not r["exists"]:
                state = "RENDER"
            elif r.get("stale") is True:
                state = "STALE "   # exists, but rendered from different inputs
            else:
                state = "exists"
            if state in ("RENDER", "STALE "):
                todo += 1
            extra = r.get("error") or f'{r.get("voice","")}' \
                + (f' style={r["style"]}' if r.get("style") else "") \
                + (f' {r["prosody"]}' if r.get("prosody") else "")
            print(f"{state}  {r['name']}  {r['who']:10} {extra}")
        print(f"-- {todo} to render, {sum(1 for r in rows if r['exists'])} existing, "
              f"{sum(1 for r in rows if r.get('error'))} errors")
        return 0

    backend = make_backend(a.backend, **backend_options)
    try:
        counts = asyncio.run(render(lines, cast, a.out, a.name, a.jobs, a.force,
                                    backend=backend))
    except ConsentError as e:
        print(f"voforge: {e}", file=sys.stderr)
        return 2
    return 1 if counts["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
