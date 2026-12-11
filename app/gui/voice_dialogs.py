"""Dialogs to create custom voices: voice design (from a description) and voice cloning."""
from __future__ import annotations

import shutil
import uuid
from pathlib import Path
from types import SimpleNamespace

from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QLineEdit, QPlainTextEdit, QVBoxLayout,
)

from app.adapters import registry
from app.gui.widgets import button, hbox, label, show_error
from app.paths import VOICES_DIR

AUDIO_FILTER = "Audio files (*.wav *.flac *.mp3 *.ogg *.m4a);;All files (*)"


def _languages(ctx, model_id: str) -> list[str]:
    cache = ctx.cached_presets(model_id) or {}
    langs = cache.get("languages") or []
    if langs:
        return [lang.capitalize() if lang != "auto" else "Auto" for lang in langs]
    a = registry.get(model_id)
    for p in a.params():
        if p.key == "language":
            return [v for v, _ in p.options]
    return ["Auto"]


class _Base(QDialog):
    def __init__(self, ctx, model_id: str, title: str, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.model_id = model_id
        self.setWindowTitle(title)
        self.setMinimumWidth(560)
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(22, 20, 22, 18)
        self.lay.setSpacing(12)
        self.lay.addWidget(label(title, "SectionTitle"))
        self.form = QFormLayout()
        self.form.setVerticalSpacing(10)
        self.form.setHorizontalSpacing(16)
        self.lay.addLayout(self.form)
        self.status = label("", "Hint", wrap=True, selectable=True)
        self.sample_path: Path | None = None
        self._rid = None

    def _lang_combo(self) -> QComboBox:
        c = QComboBox()
        for lang in _languages(self.ctx, self.model_id):
            c.addItem(lang, lang)
        i = c.findData("English")
        c.setCurrentIndex(i if i >= 0 else 0)
        return c

    def _gen_done(self, ok: bool, info: dict) -> None:
        self.gen_btn.setEnabled(True)
        self.gen_btn.setText(self._gen_label)
        self._rid = None
        if ok:
            self.sample_path = Path(info["output_path"])
            self.status.setText(f"✓ Sample ready: {info['duration']:.1f} s generated in {info['gen_seconds']:.1f} s"
                                f"{' (+' + format(info['load_seconds'], '.0f') + ' s model load)' if info.get('load_seconds') else ''}. "
                                f"Seed {info.get('seed')}.")
            self.ctx.player.play(str(self.sample_path))
            self._on_sample()
        else:
            self.status.setText("✗ " + info.get("message", "failed").split("\n")[0])
            if info.get("code") != "cancelled":
                show_error(self, info.get("title", "Generation failed"), info.get("message", ""), info.get("details"))

    def _on_sample(self) -> None:
        pass

    def _progress(self, msg: dict) -> None:
        if msg.get("stage") == "loading":
            self.status.setText("Loading model… (first time can take up to a minute)")
        elif msg.get("stage") == "generating":
            self.status.setText(f"Generating… {msg.get('audio_seconds', 0):.1f} s of audio")

    def reject(self) -> None:
        if self._rid:
            eng, rid = self._rid
            eng.cancel(rid)
        super().reject()


class VoiceDesignDialog(_Base):
    """Describe a voice in words -> generate a sample with the VoiceDesign checkpoint -> save it."""

    def __init__(self, ctx, model_id: str, parent=None):
        super().__init__(ctx, model_id, "Design a new voice", parent)
        self.lay.insertWidget(1, label("Describe the voice (gender, age, pitch, timbre, accent, personality). "
                                       "Files generated with a designed voice are re-designed from this description "
                                       "each time, so the timbre can vary slightly between files. For a fixed timbre, "
                                       "also save a locked copy (a clone of the sample).", "Muted", wrap=True))
        self.name = QLineEdit()
        self.name.setPlaceholderText("e.g. Old storyteller")
        self.desc = QPlainTextEdit()
        self.desc.setPlaceholderText("e.g. A warm, gravelly male voice in his seventies, slow and kind, "
                                     "like a grandfather telling a bedtime story.")
        self.desc.setFixedHeight(90)
        self.sample_text = QLineEdit("Once upon a time, in a quiet village by the sea, there lived an old clockmaker.")
        self.lang = self._lang_combo()
        self.form.addRow("Name", self.name)
        self.form.addRow("Description", self.desc)
        self.form.addRow("Sample text", self.sample_text)
        self.form.addRow("Language", self.lang)
        self._gen_label = "Generate sample"
        self.gen_btn = button(self._gen_label, icon_name="sparkle", on_click=self._generate)
        self.lock = QCheckBox("Also save a locked copy (clone of this sample: same timbre in every file, "
                              "but no tone instructions)")
        self.lock.setEnabled(False)
        self.lay.addLayout(hbox(self.gen_btn, None))
        self.lay.addWidget(self.status)
        self.lay.addWidget(self.lock)
        self.save_btn = button("Save voice", "primary", "check", on_click=self._save)
        self.lay.addLayout(hbox(None, button("Cancel", on_click=self.reject), self.save_btn))

    def _generate(self) -> None:
        desc = self.desc.toPlainText().strip()
        if not desc:
            self.status.setText("Write a description first.")
            return
        self.gen_btn.setEnabled(False)
        self.gen_btn.setText("Generating…")
        self.status.setText("Starting engine…")
        tmp = VOICES_DIR / f"design-sample-{uuid.uuid4().hex[:8]}.{self.ctx.settings.get('output_format')}"
        self._rid = self.ctx.generate_sample(
            self.model_id, text=self.sample_text.text().strip() or "Hello there.", voice_key="design:new",
            voice_record=SimpleNamespace(description=desc, name="new"),
            params={"language": self.lang.currentData()}, output=tmp, done=self._gen_done, on_progress=self._progress)

    def _on_sample(self) -> None:
        self.lock.setEnabled(True)

    def _save(self) -> None:
        name = self.name.text().strip()
        desc = self.desc.toPlainText().strip()
        if not name or not desc:
            self.status.setText("A name and a description are required.")
            return
        sample = str(self.sample_path) if self.sample_path else None
        self.ctx.db.add_voice(self.model_id, "design", name, description=desc, ref_audio=sample,
                              ref_text=self.sample_text.text().strip(), language=self.lang.currentData())
        if self.lock.isChecked() and self.sample_path:
            dst = VOICES_DIR / f"clone-{uuid.uuid4().hex[:10]}{self.sample_path.suffix}"
            shutil.copy2(self.sample_path, dst)
            self.ctx.db.add_voice(self.model_id, "clone", f"{name} (locked)", description=f"Locked from design: {desc}",
                                  ref_audio=str(dst), ref_text=self.sample_text.text().strip(),
                                  language=self.lang.currentData())
        self.accept()


class VoiceCloneDialog(_Base):
    """Pick a reference clip (+ transcript) -> optional test with the Base checkpoint -> save."""

    def __init__(self, ctx, model_id: str, parent=None):
        super().__init__(ctx, model_id, "Clone a voice", parent)
        self.lay.insertWidget(1, label("Use a clean clip of a few seconds (3-20 s, one speaker, no music). "
                                       "Only clone voices you have the right to use.", "Muted", wrap=True))
        self.name = QLineEdit()
        self.name.setPlaceholderText("e.g. My narration voice")
        self.ref = QLineEdit()
        self.ref.setPlaceholderText("Reference audio file")
        browse = button("Browse…", on_click=self._browse)
        play = button("", "ghost", "play", on_click=lambda: self.ref.text() and self.ctx.player.play(self.ref.text()),
                      tooltip="Play the reference clip")
        self.transcript = QPlainTextEdit()
        self.transcript.setPlaceholderText("Exact transcript of the reference clip (required unless x-vector only)")
        self.transcript.setFixedHeight(70)
        self.xvec = QCheckBox("x-vector only (no transcript needed, lower quality)")
        self.lang = self._lang_combo()
        self.test_text = QLineEdit("This is a quick test of my cloned voice.")
        self.form.addRow("Name", self.name)
        self.form.addRow("Reference", hbox(self.ref, browse, play, stretch_at=0))
        self.form.addRow("Transcript", self.transcript)
        self.form.addRow("", self.xvec)
        self.form.addRow("Language", self.lang)
        self.form.addRow("Test text", self.test_text)
        self._gen_label = "Test clone"
        self.gen_btn = button(self._gen_label, icon_name="play", on_click=self._generate)
        self.lay.addLayout(hbox(self.gen_btn, None))
        self.lay.addWidget(self.status)
        self.save_btn = button("Save voice", "primary", "check", on_click=self._save)
        self.lay.addLayout(hbox(None, button("Cancel", on_click=self.reject), self.save_btn))

    def _browse(self) -> None:
        f, _ = QFileDialog.getOpenFileName(self, "Reference audio", "", AUDIO_FILTER)
        if f:
            self.ref.setText(f)
            if not self.name.text():
                self.name.setText(Path(f).stem[:40])

    def _validate(self) -> str | None:
        if not self.ref.text().strip() or not Path(self.ref.text().strip()).is_file():
            return "Choose an existing reference audio file."
        if not self.xvec.isChecked() and not self.transcript.toPlainText().strip():
            return "Enter the transcript of the reference clip, or enable x-vector only."
        return None

    def _record(self, ref_audio: str) -> SimpleNamespace:
        return SimpleNamespace(name=self.name.text().strip() or "clone", ref_audio=ref_audio,
                               ref_text=self.transcript.toPlainText().strip(), x_vector_only=self.xvec.isChecked())

    def _generate(self) -> None:
        err = self._validate()
        if err:
            self.status.setText(err)
            return
        self.gen_btn.setEnabled(False)
        self.gen_btn.setText("Generating…")
        self.status.setText("Starting engine…")
        out = VOICES_DIR / f"clone-test-{uuid.uuid4().hex[:8]}.{self.ctx.settings.get('output_format')}"
        self._rid = self.ctx.generate_sample(
            self.model_id, text=self.test_text.text().strip() or "Hello.", voice_key="clone:new",
            voice_record=self._record(self.ref.text().strip()), params={"language": self.lang.currentData()},
            output=out, done=self._gen_done, on_progress=self._progress)

    def _save(self) -> None:
        err = self._validate()
        name = self.name.text().strip()
        if err or not name:
            self.status.setText(err or "A name is required.")
            return
        src = Path(self.ref.text().strip())
        dst = VOICES_DIR / f"clone-{uuid.uuid4().hex[:10]}{src.suffix.lower()}"
        shutil.copy2(src, dst)  # keep our own copy: the original may move
        self.ctx.db.add_voice(self.model_id, "clone", name, description=f"Cloned from {src.name}",
                              ref_audio=str(dst), ref_text=self.transcript.toPlainText().strip(),
                              x_vector_only=self.xvec.isChecked(), language=self.lang.currentData())
        self.accept()
