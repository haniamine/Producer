"""Model state for the sidebar: is the model loaded, loading, generating or stopped; start / stop it.

Without this, the engine starts on the first generation (so the first file waits for the engine to start
and the checkpoint to load). Start loads a checkpoint in advance; "Preload model when the app starts"
(Settings) does it at startup. Stop shuts the engine down and frees the VRAM. Because the queue would
restart the engine for its next item, stopping while items are waiting pauses the queue first.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable

from PySide6.QtCore import QObject, QTimer, Signal

from app.adapters import registry
from app.engines.common import protocol

log = logging.getLogger(__name__)

VARIANT_LABELS = {"custom_voice": "preset voices", "voice_design": "designed voices", "base": "cloned voices"}


@dataclass
class ModelState:
    key: str          # not_installed | installing | stopped | stopping | starting | loading | idle | ready | busy | error
    text: str         # short label for the sidebar
    detail: str = ""  # tooltip
    model_id: str = ""

    @property
    def can_start(self) -> bool:
        return self.key in ("stopped", "idle", "error")

    @property
    def can_stop(self) -> bool:
        return self.key in ("starting", "loading", "idle", "ready", "busy")


class ModelService(QObject):
    changed = Signal(object)   # ModelState

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self._starting = False          # a load we asked for is in flight
        self._stopped_by_user = False   # show "Stopped" rather than the last error after a stop
        self._stopping = False          # a stop we asked for is in progress
        self._closed = False
        self.state = ModelState("stopped", "Stopped")
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(60)
        self._debounce.timeout.connect(self.refresh)
        ctx.engines.activity.connect(lambda _m: self._debounce.start())
        ctx.installs.state_changed.connect(lambda _m: self._debounce.start())
        self.refresh()

    # ------------------------------------------------------------- which model
    def model_id(self) -> str | None:
        installed = self.ctx.installs.installed_ids()
        for a in registry.all_adapters():
            if a.id in installed:
                return a.id
        return None

    def preload_variant(self, model_id: str) -> str:
        """The checkpoint used last (saved per model), else the preset-voice one."""
        v = self.ctx.db.get_setting(f"last_variant:{model_id}")
        return v if v in VARIANT_LABELS else "custom_voice"

    # ------------------------------------------------------------------ state
    def shutdown(self) -> None:
        self._closed = True  # the DB closes right after: no more refreshes
        self._debounce.stop()

    def refresh(self) -> None:
        if self._closed:
            return
        mid = self.model_id()
        if mid:
            engines = self.ctx.engines.engines(mid)
            if any(e.running for e in engines) and not self._stopping:
                self._stopped_by_user = False  # started again (by the user, the queue or a preview)
            for e in engines:  # remember the checkpoint in use: Start / preload loads that one next time
                if e.loaded_variant in VARIANT_LABELS and self.ctx.db.get_setting(f"last_variant:{mid}") != e.loaded_variant:
                    self.ctx.db.set_setting(f"last_variant:{mid}", e.loaded_variant)
        new = self._compute()
        if new != self.state:
            self.state = new
            self.changed.emit(new)

    def _compute(self) -> ModelState:
        mid = self.model_id()
        if mid is None:
            busy = [a for a in registry.all_adapters() if self.ctx.installs.is_busy(a.id)]
            if busy:
                return ModelState("installing", "Installing…", "A model is being installed (Settings).")
            return ModelState("not_installed", "No model", "Install a model in Settings.")
        a = registry.get(mid)
        if self.ctx.installs.is_busy(mid):
            return ModelState("installing", "Installing…", f"{a.display_name} is being installed or verified.", mid)
        engines = self.ctx.engines.engines(mid)
        running = [e for e in engines if e.running]
        name = a.display_name
        if self._stopping and running:
            return ModelState("stopping", "Stopping…", f"Stopping the {name} engine and freeing the VRAM.", mid)
        if not running:
            err = next((e.last_error for e in engines if e.last_error), "")
            if err and not self._stopped_by_user:
                return ModelState("error", "Error", f"{name}: {err}\nClick start to try again.", mid)
            return ModelState("stopped", "Stopped", f"{name} is not loaded (no VRAM used). The first generation "
                                                    "starts it, or click start to load it now.", mid)
        loaded = [e for e in running if e.loaded_variant]
        variants = ", ".join(sorted({VARIANT_LABELS.get(e.loaded_variant, e.loaded_variant) for e in loaded}))
        if any(e.loaded_variant and not e.loading and any(p.cmd == "generate" for p in e.pending.values())
               for e in running):
            return ModelState("busy", "Generating…", f"{name} ({variants}) is generating audio.", mid)
        if any(e.loading or (e.working and not e.loaded_variant) for e in running):
            return ModelState("loading", "Loading model…", f"Loading {name} into VRAM (first time after a "
                                                           "restart can take longer: the weights are read "
                                                           "from disk).", mid)
        if any(not e.ready for e in running):
            return ModelState("starting", "Starting…", f"Starting the {name} engine.", mid)
        if loaded:
            secs = next((e.load_seconds for e in loaded if e.load_seconds), None)
            t = f"\nLoaded in {secs:.1f} s." if secs else ""
            return ModelState("ready", "Ready", f"{name} is loaded ({variants}). Generation starts at once.{t}", mid)
        return ModelState("idle", "Engine on", f"The {name} engine is running but no checkpoint is loaded yet.", mid)

    # ---------------------------------------------------------------- actions
    def start(self) -> str | None:
        """Load the model in advance. Returns an error message, or None."""
        mid = self.model_id()
        if mid is None:
            return "No model is installed. Install one in Settings."
        if self.ctx.installs.is_busy(mid):
            return "The model is being installed or verified. Try again when it is done."
        if self._starting:
            return None
        a = registry.get(mid)
        s = self.ctx.settings
        variant = self.preload_variant(mid)
        payload = {"variant": variant, "model_path": str(a.model_path(s.models_dir, variant)),
                   "device": s.get("device"), "dtype": s.get("dtype")}
        self._starting = True
        self._stopped_by_user = False

        def ok(d: dict):
            self._starting = False
            log.info("model preloaded (%s) in %ss", variant, d.get("load_seconds"))
            self.refresh()

        def err(code: str, msg: str, _details: str):
            self._starting = False
            if code != protocol.CANCELLED:
                log.warning("preload failed: %s %s", code, msg)
            self.refresh()

        log.info("preloading %s (%s)", mid, variant)
        self.ctx.engines.request(mid, "load", payload, slot=0, on_result=ok, on_error=err)
        self.refresh()
        return None

    def queue_has_work(self) -> bool:
        q = self.ctx.queue
        if q is None:
            return False
        if q.running:
            return True
        return not q.paused and any(j.status in ("queued", "running") for j in self.ctx.db.list_jobs())

    def stop(self, pause_queue: bool = True, on_done: Callable[[], None] | None = None) -> None:
        """Stop every engine of the model (frees VRAM) without blocking the GUI. Running items go back to
        the queue. on_done runs once the engines have exited."""
        mid = self.state.model_id or self.model_id()
        if not mid:
            if on_done:
                QTimer.singleShot(0, on_done)
            return
        if pause_queue and self.queue_has_work() and self.ctx.queue is not None:
            self.ctx.queue.set_paused(True)  # otherwise the queue restarts the engine for the next item
        self._stopped_by_user = True
        self._stopping = True
        log.info("stopping the %s engine (user)", mid)

        def stopped() -> None:
            self._stopping = False
            log.info("the %s engine stopped", mid)
            self.refresh()
            if on_done:
                on_done()

        self.ctx.engines.stop_async(mid, stopped)
        self.refresh()

    def preload_at_startup(self) -> None:
        if self.ctx.settings.get("preload_model") and self.model_id():
            err = self.start()
            if err:
                log.info("preload skipped: %s", err)
