"""Application services wired together (no widgets here)."""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Callable

from app.adapters import registry
from app.core.db import Database
from app.core.engine import EngineManager
from app.core.install_service import InstallService
from app.core.player import Player
from app.core.settings import Settings
from app.engines.common import protocol
from app.paths import LOG_DIR, PREVIEWS_DIR

log = logging.getLogger(__name__)


class AppContext:
    def __init__(self, db_path: Path):
        self.db = Database(db_path)
        self.settings = Settings(self.db)
        self.log_dir = LOG_DIR
        self.player = Player()
        self.engines = EngineManager(self.settings)
        self.installs = InstallService(self.db, self.settings, stop_engine=self.engines.stop)
        self.queue = None  # set in start() (needs the engine manager)
        self._shutting_down = False
        self._closed = False
        from app.core.model_service import ModelService
        self.models = ModelService(self)  # model state + start/stop for the sidebar
        self.settings.changed.connect(self._on_setting)

    # ------------------------------------------------------------ lifecycle
    def start(self) -> None:
        from app.core.queue_manager import QueueManager
        if self.queue is None:
            self.queue = QueueManager(self)
            self.queue.start()

    def _begin_shutdown(self) -> None:
        """Nothing new starts from here on: no queue scheduling, no installs, no model-state refresh."""
        if self._shutting_down:
            return
        self._shutting_down = True
        self.models.shutdown()
        if self.queue:
            self.queue.shutdown()
        self.installs.shutdown()

    def engines_running(self) -> bool:
        return bool(self.engines.running_engines())

    def shutdown_async(self, done: Callable[[], None]) -> None:
        """Close without freezing the window: let the engines exit, then close everything and call done()."""
        self._begin_shutdown()

        def stopped() -> None:
            self.shutdown()
            done()

        self.engines.stop_async(None, stopped, kill_after_ms=2500)

    def shutdown(self) -> None:
        if self._closed:
            return
        self._begin_shutdown()
        self.engines.shutdown()  # blocking; nothing left to wait for after shutdown_async
        self.db.close()
        self._closed = True

    def _on_setting(self, key: str, _v) -> None:
        if key == "max_concurrent":
            self.engines.trim()

    # --------------------------------------------------------------- voices
    def voice_options(self, adapter) -> list:
        """Every voice usable with this model: preset speakers (cached from the model), designed, cloned."""
        from app.adapters.base import VoiceOption
        opts: list[VoiceOption] = []
        for s in (self.cached_presets(adapter.id) or {}).get("speakers", []):
            sid = s["id"]
            opts.append(VoiceOption(f"preset:{sid}", adapter.preset_label(sid), "preset",
                                    adapter.voice_description(sid), True))
        for v in self.db.list_voices(adapter.id):
            if v.kind == "design" and adapter.capabilities.voice_design:
                opts.append(VoiceOption(f"design:{v.id}", v.name, "design", v.description, True))
            elif v.kind == "clone" and adapter.capabilities.voice_cloning:
                opts.append(VoiceOption(f"clone:{v.id}", v.name, "clone", v.description, False))
        return opts

    def cached_presets(self, model_id: str) -> dict | None:
        return self.db.get_setting(f"presets:{model_id}")

    def fetch_presets(self, model_id: str, done: Callable[[bool, dict], None]) -> None:
        """Ask the engine for the model's preset speakers / languages (read from the checkpoint)."""
        a = registry.get(model_id)
        if not a.capabilities.preset_voices:
            done(True, {"speakers": [], "languages": []})
            return
        path = a.model_path(self.settings.models_dir, "custom_voice")

        def ok(data: dict):
            self.db.set_setting(f"presets:{model_id}", data)
            done(True, data)

        def err(code: str, msg: str, details: str):
            done(False, {"code": code, "message": msg, "details": details})

        self.engines.request(model_id, "list_voices", {"model_path": str(path)}, on_result=ok, on_error=err)

    # ----------------------------------------------------------------- test
    def preview_path(self, model_id: str, name: str) -> Path:
        d = PREVIEWS_DIR / model_id
        d.mkdir(parents=True, exist_ok=True)
        ext = self.settings.get("output_format")
        return d / f"{name}.{ext}"

    def generate_sample(self, model_id: str, *, text: str, voice_key: str, voice_record=None, instruction: str = "",
                        params: dict | None = None, output: Path, done: Callable[[bool, dict], None],
                        on_progress: Callable[[dict], None] | None = None) -> tuple:
        """One-off generation (test voice, previews, voice design samples) outside the queue."""
        a = registry.get(model_id)
        p = a.default_params()
        if params:
            p.update(params)
        try:
            payload = a.build_generate(
                text=text, voice_key=voice_key, instruction=instruction, params=p, voice_record=voice_record,
                models_dir=self.settings.models_dir, output_path=output, out_format=self.settings.get("output_format"),
                sample_rate="native", device=self.settings.get("device"), dtype=self.settings.get("dtype"))
        except ValueError as e:
            done(False, {"title": "Invalid request", "message": str(e)})
            return None, None
        self.player.release(str(output))

        def ok(data: dict):
            done(True, data)

        def err(code: str, msg: str, details: str):
            title, hint = protocol.FRIENDLY.get(code, protocol.FRIENDLY[protocol.UNKNOWN])
            done(False, {"code": code, "title": title, "message": f"{msg}\n\n{hint}" if code != protocol.CANCELLED else msg,
                         "details": details})

        return self.engines.request(model_id, "generate", payload, on_result=ok, on_error=err, on_progress=on_progress)

    def test_voice(self, model_id: str, done: Callable[[bool, dict], None]) -> None:
        a = registry.get(model_id)

        def with_presets(ok: bool, data: dict):
            if not ok:
                title, hint = protocol.FRIENDLY.get(data.get("code"), protocol.FRIENDLY[protocol.UNKNOWN])
                done(False, {"title": title, "message": f"{data.get('message')}\n\n{hint}", "details": data.get("details")})
                return
            ids = [s["id"] for s in data.get("speakers", [])]
            if not ids:
                done(False, {"title": "No preset voices", "message": "The model reported no preset speakers."})
                return
            pick = next((s for s in a.test_speakers() if s in ids), ids[0])
            self.generate_sample(model_id, text=a.test_text(), voice_key=f"preset:{pick}",
                                 output=self.preview_path(model_id, "test"), done=done)

        self.fetch_presets(model_id, with_presets)
