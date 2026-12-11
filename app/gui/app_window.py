"""Builds the main window with its pages and wires navigation between them."""
from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QMessageBox

from app.engines.common import protocol
from app.gui.main_window import MainWindow
from app.gui.model_status import ModelStatus
from app.gui.pages.create_page import CreatePage
from app.gui.pages.json_batch_page import JsonBatchPage
from app.gui.pages.queue_page import QueuePage
from app.gui.pages.settings_page import SettingsPage
from app.gui.widgets import show_error


def build_main_window(ctx) -> MainWindow:
    ctx.start()  # creates the queue manager
    create = CreatePage(ctx)
    batch = JsonBatchPage(ctx)
    queue = QueuePage(ctx)
    settings = SettingsPage(ctx)
    win = MainWindow(ctx, [("create", "Create", create), ("braces", "JSON batch", batch),
                           ("queue", "Queue", queue), ("settings", "Settings", settings)])
    queue.bind()
    win.sidebar.set_status_widget(ModelStatus(ctx))
    create_idx, batch_idx = win.page(CreatePage)[0], win.page(JsonBatchPage)[0]
    queue_idx, settings_idx = win.page(QueuePage)[0], win.page(SettingsPage)[0]

    create.open_queue.connect(lambda: win.go_to(queue_idx))
    batch.open_queue.connect(lambda: win.go_to(queue_idx))
    create.go_settings.clicked.connect(lambda: win.go_to(settings_idx))
    batch.go_settings.clicked.connect(lambda: win.go_to(settings_idx))

    def edit(job_id: int):
        job = ctx.db.get_job(job_id)
        if not job:
            return
        if job.spec.get("source") == "json_batch":
            # file names and folders come from the JSON: edit the JSON and queue the items again
            win.go_to(batch_idx)
            QMessageBox.information(win, "Edit a JSON batch job",
                                    f"“{job.name}” was queued from the JSON batch tab. Edit the JSON there, "
                                    "click Show list, then queue the items again (use Regenerate in the queue "
                                    "to redo items with the same text).")
            return
        win.go_to(create_idx)
        create.load_job(job)

    queue.edit_job.connect(edit)

    shown: set[str] = set()

    def on_failed(job_id: int, item_id: int, code: str, msg: str, details: str):
        # per-item errors are shown in the queue; systemic ones also get one dialog
        if code in (protocol.NO_CUDA, protocol.OOM, protocol.MISSING_FILES, protocol.DISK_FULL) and code not in shown:
            shown.add(code)
            title, hint = protocol.FRIENDLY[code]
            paused = " The queue has been paused." if ctx.queue.paused else ""
            show_error(win, title, f"{msg}\n\n{hint}{paused}", details)

    ctx.queue.item_failed.connect(on_failed)

    def update_badge(*_):
        running = sum(1 for j in ctx.db.list_jobs() if j.status in ("running", "queued"))
        win.sidebar.set_badge(queue_idx, f"({running})" if running else "")

    ctx.queue.jobs_changed.connect(update_badge)
    ctx.queue.job_changed.connect(update_badge)
    update_badge()
    # Settings > "Preload model when the app starts": load it once the window is on screen
    QTimer.singleShot(400, ctx.models.preload_at_startup)
    return win
