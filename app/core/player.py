"""In-app audio preview (QtMultimedia)."""
from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import QObject, QUrl, Signal
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer

log = logging.getLogger(__name__)


class Player(QObject):
    state_changed = Signal(str)   # path being played, or "" when stopped
    error = Signal(str)

    def __init__(self):
        super().__init__()
        self.out = QAudioOutput()
        self.out.setVolume(0.9)
        self.mp = QMediaPlayer()
        self.mp.setAudioOutput(self.out)
        self.current = ""
        self.mp.playbackStateChanged.connect(self._on_state)
        self.mp.errorOccurred.connect(lambda _e, msg: (log.warning("playback error: %s", msg), self.error.emit(msg)))

    def play(self, path: str) -> None:
        if not path or not Path(path).exists():
            self.error.emit(f"File not found: {path}")
            return
        if self.current == path and self.mp.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.stop()
            return
        self.mp.stop()
        self.current = path
        self.mp.setSource(QUrl.fromLocalFile(path))
        self.mp.play()

    def stop(self) -> None:
        self.mp.stop()

    def release(self, path: str) -> None:
        """Let go of a file (so it can be deleted/overwritten on Windows)."""
        if self.current and Path(self.current) == Path(path):
            self.mp.stop()
            self.mp.setSource(QUrl())
            self.current = ""

    def _on_state(self, st) -> None:
        if st == QMediaPlayer.PlaybackState.StoppedState:
            self.state_changed.emit("")
        elif st == QMediaPlayer.PlaybackState.PlayingState:
            self.state_changed.emit(self.current)
