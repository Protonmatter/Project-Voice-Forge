"""Offline contract tests for the Cybernetic Commander mastering utility."""
import importlib.util
import hashlib
import json
import pathlib
import struct
import sys
import tempfile
import unittest


SCRIPT = (
    pathlib.Path(__file__).parents[1]
    / "examples"
    / "voice-profiles"
    / "cybernetic-commander"
    / "master_voice.py"
)
SPEC = importlib.util.spec_from_file_location("cybernetic_master_voice", SCRIPT)
master_voice = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = master_voice
SPEC.loader.exec_module(master_voice)


class TestCyberneticMastering(unittest.TestCase):
    def test_checked_in_name_free_samples_are_hash_bound(self):
        sample_dir = SCRIPT.parent / "samples"
        manifest = json.loads(
            (sample_dir / "manifest.json").read_text(encoding="utf-8")
        )
        expected = {
            "ac789-flight-path.wav",
            "air-conditioner-dry.wav",
            "air-conditioner-mastered.wav",
            "api-version-protocol.wav",
            "coffee-invitation.wav",
            "daddy-question.wav",
            "quarterly-revenue.wav",
        }
        self.assertEqual({row["path"] for row in manifest["samples"]}, expected)
        forbidden = ("min kang", "bob", "miles", "dyson", "skynet", "cyberdyne", "polaris")
        for row in manifest["samples"]:
            path = sample_dir / row["path"]
            self.assertTrue(path.is_file())
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), row["artifact"]["sha256"])
            actual = master_voice.inspect_pcm_wav(path)
            self.assertEqual(actual["channels"], row["artifact"]["channels"])
            self.assertEqual(actual["sampleRateHz"], row["artifact"]["sampleRate"])
            self.assertEqual(actual["bitsPerSample"], row["artifact"]["bitsPerSample"])
            self.assertEqual(actual["frames"], row["artifact"]["frames"])
            self.assertEqual(row["artifact"]["exactClipSamples"], 0)
            self.assertEqual(row["qa"]["spokenNames"], [])
            self.assertEqual(row["qa"]["nameScreening"], "pass")
            screened = "{} {}".format(row["intendedText"], row["offlineAsr"]).lower()
            self.assertFalse(any(term in screened for term in forbidden))

    def test_checked_in_named_dialogue_is_hash_bound_and_not_promoted(self):
        dialogue_dir = SCRIPT.parent / "dialogue"
        manifest = json.loads(
            (dialogue_dir / "manifest.json").read_text(encoding="utf-8")
        )
        expected = {
            "skynet-judgment-day-dry.wav",
            "skynet-judgment-day-husky-eq.wav",
        }
        self.assertEqual(
            {row["path"] for row in manifest["artifacts"]}, expected
        )
        self.assertEqual(
            manifest["text"]["declaredNames"], ["Skynet", "John Connor"]
        )
        self.assertFalse(manifest["qa"]["humanListeningCompleted"])
        self.assertEqual(manifest["qa"]["promotion"], "not approved")
        self.assertFalse(
            manifest["generation"]["identityReference"]["redistributed"]
        )
        for row in manifest["artifacts"]:
            path = dialogue_dir / row["path"]
            self.assertTrue(path.is_file())
            self.assertEqual(path.stat().st_size, row["bytes"])
            self.assertEqual(
                hashlib.sha256(path.read_bytes()).hexdigest(), row["sha256"]
            )
            actual = master_voice.inspect_pcm_wav(path)
            self.assertEqual(actual["channels"], row["channels"])
            self.assertEqual(actual["sampleRateHz"], row["sampleRate"])
            self.assertEqual(actual["bitsPerSample"], row["bitsPerSample"])
            self.assertEqual(row["exactClipSamples"], 0)

    def test_preset_encodes_requested_transform(self):
        preset = master_voice.MasteringPreset()
        chain = master_voice.build_transform_filter(preset)
        self.assertAlmostEqual(preset.pitch_scale, 2 ** (-0.75 / 12), places=12)
        self.assertIn("tempo=0.93", chain)
        self.assertIn("formant=preserved", chain)
        self.assertIn("equalizer=f=115", chain)
        self.assertIn("equalizer=f=310", chain)
        self.assertIn("equalizer=f=3200", chain)
        self.assertIn("equalizer=f=4700", chain)
        self.assertIn("acompressor=threshold=0.05:ratio=3", chain)
        self.assertIn("asoftclip=type=tanh", chain)
        self.assertTrue(chain.endswith("aresample=24000"))

    def test_loudnorm_parser_uses_last_complete_measurement(self):
        first = {
            "input_i": "-20.0",
            "input_tp": "-3.0",
            "input_lra": "2.0",
            "input_thresh": "-30.0",
            "target_offset": "0.1",
        }
        second = dict(first, input_i="-16.51", input_tp="-1.09")
        text = "prefix\n{}\nnoise\n{}\nsuffix".format(
            json.dumps(first), json.dumps(second)
        )
        self.assertEqual(master_voice.parse_loudnorm_json(text), second)

    def test_loudnorm_parser_rejects_incomplete_output(self):
        with self.assertRaisesRegex(ValueError, "did not contain"):
            master_voice.parse_loudnorm_json("no measurement")
        with self.assertRaisesRegex(ValueError, "missing"):
            master_voice.parse_loudnorm_json('{"input_i": "-16.5"}')

    def test_setpoint_compensates_measured_short_form_error(self):
        self.assertAlmostEqual(
            master_voice.next_loudness_setpoint(-16.5, -16.5, -16.72),
            -16.28,
        )

    def test_setpoint_interpolates_bracketing_measurements(self):
        self.assertAlmostEqual(
            master_voice.next_loudness_setpoint(
                -16.27, -16.5, -16.42, -16.35, -16.58
            ),
            -16.31,
        )

    def test_inspects_extensible_pcm24_wav(self):
        # WAVE_FORMAT_EXTENSIBLE with the PCM subtype, matching FFmpeg PCM24.
        pcm_guid = bytes.fromhex("0100000000001000800000aa00389b71")
        fmt = struct.pack(
            "<HHIIHHHHI16s",
            0xFFFE,
            1,
            24000,
            72000,
            3,
            24,
            22,
            24,
            4,
            pcm_guid,
        )
        frames = 240
        data = b"\0" * (frames * 3)
        riff_size = 4 + 8 + len(fmt) + 8 + len(data)
        payload = (
            b"RIFF"
            + struct.pack("<I", riff_size)
            + b"WAVE"
            + b"fmt "
            + struct.pack("<I", len(fmt))
            + fmt
            + b"data"
            + struct.pack("<I", len(data))
            + data
        )
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "test.wav"
            path.write_bytes(payload)
            actual = master_voice.inspect_pcm_wav(path)
        self.assertEqual(actual["channels"], 1)
        self.assertEqual(actual["sampleRateHz"], 24000)
        self.assertEqual(actual["bitsPerSample"], 24)
        self.assertEqual(actual["frames"], frames)
        self.assertAlmostEqual(actual["durationSeconds"], 0.01)

    def test_refuses_unsafe_or_invalid_paths_before_ffmpeg(self):
        preset = master_voice.MasteringPreset()
        with tempfile.TemporaryDirectory() as directory:
            source = pathlib.Path(directory) / "source.wav"
            source.write_bytes(b"not used")
            with self.assertRaisesRegex(ValueError, "must differ"):
                master_voice.master_voice(
                    source, source, source.with_suffix(".json"), "ffmpeg", preset
                )
            with self.assertRaisesRegex(ValueError, r"\.wav"):
                master_voice.master_voice(
                    source,
                    pathlib.Path(directory) / "output.mp3",
                    pathlib.Path(directory) / "output.json",
                    "ffmpeg",
                    preset,
                )
            output = pathlib.Path(directory) / "output.wav"
            output.write_bytes(b"preserve me")
            with self.assertRaisesRegex(FileExistsError, "--force"):
                master_voice.master_voice(
                    source,
                    output,
                    pathlib.Path(directory) / "output.json",
                    "ffmpeg",
                    preset,
                )


if __name__ == "__main__":
    unittest.main()
