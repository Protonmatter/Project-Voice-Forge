# Cybernetic Commander voice profile

This is a separately licensed, reference-conditioned F5 profile built from four
user-supplied recordings. It is intentionally isolated from VOForge's anonymous
audio examples and is not covered by the repository's MIT source-code license.

The profile is called Cybernetic Commander. Do not represent it as the voice of,
or an endorsement by, a natural person. The recorded authorization boundary is
in docs/consents/cybernetic-commander.md. Commercial use requires a separate
rights review.

## Rebuild

Use the existing pinned F5 environment from the repository root:

    ..\f5tts-venv\Scripts\python.exe examples\voice-profiles\cybernetic-commander\build_reference.py

The build fails on decoder-version drift. It preserves and analyzes all four
source MP3s, selects the user-preferred v2 generated performance for F5
conditioning, and retains the other clips as hash-bound comparison evidence.
It writes a normalized 24 kHz mono PCM16 reference and reference-manifest.json.
Accent-specific rhotic syllables are supplied through per-line spokenText while
the normal text remains available for subtitles and dialogue records.

profile-spec.json records the acoustic, pacing, pause, and pronunciation
contract. calibration-lines.json provides consonant, vowel, number, and tactical
coverage without making those long calibration passages part of the default
render. timed-dialogue.json preserves complete-sentence reference passages,
proper-noun QA terms, and source-scene provenance using VOForge's strict, local
timed-text parser. Each video reference has a bounded QA purpose; metadata is
recorded without downloading or redistributing source audio. The active
artifact is the exact user-preferred v2 systems-ready take,
hash-pinned in profile-spec.json. Its original inference speed was not preserved,
so forced rerendering is not reproducible and must not be treated as equivalent.
The numeric F0, formant, perturbation, VOT, PVI, syllable, and pause values in
profile-spec.json are evaluation targets, not post-render DSP instructions.

## Validate and plan

    project-her validate --config examples\voice-profiles\cybernetic-commander\project-her.json
    project-her plan --config examples\voice-profiles\cybernetic-commander\project-her.json

Rendering remains disabled through MCP by default. The reference transcript was
ASR-assisted and manually normalized; a human listening review is still required
before promoting generated dialogue.

Render one isolated timed-dialogue candidate with the shipped, hash-pinned
composite reference:

    python render_timed_dialogue.py dyson-responsibility

Phrase parts are resumable. The renderer preserves 80 ms of quiet boundary
padding, applies a 20 ms terminal release when a model part ends active, and
accounts for retained quiet samples when inserting each declared break. It does
not resample or pitch-shift voiced audio. Timed candidates remain under ignored
out/ until manually approved.

## Experimental mastering A/B

`master_voice.py` applies the profile's measured post-processing preset to an
existing dry WAV without replacing that source. It requires an FFmpeg build
with the Rubber Band, equalizer, compressor, soft-clip, resampler, and EBU R128
`loudnorm` filters. Pass an executable explicitly when FFmpeg is not on `PATH`:

    python examples\voice-profiles\cybernetic-commander\master_voice.py ^
      examples\voice-profiles\cybernetic-commander\out\dry.wav ^
      examples\voice-profiles\cybernetic-commander\out\dry-mastered.wav ^
      --ffmpeg C:\path\to\ffmpeg.exe

The default preset slows cadence by 7%, lowers pitch by 0.75 semitone with
Rubber Band formant preservation, applies documented 115 Hz/310 Hz/presence EQ,
3:1 RMS compression, and oversampled tanh saturation, then iteratively
calibrates a 24 kHz mono PCM24 result to -16.5 LUFS with a -1.0 dBTP ceiling.
The normalizer reserves 0.1 dB of true-peak margin. The script refuses to
replace an existing WAV or manifest unless `--force` is supplied and records
input/output hashes, exact filters, calibration attempts, format, and measured
loudness in the adjacent JSON manifest.

Passing mastering metrics is not a promotion gate. In the local acceptance
trial, formant-preserving pitch/time processing substantially reduced the
cached Whisper tiny.en transcription accuracy even though format, loudness,
true peak, and clipping checks passed. Every candidate therefore requires a
dry/mastered A/B, an intelligibility comparison, and human listening review.
Generated masters and manifests remain ignored under `out/`.

## Checked-in name-free samples

The separately licensed [`samples/`](samples/) directory contains seven WAV
examples whose intended scripts and cached offline transcriptions contain no
personal, speaker, or character names. The directory includes exact/partial ASR
examples and the rejected mastering A/B so limitations are visible rather than
silently discarded. Each file is hash-bound in `samples/manifest.json`; human
listening and the profile's non-commercial rights boundary still apply.

## Named dialogue evaluations

[`dialogue/`](dialogue/) is deliberately separate from the name-free sample
set. It contains long-form, named evaluation dialogue with dry/processed A/B
evidence, explicit text provenance, model and reference hashes, measurements,
and conservative QA dispositions. These files are not promotion-approved and
require human listening and rights review before use beyond repository-local,
non-commercial evaluation.
