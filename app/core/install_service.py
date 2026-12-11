"""Install / verify / uninstall models; tracks state in SQLite and exposes Qt signals."""
from __future__ import annotations

import logging
import os
import shutil
import threading
import time
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QObject, Signal

from app.adapters import registry
from app.core.db import Database
from app.core.installer import InstallJob
from app.core.settings import Settings
from app.engines.common import protocol

log = logging.getLogger(__name__)


def dir_size(path: Path) -> int:
    total = 0
    for root, _d, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


class InstallService(QObject):
    log_line = Signal(str, str)           # model_id, line
    progress = Signal(str, float, str)    # model_id, fraction, label
    state_changed = Signal(str)           # model_id
    operation_failed = Signal(str, str, str, str)  # model_id, code, message, details
    _size_ready = Signal(str, object)  # object: sizes exceed 32-bit int

    def __init__(self, db: Database, settings: Settings, stop_engine: Callable[[str], None]):
        super().__init__()
        self.db = db
        self.settings = settings
        self.stop_engine = stop_engine
        self.jobs: dict[str, InstallJob] = {}
        self.logs: dict[str, list[str]] = {}
        self.last_progress: dict[str, tuple[float, str]] = {}
        self._size_ready.connect(self._on_size)
        # an install interrupted by closing the app is not a valid install
        for a in registry.all_adapters():
            st = db.model_state(a.id)
            if st["status"] == "installing":
                db.set_model_state(a.id, "error", "Installation was interrupted (the app closed). "
                                                  "Click Install to resume - finished parts are kept.")

    # ------------------------------------------------------------------ state
    def status(self, model_id: str) -> dict:
        return self.db.model_state(model_id)

    def installed_ids(self) -> set[str]:
        return {a.id for a in registry.all_adapters() if self.status(a.id)["status"] == "installed"}

    def is_busy(self, model_id: str) -> bool:
        return model_id in self.jobs

    # -------------------------------------------------------------- operations
    def install(self, model_id: str) -> None:
        a = registry.get(model_id)
        self._start(model_id, a.install_steps(), "install")

    def verify(self, model_id: str) -> None:
        a = registry.get(model_id)
        self._start(model_id, a.verify_steps(), "verify")

    def _start(self, model_id: str, steps, mode: str) -> None:
        if model_id in self.jobs:
            return
        self.stop_engine(model_id)
        a = registry.get(model_id)
        models_dir = self.settings.models_dir
        models_dir.mkdir(parents=True, exist_ok=True)
        prev = self.status(model_id)
        job = InstallJob(a, steps, models_dir, self.settings.get("device"))
        self.jobs[model_id] = job
        self.logs[model_id] = []
        self.last_progress[model_id] = (0.0, "Starting...")
        job.log_line.connect(lambda line, m=model_id: self._on_log(m, line))
        job.progress.connect(lambda f, lbl, m=model_id: self._on_progress(m, f, lbl))
        job.finished.connect(lambda ok, code, msg, det, m=model_id, md=mode, p=prev: self._on_finished(m, md, p, ok, code, msg, det))
        status = "installing" if mode == "install" else prev["status"]
        self.db.set_model_state(model_id, status if mode == "install" else prev["status"],
                                None if mode == "install" else prev.get("error"), None,
                                {"models_dir": str(models_dir)} if mode == "install" else None)
        self.state_changed.emit(model_id)
        self._on_log(model_id, f"{'Installing' if mode == 'install' else 'Verifying'} {a.display_name} "
                               f"into {a.engine_dir()} (weights: {models_dir})")
        job.start()

    def cancel(self, model_id: str) -> None:
        job = self.jobs.get(model_id)
        if job:
            job.cancel()

    def uninstall(self, model_id: str, delete_weights: bool) -> tuple[bool, str]:
        if model_id in self.jobs:
            return False, "An installation is running for this model."
        a = registry.get(model_id)
        self.stop_engine(model_id)
        errors = []
        try:
            if a.engine_dir().exists():
                shutil.rmtree(a.engine_dir())
        except OSError as e:
            errors.append(f"Could not delete {a.engine_dir()}: {e}")
        if delete_weights:
            models_dir = Path(self.status(model_id)["extra"].get("models_dir") or self.settings.models_dir)
            for w in a.weights():
                p = models_dir / w.folder
                try:
                    if p.exists():
                        shutil.rmtree(p)
                except OSError as e:
                    errors.append(f"Could not delete {p}: {e}")
        self.db.set_model_state(model_id, "not_installed" if not errors else "error",
                                "; ".join(errors) or None)
        self.state_changed.emit(model_id)
        return (not errors), "\n".join(errors)

    # ----------------------------------------------------------------- signals
    def _on_log(self, model_id: str, line: str) -> None:
        buf = self.logs.setdefault(model_id, [])
        buf.append(line)
        del buf[:-2000]
        self.log_line.emit(model_id, line)

    def _on_progress(self, model_id: str, frac: float, label: str) -> None:
        self.last_progress[model_id] = (frac, label)
        self.progress.emit(model_id, frac, label)

    def _on_finished(self, model_id: str, mode: str, prev: dict, ok: bool, code: str, msg: str, details: str) -> None:
        job = self.jobs.pop(model_id, None)
        a = registry.get(model_id)
        runtime = job.runtime if job else {}
        extra = {"runtime": runtime} if runtime else {}
        if ok:
            extra.update({"installed_at" if mode == "install" else "verified_at": time.time()})
            self.db.set_model_state(model_id, "installed", None, None, extra)
            threading.Thread(target=lambda: self._size_ready.emit(model_id, dir_size(a.engine_dir())),
                             daemon=True).start()
        elif code == protocol.CANCELLED:
            self.db.set_model_state(model_id, "error" if mode == "install" else prev["status"],
                                    "Installation was cancelled. Click Install to resume - finished parts are kept."
                                    if mode == "install" else prev.get("error"), None, extra)
        else:
            title, hint = protocol.FRIENDLY.get(code, protocol.FRIENDLY[protocol.UNKNOWN])
            self.db.set_model_state(model_id, "error", f"{title}: {msg}", details, extra)
            self.operation_failed.emit(model_id, code, f"{msg}\n\n{hint}", details)
        self.state_changed.emit(model_id)

    def _on_size(self, model_id: str, size: int) -> None:
        self.db.set_model_state(model_id, self.status(model_id)["status"], self.status(model_id)["error"],
                                self.status(model_id)["details"], {"engine_bytes": size})
        self.state_changed.emit(model_id)

    def shutdown(self) -> None:
        for job in list(self.jobs.values()):
            job.cancel()
