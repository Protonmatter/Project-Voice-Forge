# Project-Her

Project-Her is VOForge's end-to-end orchestration harness for selecting,
upgrading, validating, and exposing voice-generation technology. It is not a
new foundation model and it does not relicense third-party weights. The harness
is MIT-licensed; every model, service, voice, reference, and generated asset
keeps its own explicit license and provenance record.

## Architecture

```mermaid
flowchart LR
    A["Project JSON\nlicense and revision pins"] --> B["ProjectHerHarness\nvalidate and plan"]
    B --> C["VOForge backend\nEdge, Azure, XTTS, F5, Kokoro, ElevenLabs"]
    C --> D["Candidate audio"]
    D --> E["Evidence manifest\nhashes, PCM metrics, sources"]
    E --> F["Human listening review"]
    F --> G["Versioned promotion\nwith rollback artifact"]
    H["Any MCP-capable AI"] --> I["Local stdio MCP\nread-only by default"]
    I --> B
```

The old `voforge` CLI and Python API remain available. Project-Her is an
additive policy layer that supplies the project registry, license checks,
root-confined paths, run evidence, and MCP controls.

## Quick start

```powershell
python -m pip install -e .
project-her init .\my-voice-project
project-her validate --config .\my-voice-project\project-her.json
project-her plan --config .\my-voice-project\project-her.json
project-her render --config .\my-voice-project\project-her.json --confirm
```

The starter selects an Edge stock voice and declares evaluation-only use until
the operator reviews the governing Microsoft service terms. Change the model,
voice, and license records before using it for a different purpose.

`render` writes audio and `out/project-her-run.json`. The run record contains:

- exact Project-Her and VOForge versions;
- project, model, and voice revision/license records;
- canonical hashes of the config and dialogue source;
- a voice-registry hash;
- output hashes and PCM measurements for WAV files;
- result counts and bounded render logs.

## Project contract

Each `project-her.json` chooses one backend/model revision and maps dialogue
speakers to versioned voice profiles. See
[`voforge/schemas/project-her.schema.json`](../voforge/schemas/project-her.schema.json) and the
complete [`examples/project-her`](../examples/project-her) starter.

The examples root also includes `f5-project-her.json`, a non-commercial,
hash-pinned reproduction profile for the anonymous seed-1792 systems-online take.
It reuses the synthetic Kokoro reference and records the official F5 checkpoint
revision, checkpoint hash, exact reference transcript, inference speed, seed,
asset notice, and consent boundary.

The Cybernetic Commander example under examples/voice-profiles is a separately
licensed multi-clip reference pack. It records the source hashes, deterministic
reference build, exact composite transcript, user authorization assertion, and
mandatory release review without changing the anonymous F5 example.

Lines may provide `spokenText` for pronunciation-only spellings while retaining
the normal `text` for subtitles and dialogue records. Project-Her includes the
line source hash in each run, and VOForge content-addressed naming uses the
spoken form so a pronunciation change cannot reuse an older artifact.

The important fields are:

- `intendedUse`: `evaluation`, `non-commercial`, or `commercial`;
- `model.revision`: a model release, service-managed revision, or checkpoint;
- `model.license.allowedUses`: uses permitted by the reviewed model terms;
- `voices.<id>.revision`: the selected voice/profile revision;
- `voices.<id>.sourceSha256`: mandatory exact reference hash for a clone;
- `voices.<id>.license`: terms for the stock voice or authorized reference;
- `voices.<id>.consent`: required for cloned voices, with a durable evidence
  locator rather than a secret or raw credential;
- `output.force`: disabled by default;
- `mcp.allowRender`: disabled by default.

Project-Her rejects embedded API keys, tokens, passwords, and secrets. Hosted
backends continue to read credentials from their documented environment
variables.

## Choosing and upgrading voices

1. Add a new voice profile or update `revision`; do not erase the previous
   approved config/run manifest.
2. Set `source`, `license.id`, `license.source`, and `allowedUses` from the
   actual release or service terms.
3. For a clone, set `kind: "clone"`, provide an authorized reference and exact
   transcript when required, then set `consent.granted: true` with a durable
   consent evidence locator.
4. Use a new output directory or stable versioned line IDs for the candidate.
5. Run `validate`, then `plan`, then `render --confirm`.
6. Apply objective PCM/hash gates and a human listening test. Similarity,
   warmth, accent, and emotion are human-review claims unless separately
   calibrated.
7. Promote only the approved hash with `voforge.promote_artifact`, retaining a
   known rollback artifact.

For F5, pin the checkpoint/revision and keep a fixed seed on every line. The
official F5 checkpoint currently used by the examples is CC-BY-NC-4.0, so it
cannot satisfy a Project-Her project declaring `intendedUse: "commercial"`.

`model.options` passes constructor options straight to the backend, and is
where the performance knobs live: `{"device": "auto"}` lets Kokoro/XTTS (and,
opt-in, F5) pick cuda/mps when available — F5 defaults to cpu because CUDA
kernels are not bit-reproducible and would weaken its seeded-evidence claim —
and `{"infer_settings": {"nfe_step": 16}}` halves F5's diffusion steps for
roughly 2x faster synthesis at some quality cost. A fine-tuned F5 checkpoint
slots in via `{"ckpt_file": "..."}` pinned with `model.sha256`. See
[MODEL_EVALUATION.md](MODEL_EVALUATION.md) for the model landscape and
upgrade recommendations.

## Local MCP server

Project-Her implements the MCP `2025-06-18` lifecycle and newline-delimited
stdio transport without an additional Python dependency. Start it with:

```powershell
project-her-mcp --config C:\absolute\path\project-her.json
```

Generic client configuration:

```json
{
  "mcpServers": {
    "project-her": {
      "command": "project-her-mcp",
      "args": ["--config", "C:\\absolute\\path\\project-her.json"]
    }
  }
}
```

Any MCP-capable AI can then discover these read-only tools:

- `project_her_capabilities`
- `project_her_validate`
- `project_her_plan`
- `project_her_voice_registry`

Rendering is intentionally absent by default. To expose it, both conditions
must be true:

1. set `mcp.allowRender` to `true` in the fixed project config;
2. start the server with `--allow-render`.

Every render call must additionally contain exactly `{"confirm": true}`. MCP
never force-overwrites an output, accepts no client-supplied config path, runs
sequentially over local stdio, and rate-limits tool calls. These controls follow
the official MCP guidance that tool inputs be validated and sensitive actions
remain visible to a human:

- <https://modelcontextprotocol.io/specification/2025-06-18/basic/lifecycle>
- <https://modelcontextprotocol.io/specification/2025-06-18/basic/transports>
- <https://modelcontextprotocol.io/specification/2025-06-18/server/tools>

## License matrix

| Component | Governing boundary |
|---|---|
| Project-Her and VOForge source | Repository [`LICENSE`](../LICENSE), MIT |
| F5-TTS source | Upstream F5-TTS source license |
| Official F5 pretrained checkpoint | Upstream checkpoint terms; current examples record CC-BY-NC-4.0 |
| Kokoro package | Upstream package license; the selected model/voice release must also be recorded |
| Edge, Azure, ElevenLabs | Applicable service and voice terms, recorded per project |
| XTTS | Upstream code/model terms plus the reference speaker's authorization |
| Voice references and generated audio | Their own provenance, consent, model, and project-use terms; not automatically MIT |

This is an engineering license boundary, not legal advice. A license identifier
in a config records an operator's review; it does not create rights that the
upstream terms do not grant.

## CI and release workflow

`.github/workflows/project-her.yml` performs offline syntax/tests, scaffolds and
validates a starter project, exercises a dry plan and MCP lifecycle, builds the
wheel/source distribution, and checks packaged files. It deliberately does not
download heavyweight checkpoints, invoke paid APIs, or render a live service
voice. Those belong in an explicitly authorized model-specific validation job.

Release gate:

1. offline unit and protocol tests pass;
2. schema/config and license-use validation pass;
3. source and wheel builds succeed;
4. a model-specific candidate render completes in its pinned environment;
5. artifact hashes and PCM gates pass;
6. a named human reviewer approves the exact candidate hash;
7. promotion is additive and retains a rollback hash.
