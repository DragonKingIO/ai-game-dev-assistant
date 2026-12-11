import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import wave


ROOT = Path(__file__).resolve().parents[1]


class GameAudioTests(unittest.TestCase):
    def cli(self, *args, success=True):
        result = subprocess.run([sys.executable, ROOT / "scripts/studio.py", *args],
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode == 0, success, result.stderr)
        return json.loads(result.stdout) if success else None

    def test_short_effect_has_verified_wav_receipt(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "pickup.wav"
            receipt = self.cli("game-audio", "--preset", "pickup", "--output", str(output))
            self.assertEqual(receipt["preset"], "pickup")
            self.assertEqual(receipt["sample_rate_hz"], 48000)
            self.assertEqual(receipt["channels"], 1)
            self.assertEqual(receipt["bytes"], output.stat().st_size)
            self.assertEqual(receipt["sha256"], hashlib.sha256(output.read_bytes()).hexdigest())
            with wave.open(str(output)) as wav:
                self.assertEqual((wav.getframerate(), wav.getsampwidth(), wav.getnchannels()),
                                 (48000, 2, 1))
                self.assertGreater(wav.getnframes(), 0)

    def test_music_loop_is_stereo_and_seed_changes_noise_effect(self):
        with tempfile.TemporaryDirectory() as temporary:
            loop = Path(temporary) / "loop.wav"
            first = Path(temporary) / "step-a.wav"
            second = Path(temporary) / "step-b.wav"
            loop_receipt = self.cli("game-audio", "--preset", "puzzle-loop", "--output", str(loop))
            self.cli("game-audio", "--preset", "footstep", "--seed", "1", "--output", str(first))
            self.cli("game-audio", "--preset", "footstep", "--seed", "2", "--output", str(second))
            self.assertTrue(loop_receipt["loop"])
            self.assertEqual(loop_receipt["channels"], 2)
            self.assertEqual(loop_receipt["duration_s"], 10.0)
            self.assertNotEqual(first.read_bytes(), second.read_bytes())

    def test_audio_capability_routes_without_allocation(self):
        effects = self.cli("plan", "游戏音效")
        music = self.cli("plan", "Flow Music")
        self.assertEqual(effects["candidates"][0]["id"], "sound-effects")
        self.assertEqual(music["candidates"][0]["id"], "music")
        self.assertFalse(effects["allocated"])
        self.assertFalse(music["allocated"])


if __name__ == "__main__":
    unittest.main()
