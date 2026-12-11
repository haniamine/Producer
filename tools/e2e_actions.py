"""End-to-end test of queue actions through the GUI and services, on the real GPU.

Covers: pause, reorder (move up), resume, cancel a running job (toolbar button), retry, edit -> re-queue,
regenerate with new seed, delete with files, and restart persistence (shut down while an item runs,
start a new context on the same DB: the item comes back queued and completes).
Run: .venv\\Scripts\\python.exe -u tools\\e2e_actions.py <out-dir>
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QEventLoop, Qt, QTimer  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.paths import DB_PATH, ensure_dirs  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def purge_test_jobs(db) -> int:
    """Remove jobs this test created (names start with 'ACT ') and their ACT_* output folders."""
    import shutil
    n = 0
    for job in db.list_jobs():
        if job.name.startswith("ACT "):
            folder = Path(job.output_dir)
            if folder.name.startswith("ACT_"):
                shutil.rmtree(folder, ignore_errors=True)
            db.delete_job(job.id)
            n += 1
    return n


def check(name, ok, info=""):
    RESULTS.append((name, bool(ok), info))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}  {info}", flush=True)


def wait_until(cond, timeout=600, step=250) -> bool:
    t0 = time.time()
    while time.time() - t0 < timeout:
        if cond():
            return True
        loop = QEventLoop()
        QTimer.singleShot(step, loop.quit)
        loop.exec()
    return False


def main() -> int:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    ensure_dirs()
    from app.core.logging_setup import setup_logging
    setup_logging()
    app = QApplication(sys.argv[:1])
    from app.context import AppContext
    from app.gui.theme_manager import ThemeManager
    from app.gui.app_window import build_main_window
    from app.gui.pages.create_page import CreatePage
    from app.gui.pages.queue_page import QueuePage
    ctx = AppContext(DB_PATH)
    print(f"removed {purge_test_jobs(ctx.db)} leftover test job(s)", flush=True)
    ThemeManager(app, ctx.settings).apply()
    win = build_main_window(ctx)
    win.resize(1360, 900)
    win.show()
    c_idx, create = win.page(CreatePage)
    q_idx, qpage = win.page(QueuePage)
    q = ctx.queue
    db = ctx.db

    def add(name, lines, voices, params=None):
        win.go_to(c_idx)
        create.cancel_edit()
        create.mode.set_value("simple")
        create._switch_mode("simple")
        create.text.setPlainText("\n".join(lines))
        create.set_selected_voices(voices)
        create._set_params({"language": "English", "seed": -1, **(params or {})})
        create.instruction.setText("")
        create.job_name.setText(name)
        app.processEvents()
        QTest.mouseClick(create.add_btn, Qt.MouseButton.LeftButton)
        app.processEvents()
        return [j for j in db.list_jobs() if j.name == name][-1]

    def statuses(job_id):
        return [i.status for i in db.list_items(job_id)]

    def select_job(job_id):
        win.go_to(q_idx)
        qpage.rebuild()
        qpage.tree.setCurrentItem(qpage.job_rows[job_id])
        app.processEvents()

    try:
        # ---------------------------------------------------------------- pause + reorder + resume
        q.set_paused(True)
        long = "This sentence is long on purpose, so that there is enough time to press cancel while it is being spoken aloud."
        a = add("ACT A", [long, "Second line of job A.", "Third line of job A."], ["preset:aiden"])
        b = add("ACT B", ["Job B jumps the queue."], ["preset:ryan"])
        time.sleep(0.5)
        check("paused: nothing starts", wait_until(lambda: False, timeout=2) is False and not q.running,
              f"running={list(q.running)}")
        select_job(b.id)
        QTest.mouseClick(qpage.btn_up, Qt.MouseButton.LeftButton)
        order = [j.id for j in db.list_jobs()]
        check("move up reorders jobs", order.index(b.id) < order.index(a.id), f"order={order}")
        win.grab().save(str(out / "a1-paused-reordered.png"))
        QTest.mouseClick(qpage.pause_btn, Qt.MouseButton.LeftButton)  # resume
        check("resume starts job B first", wait_until(lambda: any(r.job_id == b.id for r in q.running.values()), 60),
              f"running jobs={[r.job_id for r in q.running.values()]}")
        check("job B completes", wait_until(lambda: statuses(b.id) == ["done"], 600), str(statuses(b.id)))

        # ---------------------------------------------------------------- cancel running job A
        first_a = db.list_items(a.id)[0]
        check("job A item 1 starts", wait_until(lambda: first_a.id in q.running, 120))
        wait_until(lambda: (q.running.get(first_a.id) and q.running[first_a.id].audio_seconds >= 1.0), 300)
        win.go_to(q_idx)
        qpage.rebuild()
        win.grab().save(str(out / "a2-running.png"))
        select_job(a.id)
        t_cancel = time.time()
        QTest.mouseClick(qpage.btn_cancel, Qt.MouseButton.LeftButton)
        ok = wait_until(lambda: all(s in ("cancelled", "done") for s in statuses(a.id)), 60)
        lat = time.time() - t_cancel
        it1 = db.get_item(first_a.id)
        check("cancel stops the running item cleanly", ok and it1.status == "cancelled" and
              not (Path(db.get_job(a.id).output_dir) / it1.filename).exists(),
              f"statuses={statuses(a.id)} in {lat:.1f}s")
        check("job A status = cancelled", db.get_job(a.id).status == "cancelled", db.get_job(a.id).status)
        win.grab().save(str(out / "a3-cancelled.png"))

        # ---------------------------------------------------------------- retry
        select_job(a.id)
        QTest.mouseClick(qpage.btn_retry, Qt.MouseButton.LeftButton)
        check("retry re-queues cancelled items", wait_until(lambda: statuses(a.id) == ["done"] * 3, 900),
              str(statuses(a.id)))

        # ---------------------------------------------------------------- edit -> re-queue
        qpage.edit_job.emit(a.id)
        app.processEvents()
        check("edit opens the job in Create", create.editing_job == a.id and win.stack.currentIndex() == c_idx)
        create.text.setPlainText("Edited job A, only one line now.")
        app.processEvents()
        win.grab().save(str(out / "a4-editing.png"))
        QTest.mouseClick(create.add_btn, Qt.MouseButton.LeftButton)
        check("save re-queues edited job (1 item)", wait_until(lambda: statuses(a.id) == ["done"], 600),
              str(statuses(a.id)))
        check("edited text stored", db.list_items(a.id)[0].text.startswith("Edited job A"))

        # ---------------------------------------------------------------- regenerate with new seed
        it = db.list_items(a.id)[0]
        old_seed, old_mtime = it.seed, os.path.getmtime(it.output_path)
        q.requeue(a.id, [it.id], new_seed=True)
        ok = wait_until(lambda: db.get_item(it.id).status == "done", 600)
        it2 = db.get_item(it.id)
        check("regenerate item (new seed, file rewritten)", ok and it2.seed != old_seed and
              os.path.getmtime(it2.output_path) > old_mtime, f"seed {old_seed} -> {it2.seed}")

        # ---------------------------------------------------------------- delete with files
        files = [i.output_path for i in db.list_items(b.id) if i.output_path]
        q.delete_job(b.id, delete_files=True)
        check("delete job removes it and its files", db.get_job(b.id) is None and not any(os.path.exists(f) for f in files),
              f"files={files}")

        # ---------------------------------------------------------------- restart persistence
        c = add("ACT C restart", [long], ["preset:serena"])
        c_item = db.list_items(c.id)[0]
        wait_until(lambda: c_item.id in q.running, 120)
        check("job C running before 'app close'", c_item.id in q.running)
        win.close()  # closeEvent -> ctx.shutdown(): leaves the item 'running' in the DB, stops the engine
        app.processEvents()
        ctx2 = AppContext(DB_PATH)
        st_before = ctx2.db.get_item(c_item.id).status
        ctx2.start()
        st_after = ctx2.db.get_item(c_item.id).status
        check("on restart the interrupted item is re-queued", st_before == "running" and st_after in ("queued", "running"),
              f"{st_before} -> {st_after}")
        ok = wait_until(lambda: ctx2.db.get_item(c_item.id).status == "done", 600)
        check("re-queued item completes after restart", ok, ctx2.db.get_item(c_item.id).status)
        print(f"cleaned up {purge_test_jobs(ctx2.db)} test job(s)", flush=True)
        ctx2.shutdown()
    except Exception as e:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        check("no exception", False, repr(e))
    passed = all(r[1] for r in RESULTS)
    print(f"{sum(r[1] for r in RESULTS)}/{len(RESULTS)} checks passed", flush=True)
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
