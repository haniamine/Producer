"""GUI side of the engine protocol: worker subprocesses driven by QProcess (non-blocking)."""
from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass
from typing import Any, Callable

from PySide6.QtCore import QObject, QProcess, QTimer, Signal

from app.adapters import registry
from app.adapters.base import ModelAdapter
from app.core.installer import engine_env, kill_tree, qprocess_env
from app.engines.common import protocol

log = logging.getLogger(__name__)

ResultCb = Callable[[dict], None]
ErrorCb = Callable[[str, str, str], None]          # code, message, details
ProgressCb = Callable[[dict], None]


@dataclass
class Pending:
    rid: str
    cmd: str
    payload: dict
    on_result: ResultCb | None
    on_error: ErrorCb | None
    on_progress: ProgressCb | None
    sent: bool = False


class EngineProcess(QObject):
    """One warm worker process for one model."""
    status_changed = Signal(str)   # starting | ready | stopped
    activity = Signal()            # pending requests, loading or loaded checkpoint changed

    def __init__(self, adapter: ModelAdapter, slot: int, models_dir_fn: Callable[[], Any]):
        super().__init__()
        self.a = adapter
        self.slot = slot
        self.models_dir_fn = models_dir_fn
        self.proc: QProcess | None = None
        self.ready = False
        self.pending: dict[str, Pending] = {}
        self.order: list[str] = []
        self._out = b""
        self._err = b""
        self.stderr_tail: list[str] = []
        self._stopping = False
        self.loaded_variant: str | None = None   # checkpoint in VRAM (custom_voice | voice_design | base)
        self.load_seconds: float | None = None
        self.loading = False                     # the worker reported it is loading a checkpoint
        self.last_error = ""                     # last crash / load failure (cleared on a new start)
        self.log = logging.getLogger(f"engine.{adapter.id}.{slot}")

    # ---------------------------------------------------------------- lifecycle
    def ensure_started(self) -> None:
        if self.proc is not None and self.proc.state() != QProcess.ProcessState.NotRunning:
            return
        py = self.a.venv_python()
        if not py.exists():
            raise FileNotFoundError(f"Engine environment not found ({py}). Install the model in Settings.")
        self.ready = False
        self._stopping = False
        self.last_error = ""
        self._out = self._err = b""
        self.proc = QProcess(self)
        self.proc.setProcessEnvironment(qprocess_env(engine_env(self.models_dir_fn())))
        self.proc.readyReadStandardOutput.connect(self._read_out)
        self.proc.readyReadStandardError.connect(self._read_err)
        self.proc.finished.connect(self._on_finished)
        self.proc.errorOccurred.connect(self._on_error)
        self.log.info("starting worker %s", self.a.worker_script())
        self.proc.start(str(py), ["-u", str(self.a.worker_script())])
        self.status_changed.emit("starting")
        self.activity.emit()

    def stop(self, wait_ms: int = 0, kill_after_ms: int = 4000) -> None:
        """Ask the worker to exit. wait_ms > 0 blocks the GUI until it has (killed after wait_ms); otherwise
        it returns at once and the worker is killed if it is still alive after kill_after_ms."""
        if self.proc is None or self.proc.state() == QProcess.ProcessState.NotRunning:
            return
        self._stopping = True
        proc = self.proc
        try:
            proc.write(b'{"cmd": "shutdown"}\n')
            proc.closeWriteChannel()
        except RuntimeError:
            pass
        if wait_ms:
            if not proc.waitForFinished(wait_ms):
                kill_tree(proc)
        else:
            QTimer.singleShot(kill_after_ms, lambda: proc.state() != QProcess.ProcessState.NotRunning and kill_tree(proc))

    def kill(self) -> None:
        if self.proc is not None and self.proc.state() != QProcess.ProcessState.NotRunning:
            self._stopping = True
            kill_tree(self.proc)

    @property
    def busy(self) -> bool:
        return bool(self.pending)

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.state() != QProcess.ProcessState.NotRunning

    @property
    def working(self) -> bool:
        """A load or a generation is pending (not just a quick query like list_voices)."""
        return any(p.cmd in ("load", "generate") for p in self.pending.values())

    # ---------------------------------------------------------------- requests
    def request(self, cmd: str, payload: dict | None = None, on_result: ResultCb | None = None,
                on_error: ErrorCb | None = None, on_progress: ProgressCb | None = None) -> str:
        rid = uuid.uuid4().hex[:12]
        p = Pending(rid, cmd, dict(payload or {}), on_result, on_error, on_progress)
        self.pending[rid] = p
        self.order.append(rid)
        self.activity.emit()
        try:
            self.ensure_started()
        except Exception as e:  # noqa: BLE001
            self._fail(rid, protocol.MISSING_FILES, str(e), "")
            return rid
        if self.ready:
            self._send(p)
        return rid

    def cancel(self, rid: str) -> None:
        if rid not in self.pending:
            return
        p = self.pending[rid]
        if not p.sent:
            self._fail(rid, protocol.CANCELLED, "Cancelled.", "")
            return
        self._write({"cmd": "cancel", "target": rid})

    def _send(self, p: Pending) -> None:
        p.sent = True
        self._write({"id": p.rid, "cmd": p.cmd, **p.payload})

    def _write(self, obj: dict) -> None:
        if self.proc is None:
            return
        self.proc.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))

    def _fail(self, rid: str, code: str, msg: str, details: str) -> None:
        p = self.pending.pop(rid, None)
        if rid in self.order:
            self.order.remove(rid)
        if p and p.cmd in ("load", "generate"):
            self.loading = False
            if code not in (protocol.CANCELLED,) and p.cmd == "load":
                self.last_error = msg
        if p:
            self.activity.emit()
        if p and p.on_error:
            p.on_error(code, msg, details)

    # ------------------------------------------------------------------ io
    def _read_out(self) -> None:
        self._out += bytes(self.proc.readAllStandardOutput().data())
        *lines, self._out = self._out.split(b"\n")
        for raw in lines:
            line = raw.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                self.log.info("stdout: %s", line)
                continue
            self._dispatch(msg)

    def _read_err(self) -> None:
        self._err += bytes(self.proc.readAllStandardError().data())
        *lines, self._err = self._err.replace(b"\r", b"\n").split(b"\n")
        for raw in lines:
            line = raw.decode("utf-8", errors="replace").rstrip()
            if line:
                self.stderr_tail.append(line)
                self.log.info("%s", line)
        del self.stderr_tail[:-150]

    def _dispatch(self, msg: dict) -> None:
        t = msg.get("type")
        if t == "ready":
            self.ready = True
            self.log.info("worker ready (pid %s, python %s)", msg.get("pid"), msg.get("python"))
            self.status_changed.emit("ready")
            for rid in list(self.order):
                p = self.pending.get(rid)
                if p and not p.sent:
                    self._send(p)
            return
        if t == "log":
            self.log.info("%s", msg.get("message"))
            return
        rid = msg.get("id")
        p = self.pending.get(rid) if rid else None
        if t == "progress":
            if msg.get("stage") == "loading" and not self.loading:
                self.loading = True
                self.activity.emit()
            elif msg.get("stage") not in (None, "loading") and self.loading:
                self.loading = False
                self.activity.emit()
            if p and p.on_progress:
                p.on_progress(msg)
            return
        if p is None:
            return
        self.pending.pop(rid, None)
        if rid in self.order:
            self.order.remove(rid)
        if p.cmd in ("load", "generate"):
            self.loading = False
            data = msg.get("data") or {}
            if t == "result" and p.payload.get("variant"):
                self.loaded_variant = p.payload["variant"]
                if data.get("load_seconds"):
                    self.load_seconds = float(data["load_seconds"])
            elif t == "error" and p.cmd == "load":
                self.last_error = msg.get("message", "")
        self.activity.emit()
        if t == "result":
            if p.on_result:
                p.on_result(msg.get("data") or {})
        elif t == "error":
            if p.on_error:
                p.on_error(msg.get("code", protocol.UNKNOWN), msg.get("message", ""), msg.get("details", ""))

    def _on_error(self, err) -> None:
        if err == QProcess.ProcessError.FailedToStart:
            self.last_error = f"Could not start the engine: {self.proc.errorString()}"
            self._fail_all(protocol.ENGINE_CRASHED, f"Could not start the engine: {self.proc.errorString()}")

    def _on_finished(self, code: int, _status) -> None:
        self.ready = False
        self.loaded_variant = None
        self.loading = False
        self.status_changed.emit("stopped")
        self.log.info("worker exited with code %s", code)
        if self._stopping:
            self._fail_all(protocol.CANCELLED, "Engine stopped.")
        else:
            self.last_error = f"The engine process exited (code {code})."
            tail = "\n".join(self.stderr_tail[-80:])
            self._fail_all(protocol.classify(tail) if protocol.classify(tail) != protocol.UNKNOWN
                           else protocol.ENGINE_CRASHED, f"The engine process exited (code {code}).", tail)

    def _fail_all(self, code: str, msg: str, details: str = "") -> None:
        for rid in list(self.pending):
            self._fail(rid, code, msg, details)
        self.activity.emit()


class EngineManager(QObject):
    """Pool of worker processes per model (size = max concurrent jobs)."""
    activity = Signal(str)   # model_id: an engine of this model started/stopped/loaded/got busy

    def __init__(self, settings):
        super().__init__()
        self.settings = settings
        self.pools: dict[str, list[EngineProcess]] = {}

    def _pool(self, model_id: str) -> list[EngineProcess]:
        pool = self.pools.setdefault(model_id, [])
        want = max(1, int(self.settings.get("max_concurrent")))
        a = registry.get(model_id)
        while len(pool) < want:
            e = EngineProcess(a, len(pool), lambda: self.settings.models_dir)
            e.activity.connect(lambda mid=model_id: self.activity.emit(mid))
            e.status_changed.connect(lambda _s, mid=model_id: self.activity.emit(mid))
            pool.append(e)
        return pool

    def engines(self, model_id: str) -> list[EngineProcess]:
        """Existing workers of this model (does not create any)."""
        return list(self.pools.get(model_id, []))

    def engine(self, model_id: str, slot: int = 0) -> EngineProcess:
        return self._pool(model_id)[slot]

    def slots(self, model_id: str) -> int:
        return max(1, int(self.settings.get("max_concurrent")))

    def request(self, model_id: str, cmd: str, payload: dict | None = None, *, slot: int = 0,
                on_result: ResultCb | None = None, on_error: ErrorCb | None = None,
                on_progress: ProgressCb | None = None) -> tuple[EngineProcess, str]:
        eng = self.engine(model_id, slot)
        rid = eng.request(cmd, payload, on_result, on_error, on_progress)
        return eng, rid

    def stop(self, model_id: str) -> None:
        """Blocking stop (up to 3 s): used before an install touches the model files."""
        for e in self.pools.get(model_id, []):
            e.stop(wait_ms=3000)

    def running_engines(self, model_id: str | None = None) -> list[EngineProcess]:
        pools = [self.pools.get(model_id, [])] if model_id else list(self.pools.values())
        return [e for pool in pools for e in pool if e.running]

    def stop_async(self, model_id: str | None, done: Callable[[], None], kill_after_ms: int = 4000) -> None:
        """Stop the workers of one model (every model when model_id is None) without blocking the GUI.

        done() runs once they have all exited: a worker still alive after kill_after_ms is killed, and done()
        runs anyway after a safety delay if an exit is never reported."""
        left = self.running_engines(model_id)
        if not left:
            QTimer.singleShot(0, done)
            return
        remaining = set(range(len(left)))
        state = {"fired": False}
        guard = QTimer(self)
        guard.setSingleShot(True)

        def finish() -> None:
            if state["fired"]:
                return
            state["fired"] = True
            guard.stop()
            guard.deleteLater()
            done()

        def exited(i: int) -> None:
            remaining.discard(i)
            if not remaining:
                finish()

        guard.timeout.connect(finish)
        guard.start(kill_after_ms + 4000)
        for i, e in enumerate(left):
            # connected after the engine's own handler: the engine has updated its state when this runs
            e.proc.finished.connect(lambda *_a, i=i: exited(i))
            e.stop(kill_after_ms=kill_after_ms)

    def trim(self) -> None:
        """Stop surplus idle workers after max_concurrent was lowered."""
        want = max(1, int(self.settings.get("max_concurrent")))
        for pool in self.pools.values():
            while len(pool) > want and not pool[-1].busy:
                e = pool.pop()
                e.stop()
                self.activity.emit(e.a.id)

    def shutdown(self) -> None:
        for pool in self.pools.values():
            for e in pool:
                e.stop(wait_ms=2500)
