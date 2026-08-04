"""Synthesis backends.

edge   — free, no key, Microsoft neural voices via edge-tts. Prosody only:
         tones work, acted styles degrade to tones.
azure  — Azure Speech (needs AZURE_SPEECH_KEY + AZURE_SPEECH_REGION env vars).
         Full SSML: true express-as emotional styles with styledegree, plus
         prosody and break tags for beats.
xtts   — LOCAL voice cloning (Coqui XTTS-v2). Speakers carry a "ref" wav —
         a mic recording or a clip extracted from any audio/video — instead
         of a stock voice name. Free, offline after the first model download,
         needs `pip install coqui-tts` (torch). Cloned speakers must declare
         "consent": true in the cast sheet.
f5     — LOCAL deterministic reference-conditioned synthesis with fixed seeds,
         exact reference transcripts, clipping-safe mastering, and evidence.
kokoro — LOCAL stock-voice synthesis with speed control. It does not clone a
         reference speaker and does not claim an identity match.
elevenlabs — API voice cloning/synthesis (ELEVENLABS_API_KEY env var). The
         most natural output; speakers use a "voice_id" from your ElevenLabs
         account (including instant-cloned voices). Same consent rule for
         cloned voices.
fake   — writes tiny placeholder files; used by the test suite and --dry-run
         style verification without touching the network.
"""
import asyncio, contextlib, json, math, os, re, urllib.request
from dataclasses import replace
from xml.sax.saxutils import escape

from .audio import (MasteringSettings, float_samples, master_samples,
                    pcm16_metrics, peak_magnitude, sha256_file, write_pcm16_mono)


def resolve_device(requested="auto"):
    """Resolve a device request to a concrete torch device string.

    "auto" prefers cuda, then mps, then cpu; explicit values pass through
    unchanged. Without torch installed everything resolves to "cpu".
    """
    requested = str(requested or "auto")
    if requested != "auto":
        return requested
    try:
        import torch
    except ImportError:
        return "cpu"
    if torch.cuda.is_available():
        return "cuda"
    mps = getattr(getattr(torch, "backends", None), "mps", None)
    if mps is not None and mps.is_available():
        return "mps"
    return "cpu"


def _inference_ctx():
    """torch.inference_mode() when torch is present — no autograd bookkeeping."""
    try:
        import torch
    except ImportError:
        return contextlib.nullcontext()
    return torch.inference_mode()


class EdgeBackend:
    name = "edge"
    ext = "mp3"
    styles = False
    clones = False

    def __init__(self):
        try:
            import edge_tts
        except ImportError:
            raise SystemExit("the edge backend needs: pip install edge-tts")
        self._et = edge_tts

    async def synth(self, text, voice, prosody, style, degree, out_path):
        kwargs = {k: v for k, v in prosody.items() if k in ("rate", "pitch", "volume")}
        await self._et.Communicate(text, voice, **kwargs).save(str(out_path))


class AzureBackend:
    """Azure Cognitive Services TTS. Untested without a subscription key —
    implemented to the documented REST contract; report issues if the service
    shifts. Beats: '…' and '—' in text become 350ms breaks."""
    name = "azure"
    ext = "mp3"
    styles = True
    clones = False
    FORMAT = "audio-24khz-96kbitrate-mono-mp3"

    def __init__(self):
        self.key = os.environ.get("AZURE_SPEECH_KEY")
        self.region = os.environ.get("AZURE_SPEECH_REGION")
        if not self.key or not self.region:
            raise SystemExit("the azure backend needs AZURE_SPEECH_KEY and "
                             "AZURE_SPEECH_REGION environment variables")
        self.url = f"https://{self.region}.tts.speech.microsoft.com/cognitiveservices/v1"

    def _ssml(self, text, voice, prosody, style, degree):
        body = escape(text)
        body = body.replace("…", '<break time="350ms"/>').replace("—", '<break time="350ms"/>')
        if prosody:
            attrs = " ".join(f'{k}="{v}"' for k, v in prosody.items())
            body = f"<prosody {attrs}>{body}</prosody>"
        if style:
            deg = f' styledegree="{degree}"' if degree else ""
            body = f'<mstts:express-as style="{escape(str(style))}"{deg}>{body}</mstts:express-as>'
        lang = "-".join(voice.split("-")[:2])
        return (f'<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" '
                f'xmlns:mstts="https://www.w3.org/2001/mstts" xml:lang="{lang}">'
                f'<voice name="{voice}">{body}</voice></speak>')

    def _post(self, ssml):
        req = urllib.request.Request(self.url, data=ssml.encode("utf-8"), headers={
            "Ocp-Apim-Subscription-Key": self.key,
            "Content-Type": "application/ssml+xml",
            "X-Microsoft-OutputFormat": self.FORMAT,
            "User-Agent": "voforge",
        })
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.read()

    async def synth(self, text, voice, prosody, style, degree, out_path):
        data = await asyncio.to_thread(self._post, self._ssml(text, voice, prosody, style, degree))
        out_path.write_bytes(data)


class XttsBackend:
    """Local voice cloning with Coqui XTTS-v2. The 'voice' a speaker carries is
    the path to a reference WAV (see voforge.refs / `voforge --extract-ref`);
    prosody deltas and styles do not apply — the reference performance drives
    the delivery. First run downloads ~1.8GB of model weights."""
    name = "xtts"
    ext = "wav"   # XTTS emits WAV; keep it honest
    styles = False
    clones = True

    def __init__(self, *, device=None):
        try:
            from TTS.api import TTS
        except ImportError:
            raise SystemExit("the xtts backend needs: pip install coqui-tts "
                             "(a torch-compatible Python is required)")
        os.environ.setdefault("COQUI_TOS_AGREED", "1")
        self._tts = TTS("tts_models/multilingual/multi-dataset/xtts_v2")
        self.device = "cpu"
        if device is not None:
            # coqui-tts is unpinned; treat device placement as best-effort
            resolved = resolve_device(device)
            try:
                self._tts.to(resolved)
                self.device = resolved
            except Exception:
                pass

    async def synth(self, text, voice, prosody, style, degree, out_path):
        # `voice` is the reference wav path; language from prosody slot "lang"
        lang = prosody.get("lang", "en") if isinstance(prosody, dict) else "en"

        def infer():
            with _inference_ctx():
                self._tts.tts_to_file(text=text, speaker_wav=str(voice),
                                      language=lang, file_path=str(out_path))

        await asyncio.to_thread(infer)


class F5Backend:
    """Local F5-TTS cloning with fixed seeds and clipping-safe PCM delivery.

    Cast entries provide ``ref`` and the exact ``ref_text`` transcript. Every
    line provides an integer ``seed`` so the render can be reproduced. The F5
    code is MIT; its official pretrained weights are CC-BY-NC.
    """

    name = "f5"
    ext = "wav"
    styles = False
    clones = True
    DEFAULT_INFER = {
        "target_rms": 0.1,
        "cross_fade_duration": 0.15,
        "cfg_strength": 2.0,
        "nfe_step": 32,
        "speed": 1.0,
    }

    def __init__(self, *, model_instance=None, model="F5TTS_v1_Base",
                 ckpt_file=None, device="cpu", infer_settings=None,
                 mastering=None):
        # The default stays "cpu": CUDA kernels are not bit-reproducible, so a
        # silent GPU pick would undermine F5's seeded-evidence story. Opt in
        # with device="auto" (or an explicit "cuda"/"mps") when speed matters
        # more than cross-machine reproducibility.
        self.device = resolve_device(device)
        if model_instance is None:
            try:
                from f5_tts.api import F5TTS
            except ImportError:
                raise SystemExit("the f5 backend needs: pip install 'voforge[f5]' "
                                 "(a torch-compatible Python is required)")
            kwargs = {"model": model, "device": self.device}
            if ckpt_file is not None:
                kwargs["ckpt_file"] = str(ckpt_file)
            model_instance = F5TTS(**kwargs)
        self._model = model_instance
        # Python 3.9 binds Lock construction to a running event loop. Backends
        # are normally constructed by the synchronous CLI, so create it lazily.
        self._lock = None
        self.infer_settings = dict(self.DEFAULT_INFER)
        self.infer_settings.update(infer_settings or {})
        self.mastering = mastering or MasteringSettings()
        self.mastering.validate()
        self.records = {}

    async def synth(self, text, voice, prosody, style, degree, out_path):
        hints = prosody if isinstance(prosody, dict) else {}
        ref_text = hints.get("ref_text")
        seed = hints.get("seed")
        if not isinstance(ref_text, str) or not ref_text.strip():
            raise ValueError("F5 cloning requires the exact cast ref_text transcript")
        if not isinstance(seed, int) or isinstance(seed, bool):
            raise ValueError("F5 cloning requires an integer seed on every line")

        def infer():
            with _inference_ctx():
                return self._model.infer(
                    ref_file=str(voice),
                    ref_text=ref_text,
                    gen_text=text,
                    show_info=lambda _message: None,
                    seed=seed,
                    **self.infer_settings,
                )

        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            waveform, source_rate, _ = await asyncio.to_thread(infer)
        raw = float_samples(waveform)
        delivery, mastering = master_samples(raw, int(source_rate), self.mastering)
        write_pcm16_mono(out_path, delivery, self.mastering.sample_rate)
        self.records[str(out_path)] = {
            "seed": seed,
            "device": self.device,
            "rawFloatPeak": round(peak_magnitude(raw), 9),
            "sourceSampleRate": int(source_rate),
            "mastering": mastering,
            "output": pcm16_metrics(out_path),
            "sha256": sha256_file(out_path),
        }


class KokoroBackend:
    """Local Kokoro stock-voice synthesis with deterministic PCM delivery.

    Kokoro selects one of its packaged voice IDs; it does not clone a reference
    speaker. ``rate`` percentages map to Kokoro's speed control and ``volume``
    percentages become pre-limiter input gain. Kokoro has no pitch control, so
    requested pitch deltas are recorded as ignored rather than silently claimed.
    """

    name = "kokoro"
    ext = "wav"
    styles = False
    clones = False
    source_sample_rate = 24000
    _PERCENT = re.compile(r"^([+-]?\d+(?:\.\d+)?)%$")

    def __init__(self, *, pipeline_instance=None, lang_code="a",
                 repo_id="hexgrad/Kokoro-82M", device="auto", speed=1.0,
                 mastering=None):
        # Kokoro makes no cross-device determinism claim, so it may pick the
        # fastest available device by default.
        device = resolve_device(device)
        if pipeline_instance is None:
            try:
                from kokoro import KPipeline
            except ImportError:
                raise SystemExit(
                    "the kokoro backend needs Python 3.10-3.12 and: "
                    "pip install 'voforge[kokoro]'"
                )
            pipeline_instance = KPipeline(
                lang_code=lang_code, repo_id=repo_id, device=device
            )
        if not math.isfinite(float(speed)) or float(speed) <= 0:
            raise ValueError("Kokoro base speed must be finite and positive")
        self._pipeline = pipeline_instance
        # Keep construction safe before asyncio.run() on supported Python 3.9.
        self._lock = None
        self.speed = float(speed)
        self.lang_code = str(lang_code)
        self.repo_id = str(repo_id)
        self.device = str(device)
        self.mastering = mastering or MasteringSettings(sample_rate=24000)
        self.mastering.validate()
        self.records = {}

    @classmethod
    def _percent(cls, value, field):
        match = cls._PERCENT.fullmatch(str(value).strip())
        if not match:
            raise ValueError(f"Kokoro {field} must be a percentage such as '+10%'")
        return float(match.group(1))

    def _speed(self, prosody):
        speed = self.speed
        if prosody.get("rate") is not None:
            speed *= 1 + self._percent(prosody["rate"], "rate") / 100
        if not 0.5 <= speed <= 2.0:
            raise ValueError("Kokoro resolved speed must be between 0.5 and 2.0")
        return speed

    @staticmethod
    def _samples(audio):
        value = audio
        for method in ("detach", "cpu"):
            function = getattr(value, method, None)
            if callable(function):
                value = function()
        reshape = getattr(value, "reshape", None)
        if callable(reshape):
            value = reshape(-1)
        tolist = getattr(value, "tolist", None)
        if callable(tolist):
            value = tolist()
        return [float(sample) for sample in value]

    async def synth(self, text, voice, prosody, style, degree, out_path):
        hints = prosody if isinstance(prosody, dict) else {}
        speed = self._speed(hints)
        gain_db = 0.0
        if hints.get("volume") is not None:
            multiplier = 1 + self._percent(hints["volume"], "volume") / 100
            if multiplier <= 0:
                raise ValueError("Kokoro volume must resolve above -100%")
            gain_db = 20 * math.log10(multiplier)
        settings = replace(
            self.mastering,
            input_gain_db=self.mastering.input_gain_db + gain_db,
        )

        def infer():
            chunks = []
            with _inference_ctx():
                for result in self._pipeline(text, voice=voice, speed=speed):
                    audio = getattr(result, "audio", None)
                    if audio is None:
                        raise ValueError("Kokoro returned a result without audio")
                    chunks.extend(self._samples(audio))
            return chunks

        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            raw = await asyncio.to_thread(infer)
        if not raw:
            raise ValueError("Kokoro returned no audio")
        delivery, mastering = master_samples(raw, self.source_sample_rate, settings)
        write_pcm16_mono(out_path, delivery, settings.sample_rate)
        ignored = [name for name in ("pitch",) if hints.get(name) is not None]
        self.records[str(out_path)] = {
            "voice": str(voice),
            "speed": round(speed, 6),
            "device": self.device,
            "rawFloatPeak": round(peak_magnitude(raw), 9),
            "sourceSampleRate": self.source_sample_rate,
            "ignoredProsody": ignored,
            "mastering": mastering,
            "output": pcm16_metrics(out_path),
            "sha256": sha256_file(out_path),
        }


class ElevenLabsBackend:
    """ElevenLabs TTS/cloning REST API (ELEVENLABS_API_KEY env var). The
    'voice' a speaker carries is an ElevenLabs voice_id — stock or a voice
    you cloned in your account. Untested without a subscription; implemented
    to the documented v1 contract."""
    name = "elevenlabs"
    ext = "mp3"
    styles = False
    clones = True
    MODEL = "eleven_multilingual_v2"

    def __init__(self):
        self.key = os.environ.get("ELEVENLABS_API_KEY")
        if not self.key:
            raise SystemExit("the elevenlabs backend needs the "
                             "ELEVENLABS_API_KEY environment variable")

    def _post(self, voice_id, payload):
        req = urllib.request.Request(
            f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}",
            data=json.dumps(payload).encode("utf-8"),
            headers={"xi-api-key": self.key, "Content-Type": "application/json",
                     "Accept": "audio/mpeg"})
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.read()

    async def synth(self, text, voice, prosody, style, degree, out_path):
        payload = {"text": text, "model_id": self.MODEL}
        data = await asyncio.to_thread(self._post, voice, payload)
        out_path.write_bytes(data)


class FakeBackend:
    name = "fake"
    ext = "mp3"
    styles = True
    clones = False   # tests that exercise the cloning path set this True

    def __init__(self):
        self.calls = []

    async def synth(self, text, voice, prosody, style, degree, out_path):
        self.calls.append({"text": text, "voice": voice, "prosody": dict(prosody),
                           "style": style, "degree": degree, "path": str(out_path)})
        out_path.write_bytes(b"FAKE")


BACKENDS = {"edge": EdgeBackend, "azure": AzureBackend, "xtts": XttsBackend,
            "f5": F5Backend, "kokoro": KokoroBackend, "elevenlabs": ElevenLabsBackend,
            "fake": FakeBackend}


def make_backend(name, **options):
    if name not in BACKENDS:
        raise SystemExit(f"unknown backend {name!r} (have: {', '.join(BACKENDS)})")
    try:
        return BACKENDS[name](**options)
    except TypeError as exc:
        raise SystemExit(f"invalid options for backend {name!r}: {exc}")
