# Model evaluation: current backends and upgrade candidates

An honest assessment of the synthesis models voforge ships against, and of
the open models worth evaluating next. Licensing statements below were last
reviewed against upstream sources in **January 2026** — licenses and weight
terms change between releases, so re-verify at the source **on the day you
adopt anything**, and record the verification in the project's license
declarations as Project-Her already requires.

## Current lineup

| Backend | Model | Code license | Weight terms | Cloning | CPU story |
|---|---|---|---|---|---|
| `xtts` | Coqui XTTS-v2 (2023) | MPL-2.0 (coqui-tts fork) | **Coqui CPML — non-commercial** | zero-shot ref WAV | slow but workable |
| `f5` | F5-TTS `F5TTS_v1_Base` | MIT | **CC-BY-NC-4.0** | reference + exact transcript, seeded | slow (32 NFE steps) |
| `kokoro` | Kokoro-82M | Apache-2.0 | Apache-2.0 | none (stock voices) | excellent (82M params) |
| `edge` / `azure` / `elevenlabs` | hosted services | n/a | service terms | elevenlabs only | n/a (network) |

Honest read:

- **XTTS-v2 is the weakest link.** The original Coqui company shut down; the
  model is maintained by a community fork, the weights are CPML
  (non-commercial), and cloning quality has been visibly surpassed by
  2024–2025 open releases. It still works, but new investment (fine-tuning,
  tuning effort, docs) is better spent elsewhere. Recommendation: keep the
  backend for existing projects, steer new cloning projects to `f5` today and
  evaluate the candidates below.
- **F5-TTS remains the repo's best cloning story** — deterministic seeds,
  exact reference transcripts, and checkpoint pinning fit the evidence
  harness exactly. Its constraint is the CC-BY-NC official checkpoint:
  fine for `evaluation`/`non-commercial` intended uses, a blocker for
  `commercial`. The `nfe_step` inference knob (default 32) is the dominant
  speed lever — 16 steps is roughly 2x faster with modest quality loss, now
  reachable via `model.options.infer_settings` or `--backend-options`.
- **Kokoro-82M is the best CPU citizen in the lineup** and fully
  permissively licensed, but it does not clone; it complements rather than
  replaces a cloning backend.

## Upgrade candidates

Ordered by fit with this repo's constraints: permissive *weights* (not just
code), local/offline operation, a cloning interface that maps onto the
existing backend protocol (`synth(text, voice, prosody, style, degree,
out_path)` with `clones = True` meaning "voice is a reference WAV path"), and
compatibility with the consent + checkpoint-pinning + mastering pipeline.

| Candidate | License (code / weights) | Cloning | CPU viability | Fit notes |
|---|---|---|---|---|
| **Chatterbox** (Resemble AI) | MIT / MIT | zero-shot from ref WAV, emotion exaggeration control | marginal — GPU preferred | **Strongest candidate.** Permissive weights + competitive cloning quality; ref-WAV interface slots directly into the protocol; its emotion control could back the tone system for cloned voices, which no current cloning backend does. |
| **CosyVoice 2/3** (Alibaba) | Apache-2.0 / check per release | zero-shot + instruct | streaming-oriented, GPU preferred | Strong quality and multilingual coverage; verify the weight terms for the specific release before declaring a license record. |
| **OpenAudio / Fish-Speech** | Apache-2.0 / **CC-BY-NC-SA** | good zero-shot | GPU | Same commercial limitation as F5's checkpoint — no license progress over the status quo. |
| **Dia** (Nari Labs) | Apache-2.0 / Apache-2.0 | voice conditioning, dialogue-focused | poor (1.6B, GPU) | Interesting for multi-speaker dialogue packs; heavy for this repo's CPU-first posture. |
| **Orpheus** | Apache-2.0 / Apache-2.0 | zero-shot + emotive tags | poor (3B Llama-based) | Expressive tags are attractive, but size fights the offline/CPU ethos. |
| **Piper** | MIT / model-dependent | none (stock) | best-in-class CPU | Not a cloning play; a `piper` backend would be a faster-than-Kokoro stock option for low-end targets if ONNX runtime dependency is acceptable. |
| **IndexTTS / Spark-TTS** | Apache-2.0 code / weight terms vary | zero-shot | GPU preferred | Quality is competitive; both need per-release weight-term verification before any license record can honestly be written. |

**Recommendation:** prototype a `chatterbox` backend as the successor to
`xtts` for permissively licensed cloning. It follows the exact shape of
`F5Backend` (construct once, per-instance lock, `float_samples` →
`master_samples` → `write_pcm16_mono` → `records`), and the consent gate and
`sourceSha256` pinning apply unchanged because the reference is still a local
WAV. Keep `f5` as the deterministic-evidence backend for non-commercial
work. That change is deliberately **not** bundled into this repo's
optimization pass — a new backend deserves its own evaluation renders and a
license record written from primary sources.

## Fine-tuning path (none shipped, by design)

voforge is an inference orchestrator; it deliberately contains no training
loop. When a project needs a voice that zero-shot cloning cannot reach:

- **F5-TTS** has an official fine-tuning workflow (dataset preparation with
  exact transcripts plus a Gradio fine-tune app in the upstream repo). The
  crucial part: `F5Backend` already accepts `ckpt_file`, so a fine-tuned
  checkpoint drops in **today** via `model.options.ckpt_file`, pinned with
  `model.sha256`, with its provenance and license declared in the Project-Her
  config like any other checkpoint. Fine-tunes derived from the official
  CC-BY-NC weights inherit the non-commercial restriction — declare it.
- **XTTS-v2** fine-tuning recipes exist but sit on an unmaintained ecosystem
  with non-commercial weights; investing there is not recommended.
- Dataset expectations for a serviceable speaker fine-tune are broadly:
  clean single-speaker audio, accurate transcripts, and consent documented
  the same way `docs/consents/` does for references — a fine-tuned voice is
  still a cloned voice for consent purposes.

## Performance levers already in this repo

Cheapest first — these were implemented in the optimization pass that added
this document:

1. Vectorized mastering/metrics (numpy, bit-exact; ~4x on that path).
2. In-process reuse of backend synthesis records in Project-Her manifests
   (skips a second full decode + SHA-256 per artifact).
3. MCP server harness/backend caching — model weights load once per server
   lifetime instead of once per render call.
4. Render fingerprints — prosody/seed edits no longer silently serve stale
   audio, and unchanged lines still skip synthesis entirely.
5. `device` option with `resolve_device("auto")` (cuda → mps → cpu) for
   Kokoro/XTTS, opt-in for F5 (CPU default preserved for seed
   reproducibility); inference wrapped in `torch.inference_mode()`.
6. `nfe_step` / `cfg_strength` / `speed` reachable from the CLI via
   `--backend-options` and from Project-Her via `model.options`.

Still on the table, deliberately deferred: HTTP connection reuse for the
hosted backends, streaming synthesis, fp16/`torch.compile`, batched
inference, and any new backend.
