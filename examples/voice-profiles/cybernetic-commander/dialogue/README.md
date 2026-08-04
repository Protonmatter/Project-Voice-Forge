# Named Cybernetic Commander dialogue evaluations

This directory contains generated, non-commercial evaluation dialogue from the
separately licensed Cybernetic Commander profile. Unlike `../samples/`, these
files intentionally contain fictional character names and are not name-free
demonstration assets.

## Judgment Day narration

- `skynet-judgment-day-dry.wav` is the dry, three-chunk F5-TTS assembly.
- `skynet-judgment-day-husky-eq.wav` is the reversible tonal A/B. It adds chest
  and consonant EQ plus static peak normalization, without pitch shifting, time
  stretching, compression, saturation, denoising, reverb, or background audio.

The dry and processed files remain evaluation candidates. Cached Whisper
tiny.en transcription preserved most of the passage but confused the accented
word "Skynet" and produced additional long-form errors. Human listening review
is required before promotion.

[`manifest.json`](manifest.json) records the user-supplied script, hidden spoken
expansions, model and reference hashes, processing, measurements, and QA status.
Read [`NOTICE.md`](NOTICE.md) before reuse.
