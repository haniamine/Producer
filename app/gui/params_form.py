"""Parameters card built from a model adapter's ParamSpec schema (shared by the Create and JSON batch tabs)."""
from __future__ import annotations

import random
from typing import Any

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QHBoxLayout, QSpinBox, QWidget

from app.adapters.base import ModelAdapter, ParamSpec
from app.gui.widgets import Card, IconButton, button, hbox, label


class ParamsCard(Card):
    changed = Signal()

    def __init__(self):
        super().__init__()
        self.adapter: ModelAdapter | None = None
        self.widgets: dict[str, QWidget] = {}
        self.lay.addLayout(hbox(label("Parameters", "SectionTitle"), None,
                                button("Reset", "ghost", "refresh", on_click=lambda: self.reset())))
        self.pform = QFormLayout()
        self.pform.setHorizontalSpacing(18)
        self.pform.setVerticalSpacing(8)
        self.lay.addLayout(self.pform)
        self.adv_toggle = button("Show advanced", "ghost", "chevron_down", on_click=lambda: self.toggle_advanced())
        self.lay.addLayout(hbox(self.adv_toggle, None))
        self.adv_box = QWidget()
        self.aform = QFormLayout(self.adv_box)
        self.aform.setContentsMargins(0, 0, 0, 0)
        self.aform.setHorizontalSpacing(18)
        self.aform.setVerticalSpacing(8)
        self.adv_box.setVisible(False)
        self.lay.addWidget(self.adv_box)

    def build(self, adapter: ModelAdapter, languages: list[str] | None, values: dict | None = None) -> None:
        self.adapter = adapter
        for form in (self.pform, self.aform):
            while form.rowCount():
                form.removeRow(0)
        self.widgets.clear()
        for p in adapter.params():
            w = self._widget(p, languages)
            self.widgets[p.key] = w
            lbl = label(p.label)
            if p.help:
                lbl.setToolTip(p.help)
                w.setToolTip(p.help)
            (self.aform if p.advanced else self.pform).addRow(lbl, w)
        self.adv_toggle.setVisible(any(p.advanced for p in adapter.params()))
        if values:
            self.set_values(values)

    def _widget(self, p: ParamSpec, langs: list[str] | None) -> QWidget:
        if p.type == "choice":
            c = QComboBox()
            opts = p.options
            if p.key == "language" and langs:
                opts = [(("Auto" if v == "auto" else v.capitalize()), ("Auto" if v == "auto" else v.capitalize()))
                        for v in langs]
            for v, text in opts:
                c.addItem(text, v)
            i = c.findData(p.default)
            c.setCurrentIndex(max(0, i))
            c.currentIndexChanged.connect(lambda _i: self.changed.emit())
            return c
        if p.type == "float":
            s = QDoubleSpinBox()
            s.setRange(p.min or 0.0, p.max or 1.0)
            s.setSingleStep(p.step or 0.05)
            s.setDecimals(p.decimals)
            s.setValue(p.default)
            s.setMaximumWidth(140)
            s.valueChanged.connect(lambda _v: self.changed.emit())
            return s
        if p.type in ("int", "seed"):
            s = QSpinBox()
            s.setRange(int(p.min if p.min is not None else 0), int(p.max if p.max is not None else 10 ** 9))
            s.setSingleStep(int(p.step or 1))
            s.setValue(int(p.default))
            s.setMaximumWidth(140)
            s.valueChanged.connect(lambda _v: self.changed.emit())
            if p.type == "seed":
                s.setSpecialValueText("Random")
                wrap = QWidget()
                h = QHBoxLayout(wrap)
                h.setContentsMargins(0, 0, 0, 0)
                h.setSpacing(6)
                h.addWidget(s)
                h.addWidget(IconButton("refresh", "Pick a random fixed seed", 14, "muted",
                                       on_click=lambda: s.setValue(random.randint(0, 2 ** 31 - 1))))
                h.addWidget(button("Random", "ghost", on_click=lambda: s.setValue(-1)))
                h.addStretch(1)
                wrap.spin = s  # type: ignore[attr-defined]
                return wrap
            return s
        if p.type == "bool":
            cb = QCheckBox()
            cb.setChecked(bool(p.default))
            cb.toggled.connect(lambda _c: self.changed.emit())
            return cb
        raise ValueError(p.type)

    def values(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key, w in self.widgets.items():
            w = getattr(w, "spin", w)
            if isinstance(w, QComboBox):
                out[key] = w.currentData()
            elif isinstance(w, (QSpinBox, QDoubleSpinBox)):
                out[key] = w.value()
            elif isinstance(w, QCheckBox):
                out[key] = w.isChecked()
        return out

    def set_values(self, values: dict) -> None:
        for key, v in values.items():
            w = self.widgets.get(key)
            if w is None:
                continue
            w = getattr(w, "spin", w)
            try:
                if isinstance(w, QComboBox):
                    i = w.findData(v)
                    if i >= 0:
                        w.setCurrentIndex(i)
                elif isinstance(w, QSpinBox):
                    w.setValue(int(v))
                elif isinstance(w, QDoubleSpinBox):
                    w.setValue(float(v))
                elif isinstance(w, QCheckBox):
                    w.setChecked(bool(v))
            except (TypeError, ValueError):
                continue  # a saved value of the wrong type: keep the default

    def reset(self) -> None:
        if self.adapter:
            self.set_values(self.adapter.default_params())

    def advanced_visible(self) -> bool:
        return self.adv_toggle.text() == "Hide advanced"

    def toggle_advanced(self, visible: bool | None = None) -> None:
        vis = (self.adv_toggle.text() == "Show advanced") if visible is None else bool(visible)
        self.adv_box.setVisible(vis)
        self.adv_toggle.setText("Hide advanced" if vis else "Show advanced")
        self.adv_toggle.set_icon_name("chevron_up" if vis else "chevron_down")
