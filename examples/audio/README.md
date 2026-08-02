# Cloned WAV examples

These files demonstrate VOForge reference-conditioned synthesis without using
a natural person's voice or a game character. The reference was generated with
the Apache-2.0 Kokoro model and the two new lines were cloned from that synthetic
reference with the official F5-TTS checkpoint.

- [Synthetic Kokoro reference](reference-kokoro-af-heart.wav) — the source
  performance and exact transcript used by F5.
- [F5 clone: systems online](clone-f5-systems-online.wav) — seed 1792, default
  32 inference steps.
- [F5 clone: synthetic disclosure](clone-f5-synthetic-disclosure.wav) — seed
  4701, default 32 inference steps.

[`manifest.json`](manifest.json) records the exact text, seeds, model revisions,
checkpoint hashes, inference settings, output hashes, and PCM measurements.

These audio assets are excluded from VOForge's MIT code license. Read
[`NOTICE.md`](NOTICE.md) before reuse.
