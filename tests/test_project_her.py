import json
import pathlib
import runpy
import tempfile
import unittest
from unittest import mock

from voforge.audio import sha256_file, write_pcm16_mono
from voforge.backends import FakeBackend
from voforge.project_her import ProjectHerError, ProjectHerHarness, scaffold_project
from voforge.project_her_mcp import ProjectHerMcpServer


def project_config(*, allow_render=False):
    license_record = {
        "id": "MIT",
        "source": "https://opensource.org/license/mit",
        "allowedUses": ["evaluation", "non-commercial", "commercial"],
    }
    return {
        "schemaVersion": 1,
        "project": {
            "id": "test-project",
            "name": "Test Project",
            "license": {"id": "MIT", "source": "LICENSE"},
        },
        "intendedUse": "evaluation",
        "model": {
            "id": "fake-model",
            "backend": "fake",
            "revision": "1",
            "source": "builtin:test-double",
            "license": license_record,
            "options": {},
        },
        "voices": {
            "narrator": {
                "backend": "fake",
                "kind": "stock",
                "revision": "1",
                "source": "builtin:test-voice",
                "license": license_record,
                "selector": {"voice": "test-voice"},
            }
        },
        "lines": "lines.json",
        "output": {
            "directory": "out",
            "name": "id",
            "jobs": 1,
            "force": False,
            "manifest": "project-her-run.json",
        },
        "mcp": {"allowRender": allow_render},
    }


def write_project(root, config=None):
    root = pathlib.Path(root)
    config = config or project_config()
    config_path = root / "project-her.json"
    config_path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    (root / "lines.json").write_text(
        json.dumps([{"id": "welcome", "who": "narrator", "text": "Hello."}]) + "\n",
        encoding="utf-8",
    )
    return config_path


class TestProjectHerValidation(unittest.TestCase):
    def test_valid_project_plans_without_loading_backend(self):
        with tempfile.TemporaryDirectory() as td:
            harness = ProjectHerHarness.load(write_project(td))
            self.assertEqual(harness.validate(), [])
            result = harness.plan()
            self.assertEqual(result["rows"][0]["name"], "welcome")
            self.assertEqual(result["summary"]["model"]["revision"], "1")

    def test_license_use_secret_and_output_escape_fail_closed(self):
        with tempfile.TemporaryDirectory() as td:
            config = project_config()
            config["intendedUse"] = "commercial"
            config["model"]["license"]["allowedUses"] = ["evaluation"]
            config["model"]["options"] = {"api_key": "must-not-be-here"}
            config["output"]["directory"] = "../escape"
            harness = ProjectHerHarness.load(write_project(td, config))
            problems = "\n".join(harness.validate())
            self.assertIn("does not allow intended use 'commercial'", problems)
            self.assertIn("must not contain secrets", problems)
            self.assertIn("relative to the project directory", problems)

    def test_clone_requires_consent_evidence_transcript_and_seed(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            (root / "reference.wav").write_bytes(b"placeholder")
            config = project_config()
            config["model"]["backend"] = "f5"
            config["voices"]["narrator"].update({
                "backend": "f5",
                "kind": "clone",
                "sourceSha256": "0" * 64,
                "selector": {"ref": "reference.wav"},
                "consent": {"granted": False, "evidence": ""},
            })
            harness = ProjectHerHarness.load(write_project(root, config))
            problems = "\n".join(harness.validate())
            self.assertIn("consent.granted must be true", problems)
            self.assertIn("sourceSha256 does not match the reference", problems)
            self.assertIn("exact refText transcript", problems)
            self.assertIn("F5 requires an integer seed", problems)

    def test_scaffold_is_valid_and_never_overwrites(self):
        with tempfile.TemporaryDirectory() as td:
            created = scaffold_project(td)
            self.assertEqual(len(created), 2)
            self.assertEqual(ProjectHerHarness.load(created[0]).validate(), [])
            with self.assertRaisesRegex(ProjectHerError, "refusing to overwrite"):
                scaffold_project(td)

    def test_checked_in_json_schema_is_valid_json(self):
        schema = pathlib.Path(__file__).parents[1] / "voforge" / "schemas" / "project-her.schema.json"
        data = json.loads(schema.read_text(encoding="utf-8"))
        self.assertEqual(data["properties"]["schemaVersion"]["const"], 1)

    def test_checked_in_f5_profile_pins_reference_and_plans_offline(self):
        root = pathlib.Path(__file__).parents[1]
        harness = ProjectHerHarness.load(root / "examples" / "f5-project-her.json")
        self.assertEqual(harness.validate(), [])
        result = harness.plan()
        self.assertEqual(result["summary"]["intendedUse"], "non-commercial")
        self.assertEqual(result["rows"][0]["prosody"]["seed"], 1792)
        self.assertEqual(
            result["summary"]["voices"][0]["sourceSha256"],
            "da932ec098079291273491a59115c2fc0d2d9f7d76c621e466ca2e9e9c506b2f",
        )

    def test_checked_in_cybernetic_commander_profile_is_hash_bound(self):
        root = pathlib.Path(__file__).parents[1]
        profile_root = root / "examples" / "voice-profiles" / "cybernetic-commander"
        harness = ProjectHerHarness.load(profile_root / "project-her.json")
        self.assertEqual(harness.validate(), [])
        result = harness.plan()
        self.assertEqual(result["summary"]["intendedUse"], "non-commercial")
        self.assertEqual(result["rows"][0]["prosody"]["seed"], 260803)
        self.assertEqual(result["rows"][0]["name"], "commander-systems-ready-v2-260803")
        self.assertNotIn("spokenText", result["rows"][0])
        expected = "1f6e88b2961e1a8ec1221b663d26a1f1c1d88b6d78ee5be215fce48e0a41792e"
        self.assertEqual(result["summary"]["voices"][0]["sourceSha256"], expected)

        manifest = json.loads(
            (profile_root / "reference-manifest.json").read_text(encoding="utf-8")
        )
        self.assertEqual(len(manifest["sources"]), 4)
        for source in manifest["sources"]:
            self.assertEqual(
                sha256_file(profile_root / source["path"]),
                source["sha256"],
            )
        self.assertEqual(manifest["reference"]["sha256"], expected)
        self.assertEqual(
            harness.config["voices"]["cybernetic-commander"]["selector"]["refText"],
            manifest["referenceText"],
        )
        self.assertEqual(manifest["reference"]["sampleRate"], 24000)
        self.assertEqual(manifest["reference"]["channels"], 1)
        self.assertEqual(manifest["reference"]["exactClipSamples"], 0)
        self.assertEqual(manifest["reference"]["nearClipSamples"], 0)
        self.assertTrue(
            (root / "docs" / "consents" / "cybernetic-commander.md").is_file()
        )
        spec = json.loads((profile_root / "profile-spec.json").read_text(encoding="utf-8"))
        self.assertEqual(
            spec["pacing"]["targetWordsPerMinute"],
            {"minimum": 90, "maximum": 100},
        )
        self.assertIsNone(spec["pacing"]["modelSpeed"])
        self.assertEqual(
            spec["baselineMeasurements"]["artifactSha256"],
            "ad7c49e389960ce71c5b951d45bb486e39e29756b9884d62032e3ec3d235ad3a",
        )
        self.assertEqual(spec["acousticTargets"]["fundamentalFrequencyHz"]["mean"], 90)
        self.assertEqual(spec["acousticTargets"]["normalizedPairwiseVariabilityIndexMaximum"], 35)
        calibration = json.loads(
            (profile_root / "calibration-lines.json").read_text(encoding="utf-8")
        )
        self.assertEqual(len(calibration), 4)
        self.assertTrue(all(row.get("spokenText") for row in calibration))

        renderer = runpy.run_path(str(profile_root / "render_timed_dialogue.py"))
        self.assertEqual(
            pathlib.Path(renderer["REFERENCE"]),
            profile_root / "reference-cybernetic-commander.wav",
        )
        self.assertEqual(renderer["REFERENCE_SHA256"], expected)
        self.assertEqual(renderer["REFERENCE_TEXT"], manifest["referenceText"])


class TestProjectHerRender(unittest.TestCase):
    def test_fake_render_writes_hash_bound_manifest_and_is_incremental(self):
        with tempfile.TemporaryDirectory() as td:
            harness = ProjectHerHarness.load(write_project(td))
            first = harness.render()
            self.assertEqual(first["status"], "complete")
            self.assertEqual(first["counts"], {"made": 1, "kept": 0, "failed": 0})
            self.assertEqual(first["artifacts"][0]["sha256"],
                             "a152d9568d84788386ed06560799f7b0f2220051af3399d2aa78862c556eabcb")
            manifest_path = pathlib.Path(td) / first["manifest"]
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(manifest["runId"], first["runId"])
            self.assertEqual(len(manifest["sources"]["configSha256"]), 64)
            second = harness.render()
            self.assertEqual(second["counts"], {"made": 0, "kept": 1, "failed": 0})
            self.assertEqual(second["runId"], first["runId"])


class TestProjectHerMcp(unittest.TestCase):
    def initialize(self, server):
        response = server.handle({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": "test", "version": "1"}},
        })
        self.assertEqual(response["result"]["protocolVersion"], "2025-06-18")
        self.assertIsNone(server.handle({
            "jsonrpc": "2.0", "method": "notifications/initialized"
        }))

    def test_tools_require_initialization_and_render_is_hidden_by_default(self):
        with tempfile.TemporaryDirectory() as td:
            server = ProjectHerMcpServer(write_project(td))
            early = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            self.assertEqual(early["error"]["code"], -32002)
            self.initialize(server)
            response = server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            names = {tool["name"] for tool in response["result"]["tools"]}
            self.assertIn("project_her_validate", names)
            self.assertNotIn("project_her_render", names)

    def test_render_needs_all_three_gates_and_never_force_overwrites(self):
        with tempfile.TemporaryDirectory() as td:
            config_path = write_project(td, project_config(allow_render=True))
            server = ProjectHerMcpServer(config_path, allow_render=True)
            self.initialize(server)
            listed = server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            self.assertIn("project_her_render", {t["name"] for t in listed["result"]["tools"]})
            rejected = server.handle({
                "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                "params": {"name": "project_her_render", "arguments": {"confirm": False}},
            })
            self.assertTrue(rejected["result"]["isError"])
            accepted = server.handle({
                "jsonrpc": "2.0", "id": 4, "method": "tools/call",
                "params": {"name": "project_her_render", "arguments": {"confirm": True}},
            })
            self.assertFalse(accepted["result"]["isError"])
            self.assertEqual(accepted["result"]["structuredContent"]["status"], "complete")

    def test_voice_registry_does_not_expose_selector_or_reference_path(self):
        with tempfile.TemporaryDirectory() as td:
            server = ProjectHerMcpServer(write_project(td))
            self.initialize(server)
            response = server.handle({
                "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                "params": {"name": "project_her_voice_registry", "arguments": {}},
            })
            payload = response["result"]["structuredContent"]
            self.assertNotIn("selector", payload["voices"][0])
            self.assertEqual(payload["voices"][0]["revision"], "1")


class CountingFakeBackend(FakeBackend):
    constructions = 0

    def __init__(self):
        super().__init__()
        type(self).constructions += 1


class WavRecordingFakeBackend(FakeBackend):
    """A fake wav backend that keeps F5/Kokoro-style records with a sentinel
    metric, to prove the manifest reuses in-process records instead of
    re-decoding the file from disk."""

    ext = "wav"

    def __init__(self):
        super().__init__()
        self.records = {}

    async def synth(self, text, voice, prosody, style, degree, out_path):
        write_pcm16_mono(out_path, [0.0, 0.25, -0.25], 22050)
        self.records[str(out_path)] = {
            "output": {"sampleRate": 22050, "rmsDbfs": -999.999},   # sentinel
            "sha256": sha256_file(out_path),
        }


class TestProjectHerCaching(unittest.TestCase):
    def call(self, server, request_id, name):
        return server.handle({
            "jsonrpc": "2.0", "id": request_id, "method": "tools/call",
            "params": {"name": name, "arguments": {}},
        })["result"]["structuredContent"]

    def initialize(self, server):
        server.handle({
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": "test", "version": "1"}},
        })
        server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def test_mcp_harness_cache_sees_config_edits(self):
        with tempfile.TemporaryDirectory() as td:
            config_path = write_project(td)
            server = ProjectHerMcpServer(config_path)
            self.initialize(server)
            self.assertTrue(self.call(server, 2, "project_her_validate")["valid"])
            first = server._harness()
            self.assertIs(first, server._harness())            # unchanged bytes → same harness
            broken = project_config()
            broken["intendedUse"] = "unknown-use"
            config_path.write_text(json.dumps(broken, indent=2) + "\n", encoding="utf-8")
            result = self.call(server, 3, "project_her_validate")
            self.assertFalse(result["valid"])                  # edit invalidates the cache
            self.assertIsNot(first, server._harness())

    def test_mcp_render_constructs_backend_once_across_calls(self):
        with tempfile.TemporaryDirectory() as td:
            config_path = write_project(td, project_config(allow_render=True))
            server = ProjectHerMcpServer(config_path, allow_render=True)
            self.initialize(server)
            CountingFakeBackend.constructions = 0
            with mock.patch.dict("voforge.project_her.BACKENDS",
                                 {"fake": CountingFakeBackend}):
                for request_id in (2, 3):
                    response = server.handle({
                        "jsonrpc": "2.0", "id": request_id, "method": "tools/call",
                        "params": {"name": "project_her_render",
                                   "arguments": {"confirm": True}},
                    })
                    self.assertFalse(response["result"]["isError"])
            self.assertEqual(CountingFakeBackend.constructions, 1)

    def test_validation_result_is_cached_until_inputs_change(self):
        with tempfile.TemporaryDirectory() as td:
            harness = ProjectHerHarness.load(write_project(td))
            self.assertEqual(harness.validate(), [])
            with mock.patch.object(harness, "_validate_uncached",
                                   side_effect=AssertionError("should be cached")):
                self.assertEqual(harness.validate(), [])
            lines_path = pathlib.Path(td) / "lines.json"
            lines_path.write_text(json.dumps([{"who": "ghost", "text": "boo"}]) + "\n",
                                  encoding="utf-8")
            self.assertTrue(harness.validate())                # lines edit re-validates


class TestArtifactRecordReuse(unittest.TestCase):
    def test_manifest_reuses_records_from_this_render_only(self):
        with tempfile.TemporaryDirectory() as td:
            harness = ProjectHerHarness.load(write_project(td))
            backend = WavRecordingFakeBackend()
            first = harness.render(backend=backend)
            self.assertEqual(first["artifacts"][0]["rmsDbfs"], -999.999)
            # Second render with the same (cached-style) backend instance: the
            # file is kept, its record predates this render, so honest metrics
            # come from a fresh disk read instead of the stale record.
            second = harness.render(backend=backend)
            self.assertEqual(second["counts"]["kept"], 1)
            self.assertNotEqual(second["artifacts"][0]["rmsDbfs"], -999.999)
            self.assertEqual(second["artifacts"][0]["sampleRate"], 22050)


if __name__ == "__main__":
    unittest.main()
