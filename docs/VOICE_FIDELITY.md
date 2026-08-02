# Voice fidelity, mastering, and promotion

This document records reusable engineering findings for reference-conditioned
voice generation. It is a release discipline, not a claim that any model or
score proves speaker identity.

## Deterministic production contract

Each reference-conditioned render should record:

- reference path, exact transcript, authorization status, and SHA-256;
- backend, package version, model/checkpoint identifier, checkpoint hash, and
  applicable code and weight licenses;
- exact generated text, stable line ID, fixed seed, and inference settings;
- pre-quantization mastering settings and delivery sample rate;
- output path, byte length, SHA-256, PCM format, peak, RMS, duration, and clipped
  and near-clipped sample counts; and
- owner review state, release eligibility, runtime promotion, and rollback hash.

Missing evidence fails closed. A candidate is not promoted merely because it was
generated successfully.

## Master before quantization

Clipping in an already-written PCM file cannot be repaired reliably: the original
waveform above full scale has been discarded. Keep the synthesized waveform in
floating point, apply gain and limiting there, resample, then quantize once.

VOForge exposes `MasteringSettings`, `lookahead_limit`, `master_samples`,
`write_pcm16_mono`, `pcm16_metrics`, and `artifact_record`. The default F5 path
uses a -1 dBFS ceiling, 5 ms look-ahead, 80 ms release, and mono 22.05 kHz PCM16.
Projects may choose different delivery settings, but should pin and test them.

Hard PCM gates should include:

- the intended channel count, bit depth, and sample rate;
- a declared peak ceiling;
- zero full-scale clipped samples;
- zero near-full-scale samples under the project's declared threshold; and
- a hash match between evaluation and promoted artifacts.

## Identity evidence

Pronunciation, locale, acoustic matching, and speaker identity are different
properties. A raw cosine score from a speaker encoder is useful for candidate
ranking and drift detection, but it is not automatically a calibrated 0-1
identity score. A model that participated in generation or tone-color conversion
is not an independent evaluator of its own output.

If a project declares an identity threshold such as 0.95, it must define the
calibration population, preprocessing, held-out same-speaker references, impostor
set, score transformation, threshold, and worst-line aggregation before scoring
release candidates. Means and medians must not hide a weak required line.

Human review remains a separate gate. Record approval against exact output hashes;
"closest" or "improved" does not imply identity acceptance unless the owner says
so explicitly.

## Promotion and rollback

Promotion should be a deterministic copy from an immutable, reviewed candidate to
the runtime path. Before replacement:

1. verify the candidate and evaluation hashes;
2. preserve the current runtime file under a versioned rollback path;
3. copy and re-hash the promoted output;
4. regenerate the consuming manifest with truthful backend and reference data;
5. test runtime lookup, playback, and failure fallback; and
6. retain the prior artifact until the new pack has passed in-context review.

Do not overwrite provenance by labeling F5 output as XTTS, synthetic stock speech,
or original source audio.

## Licensing boundary

VOForge is MIT licensed. Backend code, model definitions, pretrained weights,
reference audio, and generated outputs may have different terms. F5-TTS code is
MIT, while its official pretrained weights are CC-BY-NC. Record and evaluate that
boundary before commercial distribution.
