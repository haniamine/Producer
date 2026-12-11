"""Unit tests for pure logic: text splitting, CSV import, naming, planning, DB queue behaviour.

Run: .venv\\Scripts\\python.exe -m unittest discover -s tests -v
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core import jobs  # noqa: E402
from app.core.db import Database  # noqa: E402
from app.core.queue_manager import job_status_from  # noqa: E402
from app.engines.common import protocol  # noqa: E402


class TextTests(unittest.TestCase):
    def test_split_lines(self):
        self.assertEqual(jobs.split_text("a\n\n b \r\nc", "line"), ["a", "b", "c"])

    def test_split_paragraphs(self):
        txt = "first line\nstill first\n\nsecond\n\n\n third "
        self.assertEqual(jobs.split_text(txt, "paragraph"), ["first line still first", "second", "third"])

    def test_csv_with_header(self):
        recs, errs = jobs.parse_csv("text,voice,instruction,filename\nHello,ryan,happy,greet\nBye,,,\n")
        self.assertEqual(errs, [])
        self.assertEqual(recs[0], {"text": "Hello", "voice": "ryan", "instruction": "happy", "filename": "greet"})
        self.assertEqual(recs[1]["text"], "Bye")

    def test_csv_semicolon_and_unknown_column(self):
        recs, errs = jobs.parse_csv("Text;Voice;Extra\nHi;aiden;x\n")
        self.assertEqual(recs, [{"text": "Hi", "voice": "aiden"}])
        self.assertTrue(errs and "Extra".lower() in errs[0].lower())

    def test_csv_single_column_no_header(self):
        recs, _ = jobs.parse_csv("one\ntwo\n")
        self.assertEqual([r["text"] for r in recs], ["one", "two"])

    def test_csv_missing_text_column(self):
        recs, errs = jobs.parse_csv("a,b\n1,2\n")
        self.assertEqual(recs, [])
        self.assertTrue(errs)


class PlanTests(unittest.TestCase):
    labels = {"preset:ryan": "Ryan", "preset:vivian": "Vivian", "clone:3": "My Voice"}

    def plan(self, rows, voices, pattern="{index:03}_{voice}_{text}"):
        return jobs.plan_items(rows, voices, pattern=pattern, job_name="Job", ext="wav", voice_labels=self.labels)

    def test_lines_times_voices_voice_major(self):
        rows = [jobs.Row("Hello there", line_no=1), jobs.Row("Second line", line_no=2)]
        p = self.plan(rows, [("preset:ryan", "Ryan"), ("preset:vivian", "Vivian")])
        self.assertEqual(p.errors, [])
        self.assertEqual(len(p.items), 4)
        self.assertEqual([i.voice_key for i in p.items], ["preset:ryan"] * 2 + ["preset:vivian"] * 2)
        self.assertEqual(p.items[0].filename, "001_Ryan_Hello_there.wav")
        self.assertEqual([i.idx for i in p.items], [1, 2, 3, 4])

    def test_row_voice_overrides_selection(self):
        rows = [jobs.Row("A", voice="clone:3", line_no=1), jobs.Row("B", line_no=2)]
        p = self.plan(rows, [("preset:ryan", "Ryan")])
        self.assertEqual(sorted(i.voice_key for i in p.items), ["clone:3", "preset:ryan"])

    def test_unknown_row_voice_is_an_error(self):
        p = self.plan([jobs.Row("A", voice="nobody", line_no=1)], [("preset:ryan", "Ryan")])
        self.assertTrue(any("unknown voice" in e for e in p.errors))

    def test_filename_column_and_uniqueness(self):
        rows = [jobs.Row("A", filename="intro", line_no=1), jobs.Row("B", filename="intro", line_no=2)]
        p = self.plan(rows, [("preset:ryan", "Ryan")])
        self.assertEqual([i.filename for i in p.items], ["intro.wav", "intro_2.wav"])

    def test_filename_column_multi_voice_gets_suffix(self):
        p = self.plan([jobs.Row("A", filename="intro", line_no=1)], [("preset:ryan", "Ryan"), ("preset:vivian", "Vivian")])
        self.assertEqual([i.filename for i in p.items], ["intro_Ryan.wav", "intro_Vivian.wav"])

    def test_bad_pattern(self):
        p = self.plan([jobs.Row("A", line_no=1)], [("preset:ryan", "Ryan")], pattern="{nope}")
        self.assertTrue(p.errors and "pattern" in p.errors[0])

    def test_unsafe_characters_removed(self):
        p = self.plan([jobs.Row('What? "Yes": a/b\\c*', line_no=1)], [("preset:ryan", "Ryan")], pattern="{text}")
        self.assertEqual(p.items[0].filename, "What_Yes_abc.wav")

    def test_nothing_to_do(self):
        p = self.plan([jobs.Row("A", line_no=1)], [])
        self.assertEqual(p.items, [])
        self.assertTrue(p.errors)


class DbTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "t.sqlite3")

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def _items(self, n):
        return [dict(idx=i, line_no=i, text=f"t{i}", voice_key="preset:ryan", voice_label="Ryan",
                     filename=f"{i}.wav") for i in range(1, n + 1)]

    def test_queue_order_and_recovery(self):
        j1 = self.db.add_job("one", "m", {}, "out", self._items(2))
        j2 = self.db.add_job("two", "m", {}, "out", self._items(1))
        first = self.db.next_queued_item(set(), {"m"})
        self.assertEqual(first.job_id, j1)
        self.db.move_job(j2, -1)
        self.assertEqual(self.db.next_queued_item(set(), {"m"}).job_id, j2)
        self.assertIsNone(self.db.next_queued_item(set(), {"other-model"}))
        self.db.update_item(first.id, status="running")
        self.db.set_job_status(j1, "running")
        self.assertEqual(self.db.recover_interrupted(), 1)
        self.assertEqual(self.db.get_item(first.id).status, "queued")
        self.assertEqual(self.db.get_job(j1).status, "queued")

    def test_item_params_and_priority(self):
        items = self._items(2)
        items[1]["params"] = {"temperature": 0.5}
        j1 = self.db.add_job("one", "m", {}, "out", items)
        j2 = self.db.add_job("two", "m", {}, "out", self._items(1))
        a, b = self.db.list_items(j1)
        self.assertEqual((a.param_overrides(), b.param_overrides()), ({}, {"temperature": 0.5}))
        late = self.db.list_items(j2)[0]
        self.db.update_item(late.id, priority=1)  # Save & regenerate now: before every other job
        self.assertEqual(self.db.next_queued_item(set(), {"m"}).id, late.id)

    def test_append_and_renumber(self):
        j = self.db.add_job("one", "m", {}, "out", [self._items(3)[2]])  # line 3 first
        self.db.append_items(j, self._items(2))                          # then lines 1, 2
        self.assertEqual([i.idx for i in self.db.list_items(j)], [3, 4, 5])  # appended after the last idx
        self.db.renumber_items(j)
        items = self.db.list_items(j)
        self.assertEqual([(i.idx, i.line_no) for i in items], [(1, 1), (2, 2), (3, 3)])

    def test_migrates_v1_items_table(self):
        import sqlite3
        path = Path(self.tmp.name) / "old.sqlite3"
        con = sqlite3.connect(path)
        con.executescript("CREATE TABLE items (id INTEGER PRIMARY KEY AUTOINCREMENT, job_id INTEGER, idx INTEGER, "
                          "line_no INTEGER, text TEXT, voice_key TEXT, voice_label TEXT, instruction TEXT DEFAULT '', "
                          "filename TEXT, status TEXT, progress REAL DEFAULT 0, seed INTEGER, output_path TEXT, "
                          "duration REAL, gen_seconds REAL, error TEXT, error_details TEXT, started_at REAL, "
                          "finished_at REAL);")
        con.close()
        db = Database(path)
        cols = {r["name"] for r in db.conn.execute("PRAGMA table_info(items)")}
        db.close()
        self.assertTrue({"params", "priority"} <= cols)

    def test_delete_cascades(self):
        j = self.db.add_job("one", "m", {}, "out", self._items(3))
        self.db.delete_job(j)
        self.assertEqual(self.db.list_items(j), [])

    def test_settings_and_model_state(self):
        self.db.set_setting("theme", "dark")
        self.assertEqual(self.db.get_setting("theme"), "dark")
        self.assertEqual(self.db.model_state("x")["status"], "not_installed")
        self.db.set_model_state("x", "installed", extra={"a": 1})
        self.db.set_model_state("x", "installed", extra={"b": 2})
        self.assertEqual(self.db.model_state("x")["extra"], {"a": 1, "b": 2})


class StatusTests(unittest.TestCase):
    def test_job_status(self):
        from app.core.db import Item

        def it(s):
            return Item(id=1, job_id=1, idx=1, line_no=1, text="", voice_key="", voice_label="", instruction="",
                        filename="", status=s)
        self.assertEqual(job_status_from([it("done"), it("running")]), "running")
        self.assertEqual(job_status_from([it("done"), it("queued")]), "queued")
        self.assertEqual(job_status_from([it("done"), it("done")]), "done")
        self.assertEqual(job_status_from([it("failed"), it("cancelled")]), "failed")
        self.assertEqual(job_status_from([it("done"), it("failed")]), "partial")
        self.assertEqual(job_status_from([it("cancelled")]), "cancelled")


class ClassifyTests(unittest.TestCase):
    def test_classify(self):
        self.assertEqual(protocol.classify("torch.OutOfMemoryError: CUDA out of memory."), protocol.OOM)
        self.assertEqual(protocol.classify("OSError: [Errno 28] No space left on device"), protocol.DISK_FULL)
        self.assertEqual(protocol.classify("AssertionError: Torch not compiled with CUDA enabled"), protocol.NO_CUDA)
        self.assertEqual(protocol.classify("requests.exceptions.ConnectionError: Max retries exceeded"),
                         protocol.DOWNLOAD_FAILED)
        self.assertEqual(protocol.classify("KeyError: 'x'"), protocol.UNKNOWN)


class AdapterTests(unittest.TestCase):
    def test_qwen_payloads(self):
        from types import SimpleNamespace
        from app.adapters.registry import get
        a = get("qwen3-tts-1.7b")
        common = dict(params=a.default_params(), models_dir=Path("M"), output_path=Path("o.wav"), out_format="wav",
                      sample_rate="native", device="cuda", dtype="bfloat16")
        p = a.build_generate(text="hi", voice_key="preset:ryan", instruction="happy", voice_record=None, **common)
        self.assertEqual((p["variant"], p["speaker"], p["instruct"]), ("custom_voice", "ryan", "happy"))
        self.assertTrue(p["model_path"].endswith("Qwen3-TTS-12Hz-1.7B-CustomVoice"))
        self.assertIsNone(p["sample_rate"])
        d = a.build_generate(text="hi", voice_key="design:1", instruction="whisper",
                             voice_record=SimpleNamespace(description="Old man."), **common)
        self.assertEqual((d["variant"], d["instruct"]), ("voice_design", "Old man. whisper"))
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
            ref = f.name
        c = a.build_generate(text="hi", voice_key="clone:2", instruction="ignored",
                             voice_record=SimpleNamespace(name="v", ref_audio=ref, ref_text="t", x_vector_only=False),
                             **common)
        self.assertEqual(c["variant"], "base")
        self.assertNotIn("instruct", c)
        with self.assertRaises(ValueError):
            a.build_generate(text="hi", voice_key="clone:2", instruction="", voice_record=None, **common)
        Path(ref).unlink()

    def test_install_plan(self):
        from app.adapters.registry import get
        steps = get("qwen3-tts-1.7b").install_steps()
        kinds = [s.kind for s in steps]
        self.assertEqual(kinds[:3], ["venv", "pip", "pip"])
        self.assertEqual(kinds.count("download"), 3)
        self.assertEqual(kinds[-1], "check")


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "s.sqlite3")

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_session_override_is_not_saved(self):
        from app.core.settings import Settings
        st = Settings(self.db)
        st.set("theme", "dark")
        st.set_for_session("theme", "light")
        self.assertEqual(st.get("theme"), "light")
        self.assertEqual(Settings(self.db).get("theme"), "dark")  # a new run sees the saved value
        st.set("theme", "light")  # an explicit choice is saved even if it equals the override
        self.assertEqual(Settings(self.db).get("theme"), "light")


if __name__ == "__main__":
    unittest.main()
