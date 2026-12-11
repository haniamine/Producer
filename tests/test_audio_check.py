"""Tests for the audio clean-up: Queue flags (pure Python), DB migration, and the engine-side processing.

The engine-side tests need numpy/scipy and only run with the engine's Python:
  engines\\qwen3-tts-1.7b\\venv\\Scripts\\python.exe -m unittest tests.test_audio_check -v
With the app's .venv they are skipped.
"""
from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app" / "engines" / "common"))

from app.core import audio_check  # noqa: E402

try:
    import numpy as np  # noqa: F401
    import audio_post  # noqa: E402
    HAVE_NUMPY = True
except ImportError:
    HAVE_NUMPY = False


@dataclass
class FakeItem:
    id: int
    idx: int
    status: str
    checks: dict | None

    def check_info(self):
        return self.checks or {}


def item(i, **c):
    return FakeItem(i, i, "done", c)


class FlagTests(unittest.TestCase):
    def test_clean_job_has_no_flags(self):
        items = [item(1, pitch_hz=180, start_hz=200, end_hz=140, end_decay_ms=200),
                 item(2, pitch_hz=175, start_hz=190, end_hz=135, end_decay_ms=150),
                 item(3, pitch_hz=182, start_hz=195, end_hz=140, end_decay_ms=120)]
        self.assertEqual(audio_check.flags(items), {})

    def test_cut_ending(self):
        fl = audio_check.flags([item(1, cut_end=True, end_decay_ms=20)])
        self.assertIn("cut off", fl[1][0])

    def test_tone_off(self):
        items = [item(1, pitch_hz=170), item(2, pitch_hz=172), item(3, pitch_hz=230), item(4, pitch_hz=168)]
        fl = audio_check.flags(items)
        self.assertEqual(list(fl), [3])
        self.assertIn("higher", fl[3][0])

    def test_abrupt_join_only_between_neighbours(self):
        items = [item(1, end_hz=135), item(2, start_hz=247), item(4, start_hz=300)]
        fl = audio_check.flags(items)
        self.assertIn("clip 1", fl[2][0])   # 135 -> 247 Hz is +10.5 semitones
        self.assertNotIn(4, fl)               # clip 3 is missing: no join to judge

    def test_natural_sentence_restart_not_flagged(self):
        self.assertEqual(audio_check.flags([item(1, end_hz=134), item(2, start_hz=179)]), {})  # +5 st

    def test_unfinished_items_ignored(self):
        it = FakeItem(1, 1, "running", {"cut_end": True})
        self.assertEqual(audio_check.flags([it]), {})

    def test_peak_limited_quieter(self):
        fl = audio_check.flags([item(1, peak_limited=True, final_lufs=-23.0, target_lufs=-20.0)])
        self.assertIn("quieter", fl[1][0])

    def test_post_settings(self):
        vals = {"post_clean_end": True, "post_silence_ms": 300, "post_normalize": False,
                "post_target_lufs": -20, "post_check": True}

        class S:
            def get(self, k):
                return vals[k]
        self.assertEqual(audio_check.post_settings(S()), {"clean_end": True, "silence_ms": 300, "normalize": False,
                                                          "target_lufs": -20.0, "check": True})


class MigrationTests(unittest.TestCase):
    def test_old_database_gets_checks_column(self):
        from app.core.db import Database
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "old.sqlite3"
            con = sqlite3.connect(p)
            con.executescript("""
                CREATE TABLE items (id INTEGER PRIMARY KEY AUTOINCREMENT, job_id INTEGER NOT NULL, idx INTEGER NOT NULL,
                  line_no INTEGER NOT NULL, text TEXT NOT NULL, voice_key TEXT NOT NULL, voice_label TEXT NOT NULL,
                  instruction TEXT NOT NULL DEFAULT '', filename TEXT NOT NULL, status TEXT NOT NULL,
                  progress REAL NOT NULL DEFAULT 0, seed INTEGER, output_path TEXT, duration REAL, gen_seconds REAL,
                  error TEXT, error_details TEXT, started_at REAL, finished_at REAL, params TEXT,
                  priority INTEGER NOT NULL DEFAULT 0);""")
            con.commit()
            con.close()
            db = Database(p)
            cols = {r["name"] for r in db.conn.execute("PRAGMA table_info(items)")}
            self.assertIn("checks", cols)
            db.close()


@unittest.skipUnless(HAVE_NUMPY, "needs numpy/scipy (run with the engine's Python)")
class ProcessTests(unittest.TestCase):
    SR = 24000

    def tone(self, secs=2.0, amp=0.3, hz=180.0):
        t = np.arange(int(self.SR * secs)) / self.SR
        return (amp * np.sin(2 * np.pi * hz * t)).astype(np.float32)

    def test_fix_text_end(self):
        self.assertEqual(audio_post.fix_text_end("So who is right")[0], "So who is right.")
        self.assertEqual(audio_post.fix_text_end("Really?"), ("Really?", False))
        self.assertEqual(audio_post.fix_text_end("He said “go”")[0], "He said “go.”")
        self.assertEqual(audio_post.fix_text_end("Wait…"), ("Wait…", False))

    def test_lufs_of_reference_sine(self):
        # BS.1770: a 997 Hz sine at -20 dBFS peak (mono) reads about -23 LUFS (-20 dB peak = -23 dB RMS)
        self.assertAlmostEqual(audio_post.lufs(self.tone(3.0, 0.1, 997.0), self.SR), -23.0, delta=0.3)

    def test_normalize_hits_target(self):
        y, info = audio_post.process(self.tone(amp=0.02), self.SR, target_lufs=-20.0, analyze_pitch=False,
                                     clean_end=False)
        self.assertAlmostEqual(audio_post.lufs(y, self.SR), -20.0, delta=0.2)
        self.assertLessEqual(float(np.max(np.abs(y))), 10 ** (-1 / 20) + 1e-4)

    def test_peak_limit(self):
        _, info = audio_post.process(self.tone(amp=0.5), self.SR, target_lufs=-5.0, analyze_pitch=False)
        self.assertTrue(info["peak_limited"])

    def test_clean_end_fades_and_adds_silence(self):
        x = self.tone()
        y, info = audio_post.process(x, self.SR, silence_ms=300, normalize=False, analyze_pitch=False)
        self.assertEqual(y.size, x.size + int(0.3 * self.SR))
        self.assertTrue(info["cut_end"])                 # a tone running to the last sample is a cut ending
        self.assertLess(abs(float(y[x.size - 1])), 1e-3)  # faded to silence, no click
        self.assertEqual(float(np.max(np.abs(y[x.size:]))), 0.0)

    def test_natural_ending_not_cut(self):
        x = np.concatenate([self.tone(), np.zeros(int(0.2 * self.SR), dtype=np.float32)])
        _, info = audio_post.process(x, self.SR, analyze_pitch=False)
        self.assertFalse(info["cut_end"])

    def test_pitch_profile(self):
        p = audio_post.pitch_profile(self.tone(hz=180.0), self.SR)
        self.assertAlmostEqual(p["pitch_hz"], 180.0, delta=3.0)

    def test_check_json_serializable(self):
        _, info = audio_post.process(self.tone(), self.SR)
        json.dumps(info)


if __name__ == "__main__":
    unittest.main()
