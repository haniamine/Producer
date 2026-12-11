"""Typed settings stored in SQLite, with a change signal for the GUI."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, Signal

from app.core.db import Database
from app.paths import DEFAULT_MODELS_DIR, DEFAULT_OUTPUT_DIR

DEFAULTS: dict[str, Any] = {
    "theme": "system",                 # dark | light | system
    "output_dir": str(DEFAULT_OUTPUT_DIR),
    "naming_pattern": "{index:03}_{voice}_{text}",
    "output_format": "wav",            # wav | flac
    "sample_rate": "native",           # native | 48000
    "models_dir": str(DEFAULT_MODELS_DIR),
    "device": "cuda",                  # cuda | cpu
    "dtype": "bfloat16",               # bfloat16 | float16 | float32
    "max_concurrent": 1,
    "batch_size": 4,                   # items generated together in one worker call (GPU throughput)
    "queue_paused": False,
    "sidebar_collapsed": False,
    "split_mode": "line",              # line | paragraph
    "preload_model": False,            # load the model in the background when the app starts
    # audio clean-up of every generated clip (engines/common/audio_post.py)
    "post_clean_end": True,            # final punctuation + soft fade-out + silence after the last word
    "post_silence_ms": 300,            # silence appended after each clip
    "post_normalize": True,            # match the loudness of every clip
    "post_target_lufs": -20.0,         # loudness of each clip (the final video mix is done later, e.g. -14)
    "post_check": True,                # measure tone and ending, flag clips worth regenerating in the Queue
}


class Settings(QObject):
    changed = Signal(str, object)  # key, new value

    def __init__(self, db: Database):
        super().__init__()
        self.db = db
        self._session: dict[str, Any] = {}  # values for this run only (command-line flags), never saved

    def get(self, key: str) -> Any:
        if key in self._session:
            return self._session[key]
        return self.db.get_setting(key, DEFAULTS.get(key))

    def set(self, key: str, value: Any) -> None:
        if self.get(key) == value and key not in self._session:
            return
        self._session.pop(key, None)  # an explicit user choice replaces a session override and is saved
        self.db.set_setting(key, value)
        self.changed.emit(key, value)

    def set_for_session(self, key: str, value: Any) -> None:
        """Override a setting for this run without writing it to the database."""
        self._session[key] = value
        self.changed.emit(key, value)

    # convenience
    @property
    def models_dir(self) -> Path:
        return Path(self.get("models_dir"))

    @property
    def output_dir(self) -> Path:
        return Path(self.get("output_dir"))
