"""Filesystem locations. Everything lives under the project folder (drive E:)."""
from __future__ import annotations

import sys
from pathlib import Path

FROZEN = bool(getattr(sys, "frozen", False))  # running as the built "TTS Studio.exe" (PyInstaller)
# Read-only files shipped with the code (assets, engine worker scripts).
BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
ROOT_FILE_NAME = "tts-studio.root"  # optional, next to the exe: one line = folder holding data/engines/models


def _app_root() -> Path:
    """Where data, engines, models and output live (writable)."""
    if not FROZEN:
        return Path(__file__).resolve().parents[1]
    exe_dir = Path(sys.executable).resolve().parent
    marker = exe_dir / ROOT_FILE_NAME
    if marker.is_file():
        target = Path(marker.read_text(encoding="utf-8").strip())
        if target.is_dir():
            return target
    return exe_dir


APP_ROOT = _app_root()
ASSETS_DIR = BUNDLE_DIR / "assets"
DATA_DIR = APP_ROOT / "data"
LOG_DIR = DATA_DIR / "logs"
DB_PATH = DATA_DIR / "tts-studio.sqlite3"
VOICES_DIR = DATA_DIR / "voices"          # reference clips for cloned voices
PREVIEWS_DIR = DATA_DIR / "previews"      # cached preset-voice previews
CACHE_DIR = DATA_DIR / "cache"            # uv / pip / HF caches, kept on E:
ENGINES_DIR = APP_ROOT / "engines"        # one isolated venv per model
DEFAULT_MODELS_DIR = APP_ROOT / "models"  # downloaded weights (configurable)
DEFAULT_OUTPUT_DIR = APP_ROOT / "output"
ENGINE_SCRIPTS_DIR = BUNDLE_DIR / "app" / "engines"   # run by the engine venvs' Python


def ensure_dirs() -> None:
    for d in (DATA_DIR, LOG_DIR, VOICES_DIR, PREVIEWS_DIR, CACHE_DIR, ENGINES_DIR):
        d.mkdir(parents=True, exist_ok=True)


def base_python() -> str:
    """The CPython 3.12 used to create engine venvs.

    From source: the base interpreter of the GUI venv. In the built exe there is no interpreter, so the
    Windows `py` launcher is asked for 3.12; failing that "3.12" is returned and uv downloads a managed
    Python 3.12 into data/cache (needs uv, which ships next to the exe).
    """
    if FROZEN:
        import subprocess
        try:
            out = subprocess.run(["py", "-3.12", "-c", "import sys; print(sys.executable)"],
                                 capture_output=True, text=True, timeout=20,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            cand = Path(out.stdout.strip())
            if out.returncode == 0 and cand.is_file():
                return str(cand)
        except (OSError, subprocess.SubprocessError):
            pass
        return "3.12"
    base = Path(getattr(sys, "_base_executable", sys.executable))
    if base.name.lower() == "pythonw.exe":
        cand = base.with_name("python.exe")
        if cand.exists():
            return str(cand)
    return str(base)


def asset(name: str) -> str:
    return str(ASSETS_DIR / name)
