"""Edit one item's generation settings (text, voice, tone, model parameters, seed) before generating it again.

Shared by the Queue tab (edits the queued / generated item) and the JSON batch tab (edits the list item only,
never the JSON). The caller decides what the buttons do; the dialog only collects the values.
"""
from __future__ import annotations

from typing import Any

from PySide6.QtWidgets import QComboBox, QDialog, QFormLayout, QLineEdit, QPlainTextEdit, QVBoxLayout

from app.adapters.base import ModelAdapter
from app.gui.params_form import ParamsCard
from app.gui.widgets import button, hbox, label


def seed_key(adapter: ModelAdapter) -> str | None:
    return next((p.key for p in adapter.params() if p.type == "seed"), None)


class ItemEditDialog(QDialog):
    def __init__(self, ctx, adapter: ModelAdapter, *, title: str, subtitle: str, text: str, voice_key: str,
                 voice_label: str, instruction: str, params: dict[str, Any], seed: int | None,
                 buttons: list[tuple[str, str, str | None]], instruction_placeholder: str = "", parent=None):
        """buttons: (key, label, kind) from left to right; the clicked key is in self.choice after exec()."""
        super().__init__(parent)
        self.adapter = adapter
        self.choice: str | None = None
        self.setWindowTitle(title)
        self.setMinimumWidth(620)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 18)
        lay.setSpacing(12)
        lay.addWidget(label(title, "SectionTitle"))
        lay.addWidget(label(subtitle, "Hint", wrap=True, selectable=True))

        form = QFormLayout()
        form.setVerticalSpacing(10)
        form.setHorizontalSpacing(16)
        self.text = QPlainTextEdit(text)
        self.text.setMinimumHeight(110)
        form.addRow(label("Text"), self.text)

        self.voice = QComboBox()
        for o in ctx.voice_options(adapter):
            self.voice.addItem(o.label, o.key)
        if voice_key and self.voice.findData(voice_key) < 0:
            self.voice.addItem(voice_label or voice_key, voice_key)  # voice not listed (deleted / not loaded yet)
        if not voice_key:
            self.voice.insertItem(0, "(choose a voice)", "")
        self.voice.setCurrentIndex(max(0, self.voice.findData(voice_key)))
        form.addRow(label("Voice"), self.voice)

        self.instruction = QLineEdit(instruction)
        self.instruction.setPlaceholderText(instruction_placeholder or 'e.g. "Calm, low, medium-slow pace."')
        if adapter.capabilities.instruction:
            form.addRow(label("Tone / emotion"), self.instruction)
        lay.addLayout(form)

        self.pcard = ParamsCard()
        langs = (ctx.cached_presets(adapter.id) or {}).get("languages")
        values = dict(params)
        sk = seed_key(adapter)
        if sk and seed is not None:
            values[sk] = seed
        self.pcard.build(adapter, langs, values)
        lay.addWidget(self.pcard)
        if sk:
            lay.addWidget(label("The seed shown is the one the current audio was made with: keep it for a take "
                                "close to the current one, or pick Random for a different take.", "Hint", wrap=True))

        self.error = label("", "Hint", wrap=True)
        lay.addWidget(self.error)
        row = [None, button("Cancel", "ghost", on_click=self.reject)]
        for key, text_, kind in buttons:
            row.append(button(text_, kind, on_click=lambda _=False, k=key: self._done(k)))
        lay.addLayout(hbox(*row))
        self.text.setFocus()

    def _done(self, key: str) -> None:
        if not self.text.toPlainText().strip():
            self.error.setText("⚠ The text is empty.")
            return
        if not self.voice.currentData():
            self.error.setText("⚠ Choose a voice.")
            return
        self.choice = key
        self.accept()

    def values(self) -> dict[str, Any]:
        """text, voice_key, voice_label, instruction, params (without the seed), seed."""
        params = self.pcard.values()
        sk = seed_key(self.adapter)
        seed = params.pop(sk) if sk and sk in params else None
        return {"text": self.text.toPlainText().strip(), "voice_key": self.voice.currentData(),
                "voice_label": self.voice.currentText(), "instruction": self.instruction.text().strip(),
                "params": params, "seed": seed}
