"""End-to-end GPU test through the real GUI (QTest clicks, no mouse takeover):

 1. Settings > Test voice  (one short sample)
 2. Create: 2 lines x 2 preset voices, language English -> Add to queue
 3. Wait for the queue to finish, then report speed (s of audio per minute of processing) and VRAM.
Screenshots are written to <out-dir>. Uses the real database/folders.
Run: .venv\\Scripts\\python.exe -u tools\\e2e_batch.py <out-dir>
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import Qt, QTimer  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.paths import DB_PATH, ensure_dirs  # noqa: E402

LINES = [
    "The old lighthouse keeper climbed the stairs one last time, counting every step.",
    "Tonight the sea was calm, and the light would shine for someone else.",
]
VOICES = ["preset:ryan", "preset:serena"]
UTIL: list[int] = []


def gpu_used_mb() -> int | None:
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used,utilization.gpu", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=5,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        mem, util = (int(x) for x in out.strip().splitlines()[0].split(","))
        UTIL.append(util)
        return mem
    except Exception:  # noqa: BLE001
        return None


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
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
    from app.gui.pages.settings_page import SettingsPage
    ctx = AppContext(DB_PATH)
    ctx.settings.set("queue_paused", False)
    batch_size = int(sys.argv[2]) if len(sys.argv) > 2 else 4
    skip_test = len(sys.argv) > 3 and sys.argv[3] == "skip-test"
    ctx.settings.set("batch_size", batch_size)
    job_name = f"E2E lighthouse 2x2 (batch {batch_size})"
    ThemeManager(app, ctx.settings).apply()
    win = build_main_window(ctx)
    win.resize(1360, 900)
    win.show()
    report: dict = {"gpu_baseline_mb": gpu_used_mb(), "gpu_peak_mb": 0, "items": []}
    t_start = time.time()

    def shot(name):
        win.grab().save(str(out / f"{name}.png"))
        print("screenshot", name, flush=True)

    def sample_gpu():
        v = gpu_used_mb()
        if v:
            report["gpu_peak_mb"] = max(report["gpu_peak_mb"], v)

    gpu_timer = QTimer()
    gpu_timer.timeout.connect(sample_gpu)
    gpu_timer.start(500)

    # ---- 1. test voice
    s_idx, settings = win.page(SettingsPage)
    card = settings.cards[0]

    orig_test = ctx.test_voice

    def test_voice_spy(model_id, done):
        def wrapped(ok, info):
            report["test_voice"] = {"ok": ok, **{k: info.get(k) for k in ("duration", "gen_seconds", "load_seconds",
                                                                        "vram_peak_gb", "vram_reserved_gb",
                                                                        "output_path", "message", "seed")}}
            print("TEST VOICE:", json.dumps(report["test_voice"]), flush=True)
            if not ok:
                print(info.get("details", "")[-2000:], flush=True)
            done(ok, info)
            QTimer.singleShot(800, lambda: (shot("05-settings-after-test"), step_create()))
        orig_test(model_id, wrapped)

    ctx.test_voice = test_voice_spy

    def step_test():
        win.go_to(s_idx)
        print("installed:", ctx.installs.installed_ids(), flush=True)
        if card.a.id not in ctx.installs.installed_ids():
            print("model not installed - abort", flush=True)
            app.exit(2)
            return
        QTest.mouseClick(card.test_btn, Qt.MouseButton.LeftButton)
        QTimer.singleShot(1500, lambda: shot("04-settings-testing"))

    # ---- 2. create batch through the form
    c_idx, create = win.page(CreatePage)
    q_idx, queue = win.page(QueuePage)

    def step_create():
        win.go_to(c_idx)
        create.mode.set_value("simple")
        create._switch_mode("simple")
        create.split.set_value("line")
        create.text.setPlainText("\n".join(LINES))
        create.set_selected_voices(VOICES)
        create._set_params({"language": "English", "seed": 1234})
        create.instruction.setText("Calm, warm storytelling voice.")
        create.job_name.setText(job_name)
        app.processEvents()
        print("planned files:", create.files_lbl.text(), "|", create.dest_lbl.text().replace("\n", " | "), flush=True)
        shot(f"06-create-filled-b{batch_size}")
        report["t_queue"] = time.time()
        QTest.mouseClick(create.add_btn, Qt.MouseButton.LeftButton)
        QTimer.singleShot(3000, lambda: (win.go_to(q_idx), shot(f"07-queue-running-b{batch_size}")))
        poll.start(1000)

    def on_batch(item_ids, d):
        rec = {"items": item_ids, **{k: v for k, v in d.items() if k != "items"},
               "files": [(r.get("output_path"), r.get("duration")) for r in (d.get("items") or [d])]}
        report["items"].append(rec)
        print("BATCH DONE:", json.dumps(rec), flush=True)

    ctx.queue.batch_finished.connect(on_batch)
    seen_failed: set[int] = set()

    def check_done():
        jobs = [j for j in ctx.db.list_jobs() if j.name == job_name]
        if not jobs:
            return
        job = jobs[-1]
        items = ctx.db.list_items(job.id)
        for it in items:
            if it.status == "failed" and it.id not in seen_failed:
                seen_failed.add(it.id)
                print("ITEM FAILED:", it.error, (it.error_details or "")[-1500:], flush=True)
        if all(i.status in ("done", "failed", "cancelled") for i in items):
            poll.stop()
            report["t_done"] = time.time()
            win.go_to(q_idx)
            row = queue.job_rows.get(job.id)
            if row:
                row.setExpanded(True)
                queue.tree.setCurrentItem(row)
            QTimer.singleShot(800, lambda: finish(job, items))

    poll = QTimer()
    poll.timeout.connect(check_done)

    def finish(job, items):
        shot(f"08-queue-done-b{batch_size}")
        done = [r for r in report["items"]]
        audio = sum(r.get("audio_seconds") or r.get("duration") or 0 for r in done)
        gen = sum(r["gen_seconds"] for r in done)
        load = sum(r.get("load_seconds", 0) for r in done)
        wall = report["t_done"] - report["t_queue"]
        report["summary"] = {
            "files_done": sum(1 for i in items if i.status == "done"), "files_total": len(items),
            "audio_seconds": round(audio, 2), "generation_seconds": round(gen, 2), "model_load_seconds": round(load, 2),
            "wall_seconds_from_add_to_done": round(wall, 2),
            "audio_s_per_min_generation": round(audio / gen * 60, 1) if gen else None,
            "audio_s_per_min_wall": round(audio / wall * 60, 1) if wall else None,
            "rtf_generation": round(gen / audio, 3) if audio else None,
            "torch_peak_allocated_gb": max((r.get("vram_peak_gb") or 0) for r in done) if done else None,
            "torch_peak_reserved_gb": max((r.get("vram_reserved_gb") or 0) for r in done) if done else None,
            "gpu_total_used_peak_mb": report["gpu_peak_mb"], "gpu_baseline_mb": report["gpu_baseline_mb"],
            "outputs": [i.output_path for i in items],
            "gpu_util_avg_during_run": round(sum(UTIL[-max(1, int(wall * 2)):]) / max(1, len(UTIL[-max(1, int(wall * 2)):])), 1),
        }
        print("SUMMARY:", json.dumps(report["summary"], indent=1), flush=True)
        report["batch_size"] = batch_size
        (out / f"report-b{batch_size}.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
        ok = report["summary"]["files_done"] == len(items)
        QTimer.singleShot(500, lambda: app.exit(0 if ok else 1))

    QTimer.singleShot(1200, step_create if skip_test else step_test)
    QTimer.singleShot(30 * 60 * 1000, lambda: (print("TIMEOUT", flush=True), app.exit(3)))
    rc = app.exec()
    print(f"total {time.time() - t_start:.0f}s rc={rc}", flush=True)
    ctx.shutdown()
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
