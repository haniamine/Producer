"""All available model adapters. Add new models here."""
from __future__ import annotations

from app.adapters.base import ModelAdapter
from app.adapters.qwen3_tts import Qwen3TTSAdapter

ADAPTERS: dict[str, ModelAdapter] = {a.id: a for a in (Qwen3TTSAdapter(),)}


def get(model_id: str) -> ModelAdapter:
    return ADAPTERS[model_id]


def all_adapters() -> list[ModelAdapter]:
    return list(ADAPTERS.values())
