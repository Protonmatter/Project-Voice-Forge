"""voforge — batch neural voice-over generator with tones, emotional styles,
and voice cloning from microphone/media references.

Public API:
    render(lines, cast, out_dir, ...)   async render pipeline
    plan(lines, cast, out_dir, ...)     dry-run resolution
    djb2(s), clean(text, subs)          hashing / text cleanup
    TONES, STYLE_FALLBACK, layer        tone system
    extract_ref(...), record_ref(...)   build cloning references
    make_backend(name)                  edge | azure | xtts | f5 | kokoro | elevenlabs | fake

See README.md for the cast-sheet and lines-file formats, and runtime/ for
drop-in pack consumers (JS, Unity, Godot).
"""
__version__ = "0.7.0"

from .core import (ConsentError, RenderCache, check_consent, clean, djb2,
                   load_lines, out_name, plan, render, render_fingerprint,
                   validate)
from .backends import (BACKENDS, F5Backend, KokoroBackend, make_backend,
                       resolve_device)
from .audio import (MasteringSettings, artifact_record, lookahead_limit,
                    master_samples, pcm16_metrics, read_pcm16_mono,
                    resample_linear, sha256_file, write_pcm16_mono)
from .refs import extract_ref, record_ref
from .evidence import (PcmGate, candidate_record, canonical_source_sha256,
                       promote_artifact, validate_pcm_artifact)
from .tones import STYLE_FALLBACK, TONES, layer, resolve, voice_of
from .project_her import (PROJECT_HER_SCHEMA_VERSION, PROJECT_HER_VERSION,
                          ProjectHerError, ProjectHerHarness,
                          project_her_capabilities, scaffold_project)
from .timed_text import TimedPhrase, parse_timed_speak

__all__ = ["render", "plan", "validate", "load_lines", "out_name", "djb2", "clean",
           "RenderCache", "render_fingerprint",
           "TONES", "STYLE_FALLBACK", "layer", "resolve", "voice_of",
           "make_backend", "BACKENDS", "F5Backend", "KokoroBackend", "resolve_device",
           "extract_ref", "record_ref",
           "MasteringSettings", "artifact_record", "lookahead_limit",
           "master_samples", "pcm16_metrics", "read_pcm16_mono",
           "resample_linear", "sha256_file", "write_pcm16_mono",
           "PcmGate", "candidate_record", "canonical_source_sha256",
           "promote_artifact", "validate_pcm_artifact",
           "PROJECT_HER_SCHEMA_VERSION", "PROJECT_HER_VERSION",
           "ProjectHerError", "ProjectHerHarness", "project_her_capabilities",
           "scaffold_project",
           "check_consent", "ConsentError", "TimedPhrase", "parse_timed_speak",
           "__version__"]
