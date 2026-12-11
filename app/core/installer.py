"""Runs an adapter's install / verify steps as subprocesses (QProcess, never on the UI thread).

Steps:
  venv      create the engine venv (uv if available, else python -m venv)
  pip       install packages into it (uv pip / pip), optionally from a custom index
  download  run hf_download.py inside the engine venv (resumable, JSON progress)
  check     runtime check (torch/CUDA/imports in the engine venv) or file manifest check
All caches and temp files are redirected to the project's data folder on drive E:.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, Signal

from app.adapters.base import InstallStep, ModelAdapter
from app.engines.common import protocol
from app.paths import CACHE_DIR, ENGINE_SCRIPTS_DIR, base_python

log = logging.getLogger(__name__)
MANIFEST = ".tts-studio-manifest.json"


def find_uv() -> str | None:
    local = Path(sys.executable).with_name("uv.exe")
    if local.exists():
        return str(local)
    return shutil.which("uv")


def engine_env(models_dir: Path | None = None) -> dict[str, str]:
    """Environment for engine subprocesses: caches on E:, UTF-8 I/O, no GUI venv leakage."""
    tmp = CACHE_DIR / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    env = {
        "UV_CACHE_DIR": str(CACHE_DIR / "uv"),
        "UV_PYTHON_INSTALL_DIR": str(CACHE_DIR / "uv-python"),
        "UV_NO_PROGRESS": "1",
        "PIP_CACHE_DIR": str(CACHE_DIR / "pip"),
        "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        "HF_HOME": str(CACHE_DIR / "hf"),
        "HF_HUB_DISABLE_TELEMETRY": "1",
        "HF_HUB_DISABLE_SYMLINKS_WARNING": "1",
        "TORCH_HOME": str(CACHE_DIR / "torch"),
        "TMP": str(tmp),
        "TEMP": str(tmp),
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
        "PYTHONUNBUFFERED": "1",
        "PYTHONNOUSERSITE": "1",
    }
    return env


def qprocess_env(extra: dict[str, str]) -> QProcessEnvironment:
    env = QProcessEnvironment.systemEnvironment()
    for k in ("PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV", "CONDA_PREFIX"):
        env.remove(k)
    for k, v in extra.items():
        env.insert(k, v)
    return env


def kill_tree(proc: QProcess) -> None:
    pid = proc.processId()
    if not pid:
        return
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    else:
        proc.kill()


def check_weight_files(adapter: ModelAdapter, models_dir: Path) -> list[str]:
    """Compare files on disk against the manifest written after each download."""
    problems: list[str] = []
    for w in adapter.weights():
        folder = models_dir / w.folder
        mpath = folder / MANIFEST
        if not mpath.exists():
            problems.append(f"{w.label}: not downloaded ({folder})")
            continue
        try:
            manifest = json.loads(mpath.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            problems.append(f"{w.label}: unreadable manifest ({e})")
            continue
        for name, size in manifest.get("files", {}).items():
            p = folder / name
            if not p.exists():
                problems.append(f"{w.label}: missing {name}")
            elif p.stat().st_size != size:
                problems.append(f"{w.label}: {name} has {p.stat().st_size} bytes, expected {size}")
    return problems


class InstallJob(QObject):
    log_line = Signal(str)
    progress = Signal(float, str)            # overall fraction 0..1, current step label
    finished = Signal(bool, str, str, str)   # ok, error code, message, details

    def __init__(self, adapter: ModelAdapter, steps: list[InstallStep], models_dir: Path, device: str):
        super().__init__()
        self.adapter = adapter
        self.steps = steps
        self.models_dir = models_dir
        self.device = device
        self.uv = find_uv()
        self.proc: QProcess | None = None
        self.idx = -1
        self.cancelled = False
        self.done = False
        self.runtime: dict[str, Any] = {}
        self._buf = b""
        self._step_error: tuple[str, str, str] | None = None
        self._step_frac = 0.0
        self._tail: list[str] = []
        total = sum(s.weight for s in steps) or 1.0
        acc = 0.0
        self._offsets = []
        for s in steps:
            self._offsets.append((acc / total, s.weight / total))
            acc += s.weight

    # ----------------------------------------------------------------- control
    def start(self) -> None:
        self.emit_log(f"Using {'uv (' + self.uv + ')' if self.uv else 'python -m venv + pip'}")
        self._next()

    def cancel(self) -> None:
        if self.done:
            return
        self.cancelled = True
        self.emit_log("Cancelling...")
        if self.proc and self.proc.state() != QProcess.ProcessState.NotRunning:
            kill_tree(self.proc)
        else:
            self._finish(False, protocol.CANCELLED, "Installation cancelled.", "")

    # ---------------------------------------------------------------- internals
    def emit_log(self, line: str) -> None:
        line = line.rstrip()
        if not line:
            return
        self._tail.append(line)
        self._tail = self._tail[-200:]
        log.info("[install %s] %s", self.adapter.id, line)
        self.log_line.emit(line)

    def _report(self, frac_in_step: float) -> None:
        self._step_frac = max(0.0, min(1.0, frac_in_step))
        start, width = self._offsets[self.idx]
        self.progress.emit(start + width * self._step_frac, self.steps[self.idx].label)

    def _next(self) -> None:
        if self.cancelled:
            self._finish(False, protocol.CANCELLED, "Installation cancelled.", "")
            return
        self.idx += 1
        if self.idx >= len(self.steps):
            self.progress.emit(1.0, "Done")
            self._finish(True, "", "", "")
            return
        step = self.steps[self.idx]
        self._step_error = None
        self.emit_log(f"── Step {self.idx + 1}/{len(self.steps)}: {step.label}")
        self._report(0.0)
        try:
            handler = getattr(self, f"_step_{step.kind}")
            handler(step)
        except Exception as e:  # noqa: BLE001
            log.exception("install step failed to start")
            self._finish(False, protocol.UNKNOWN, f"{step.label} failed: {e}", "\n".join(self._tail))

    def _run(self, program: str, args: list[str], on_line=None) -> None:
        self.emit_log("$ " + " ".join([Path(program).name, *args]))
        self.proc = QProcess(self)
        self.proc.setProcessEnvironment(qprocess_env(engine_env(self.models_dir)))
        # separate channels: JSON protocol lines on stdout must not be interleaved with tqdm on stderr
        self.proc.setProcessChannelMode(QProcess.ProcessChannelMode.SeparateChannels)
        self._buf = b""
        self._ebuf = b""
        self._on_line = on_line
        self.proc.readyReadStandardOutput.connect(self._read)
        self.proc.readyReadStandardError.connect(self._read_err)
        self.proc.finished.connect(self._proc_finished)
        self.proc.errorOccurred.connect(self._proc_error)
        self.proc.start(program, args)

    @staticmethod
    def _decode(raw: bytes) -> str:
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            try:
                return raw.decode("oem")  # Windows console messages (e.g. cmd.exe errors)
            except (LookupError, UnicodeDecodeError):
                return raw.decode("utf-8", errors="replace")

    def _read(self) -> None:
        assert self.proc is not None
        self._buf += bytes(self.proc.readAllStandardOutput().data())
        *lines, self._buf = self._buf.replace(b"\r", b"\n").split(b"\n")
        for raw in lines:
            line = self._decode(raw).strip()
            if not line:
                continue
            if self._on_line and self._on_line(line):
                continue
            self.emit_log(line)

    def _read_err(self) -> None:
        assert self.proc is not None
        self._ebuf += bytes(self.proc.readAllStandardError().data())
        *lines, self._ebuf = self._ebuf.replace(b"\r", b"\n").split(b"\n")
        for raw in lines:
            line = self._decode(raw).strip()
            if not line or ("%|" in line and "it/s" in line) or line.startswith("Fetching ") and "%|" in line:
                continue  # tqdm bars: progress is reported through the JSON channel instead
            self.emit_log(line)

    def _proc_error(self, err) -> None:
        if err == QProcess.ProcessError.FailedToStart:
            self._step_error = (protocol.UNKNOWN, f"Could not start {self.proc.program()}", self.proc.errorString())
            self._proc_finished(-1, None)

    def _proc_finished(self, code: int, _status) -> None:
        if self.done:
            return
        if self._buf:
            self._buf += b"\n"
            self._read()
        if getattr(self, "_ebuf", b""):
            self._ebuf += b"\n"
            self._read_err()
        if self.cancelled:
            self._finish(False, protocol.CANCELLED, "Installation cancelled.", "\n".join(self._tail))
            return
        step = self.steps[self.idx]
        if code != 0 or self._step_error:
            ecode, msg, details = self._step_error or (protocol.classify("\n".join(self._tail[-40:])),
                                                       f"{step.label} failed (exit code {code}).", "")
            self._finish(False, ecode, msg, (details + "\n\n" if details else "") + "\n".join(self._tail[-120:]))
            return
        self._report(1.0)
        self._next()

    def _finish(self, ok: bool, code: str, message: str, details: str) -> None:
        if self.done:
            return
        self.done = True
        self.emit_log("Finished successfully." if ok else f"Stopped: {message}")
        self.finished.emit(ok, code, message, details)

    # ----------------------------------------------------------- step kinds
    def _step_venv(self, step: InstallStep) -> None:
        py = self.adapter.venv_python()
        if py.exists():
            self.emit_log(f"Environment already exists: {self.adapter.venv_dir()}")
            self._report(1.0)
            self._next()
            return
        self.adapter.engine_dir().mkdir(parents=True, exist_ok=True)
        base = base_python()
        if self.uv:
            self._run(self.uv, ["venv", "--python", base, str(self.adapter.venv_dir())])
        elif not Path(base).is_file():
            self._finish(False, protocol.UNKNOWN, "Python 3.12 was not found and uv is not available.",
                         "Install Python 3.12 (64-bit) from python.org, or keep uv.exe next to TTS Studio.exe.")
        else:
            self._run(base, ["-m", "venv", str(self.adapter.venv_dir())])

    def _step_pip(self, step: InstallStep) -> None:
        pkgs: list[str] = list(step.args["packages"])
        index = step.args.get("index_url")
        py = str(self.adapter.venv_python())
        if self.uv:
            args = ["pip", "install", "--python", py, *pkgs]
            if index:
                args += ["--index-url", index]
            self._run(self.uv, args)
        else:
            args = ["-m", "pip", "install", *pkgs]
            if index:
                args += ["--index-url", index]
            self._run(py, args)

    def _step_download(self, step: InstallStep) -> None:
        dest = self.models_dir / step.args["folder"]
        script = ENGINE_SCRIPTS_DIR / "common" / "hf_download.py"

        def on_line(line: str) -> bool:
            if not line.startswith("{"):
                return False
            try:
                msg = json.loads(line)
            except ValueError:
                return False
            t = msg.get("type")
            if t == "progress" and msg.get("total"):
                done, total = msg["done"], msg["total"]
                self._report(done / total)
                self.progress.emit(self._offsets[self.idx][0] + self._offsets[self.idx][1] * self._step_frac,
                                   f"{step.label} - {done / 1e9:.2f} / {total / 1e9:.2f} GB")
                return True
            if t == "log":
                self.emit_log(msg.get("message", ""))
                return True
            if t == "error":
                code = msg.get("code", protocol.UNKNOWN)
                self._step_error = (code, msg.get("message", "Download failed"), msg.get("details", ""))
                self.emit_log("ERROR: " + msg.get("message", ""))
                return True
            if t == "done":
                self.emit_log(f"Downloaded {msg.get('repo')} @ {msg.get('revision', '')[:10]}")
                return True
            return False

        self._run(str(self.adapter.venv_python()), ["-u", str(script), "--repo", step.args["repo_id"],
                                                    "--dest", str(dest)], on_line)

    def _step_check(self, step: InstallStep) -> None:
        kind = step.args.get("check")
        if kind == "files":
            problems = check_weight_files(self.adapter, self.models_dir)
            if problems:
                for p in problems:
                    self.emit_log("MISSING: " + p)
                self._finish(False, protocol.MISSING_FILES, "Some model files are missing or incomplete.",
                             "\n".join(problems))
                return
            self.emit_log("All weight files present with the expected sizes.")
            self._report(1.0)
            self._next()
            return
        if kind == "runtime":
            py = self.adapter.venv_python()
            if not py.exists():
                self._finish(False, protocol.MISSING_FILES, "The engine environment is missing.",
                             f"Not found: {py}")
                return
            script = ENGINE_SCRIPTS_DIR / "common" / "check_runtime.py"
            args = ["-u", str(script)]
            if step.args.get("imports"):
                args += ["--import", *step.args["imports"]]
            if step.args.get("dist"):
                args += ["--dist", *step.args["dist"]]

            def on_line(line: str) -> bool:
                if line.startswith("{") and '"runtime"' in line:
                    try:
                        self.runtime = json.loads(line)
                    except ValueError:
                        return False
                    rt = self.runtime
                    if rt.get("ok"):
                        self.emit_log(f"Python {rt.get('python')}, torch {rt.get('torch')} (CUDA {rt.get('torch_cuda')}), "
                                      f"packages {rt.get('packages')}")
                        if rt.get("cuda_available"):
                            self.emit_log(f"GPU: {rt.get('gpu')} ({rt.get('vram_total_gb')} GB), "
                                          f"bf16 supported: {rt.get('bf16_supported')}")
                        else:
                            self.emit_log("WARNING: CUDA is not available to PyTorch. "
                                          + ("Generation will fail with Device = cuda." if self.device == "cuda"
                                             else "Running on CPU."))
                    else:
                        self._step_error = (protocol.classify(rt.get("details", "")),
                                            "The engine environment is broken: " + rt.get("error", ""),
                                            rt.get("details", ""))
                    return True
                return False

            self._run(str(py), args, on_line)
            return
        raise ValueError(f"unknown check {kind}")
