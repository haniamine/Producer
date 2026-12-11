"""Unit tests for the JSON batch tab's pure logic: parsing, file naming, output folders, job grouping.

Run: .venv\\Scripts\\python.exe -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core import json_batch as jb  # noqa: E402

VOICES = {"ryan": ("preset:ryan", "Ryan"), "narrator_v1": ("design:4", "NARRATOR_v1")}


def resolve(name: str):  # like the page: a voice label or a voice key
    n = name.strip().lower()
    return VOICES.get(n) or next((v for v in VOICES.values() if v[0] == n), None)


class NamingTests(unittest.TestCase):
    def test_tag_first_and_last_ten(self):
        text = "One critic called it a masterpiece. And the book this movie is based on."
        self.assertEqual(jb.text_tag(text), "One_critic__s_based_on")

    def test_filename_pattern(self):
        name = jb.audio_filename(7, 3, "Let's start with the numbers. And on the why, almost everyone agrees.", "wav")
        self.assertEqual(name, "007_S03_Lets_start__one_agrees.wav")

    def test_short_text_used_whole(self):
        self.assertEqual(jb.audio_filename(1, 0, "Hello there.", "flac"), "001_S00_Hello_there.flac")

    def test_unsafe_characters_removed(self):
        name = jb.audio_filename(12, 10, 'What? <a> "b" c:d / e\\f | g* — the end of it all!', "wav")
        self.assertTrue(name.startswith("012_S10_"))
        for ch in '<>:"/\\|?*':
            self.assertNotIn(ch, name)

    def test_three_digit_index_overflow_keeps_digits(self):
        self.assertTrue(jb.audio_filename(1234, 5, "abc", "wav").startswith("1234_S05_"))


class ParseTests(unittest.TestCase):
    def test_list_with_all_fields(self):
        data = [{"text": "  First   line ", "voice": "Ryan", "output": "E:/x/audio", "batch": "b1", "scene": "S02",
                 "instruction": "calm", "seed": 42},
                {"narration": "Second", "id": "S03"}]
        res = jb.parse(json.dumps(data))
        self.assertEqual(res.errors, [])
        a, b = res.entries
        self.assertEqual((a.index, a.scene, a.text, a.voice, a.output, a.batch, a.instruction, a.seed),
                         (1, 2, "First line", "Ryan", "E:/x/audio", "b1", "calm", 42))
        self.assertEqual((b.index, b.scene, b.text), (2, 3, "Second"))

    def test_object_with_defaults(self):
        doc = {"defaults": {"voice": "Ryan", "batch": "dune3", "output": "audio"},
               "items": [{"text": "a", "scene": 1}, {"text": "b", "scene": 2, "voice": "NARRATOR_v1"}]}
        res = jb.parse(json.dumps(doc))
        self.assertEqual([e.voice for e in res.entries], ["Ryan", "NARRATOR_v1"])
        self.assertEqual({e.batch for e in res.entries}, {"dune3"})

    def test_explicit_index_and_duplicates(self):
        res = jb.parse(json.dumps([{"text": "a", "index": 10}, {"text": "b", "index": 10}, {"text": "c"}]))
        self.assertEqual([e.index for e in res.entries], [10, 10, 3])
        self.assertEqual(res.entries[0].error, "")
        self.assertIn("already used", res.entries[1].error)

    def test_item_errors(self):
        res = jb.parse(json.dumps([{"voice": "Ryan"}, "nope", {"text": "x", "scene": "intro"}]))
        self.assertIn("no text", res.entries[0].error)
        self.assertEqual(res.entries[1].error, "Not an object")
        self.assertIn("invalid scene", res.entries[2].error)

    def test_unknown_fields_warn(self):
        res = jb.parse(json.dumps([{"text": "x", "visual": "v", "start": "0:00"}]))
        self.assertEqual(res.errors, [])
        self.assertTrue(res.warnings and "visual" in res.warnings[0])

    def test_document_errors(self):
        self.assertTrue(jb.parse("").errors)
        self.assertIn("line 1", jb.parse("[{").errors[0])
        self.assertTrue(jb.parse('{"a": 1}').errors)
        self.assertTrue(jb.parse("[]").errors)


class PlanTests(unittest.TestCase):
    base = Path("C:/base")

    def plan(self, data, default_voice=""):
        return jb.plan(jb.parse(json.dumps(data)).entries, base_dir=self.base, ext="wav",
                       default_voice=default_voice, resolve_voice=resolve)

    def test_folders(self):
        ps = self.plan([{"text": "a", "voice": "ryan", "output": "D:/abs/audio"},
                        {"text": "b", "voice": "ryan", "output": "rel\\audio"},
                        {"text": "c", "voice": "ryan", "batch": "My batch"}])
        self.assertEqual([p.folder for p in ps], [Path("D:/abs/audio"), self.base / "rel/audio", self.base / "My_batch"])
        self.assertTrue(all(p.ok for p in ps))

    def test_voices_and_default(self):
        ps = self.plan([{"text": "a"}, {"text": "b", "voice": "NARRATOR_v1"}, {"text": "c", "voice": "Bob"}],
                       default_voice="preset:ryan")
        self.assertEqual([p.voice_key for p in ps[:2]], ["preset:ryan", "design:4"])
        self.assertIn("unknown voice 'Bob'", ps[2].error)
        self.assertIn("no voice", self.plan([{"text": "a"}])[0].error)

    def test_same_file_twice_is_an_error(self):
        ps = self.plan([{"text": "same", "voice": "ryan", "index": 1, "output": "o"},
                        {"text": "same", "voice": "ryan", "index": 1, "output": "o"}])
        self.assertFalse(ps[1].ok)  # duplicate index already flagged by the parser

    def test_group_jobs_per_batch_and_folder(self):
        ps = self.plan([{"text": "a", "voice": "ryan", "batch": "b1", "output": "x", "scene": 1},
                        {"text": "b", "voice": "ryan", "batch": "b2", "output": "x", "scene": 1},
                        {"text": "c", "voice": "ryan", "batch": "b1", "output": "x", "scene": 2, "seed": 9,
                         "instruction": "slow"},
                        {"text": "d", "voice": "ryan", "batch": "b1", "output": "y"},
                        {"voice": "ryan"}])
        groups = jb.group_jobs(ps)
        self.assertEqual([g.name for g in groups], ["b1 (x)", "b2", "b1 (y)"])
        items = groups[0].items()
        self.assertEqual([(i.idx, i.line_no, i.filename) for i in items],
                         [(1, 1, "001_S01_a.wav"), (2, 3, "003_S02_c.wav")])
        self.assertEqual((items[1].seed, items[1].instruction), (9, "slow"))


class RewriteTests(unittest.TestCase):
    def test_delete_and_reorder_plain_list(self):
        src = json.dumps([{"text": "a"}, {"text": "b"}, {"text": "c"}])
        out = jb.rewrite(src, [3, 1])
        self.assertEqual([i["text"] for i in json.loads(out)], ["c", "a"])
        self.assertEqual([e.index for e in jb.parse(out).entries], [1, 2])

    def test_keeps_wrapper_and_defaults(self):
        src = json.dumps({"defaults": {"voice": "Ryan"}, "items": [{"text": "a"}, {"text": "b"}]})
        data = json.loads(jb.rewrite(src, [2]))
        self.assertEqual(data["defaults"], {"voice": "Ryan"})
        self.assertEqual(data["items"], [{"text": "b"}])

    def test_delete_all_gives_empty_list(self):
        out = jb.rewrite(json.dumps([{"text": "a"}]), [])
        self.assertEqual(json.loads(out), [])
        self.assertEqual(jb.parse(out).entries, [])

    def test_invalid(self):
        with self.assertRaises(ValueError):
            jb.rewrite("{}", [1])


if __name__ == "__main__":
    unittest.main()
