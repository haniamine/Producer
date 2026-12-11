"""ModelAdapter: everything the GUI needs to know about one TTS model.

The GUI never imports torch. An adapter describes the model (metadata, capabilities,
parameter schema, install steps, weights) and translates a queued item into a JSON
request for the model's worker process, which runs inside the model's own venv.
Adding a model = adding an adapter + a worker script; the Create form builds itself
from `capabilities` and `params()`.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.paths import ENGINES_DIR


@dataclass(frozen=True)
class Capabilities:
    preset_voices: bool = False      # built-in speakers listed by the model
    voice_design: bool = False       # create a voice from a text description
    voice_cloning: bool = False      # clone a voice from a reference clip
    instruction: bool = False        # free-text tone / emotion instruction


@dataclass
class ParamSpec:
    key: str
    label: str
    type: str                        # float | int | choice | bool | seed
    default: Any
    min: float | None = None
    max: float | None = None
    step: float | None = None
    decimals: int = 2
    options: list[tuple[str, str]] = field(default_factory=list)  # (value, label) for choice
    help: str = ""
    advanced: bool = False


@dataclass
class WeightSpec:
    repo_id: str          # Hugging Face repo id
    folder: str           # folder name under the models directory
    label: str
    size_bytes: int       # total size of the repo files (from the HF API at design time)


@dataclass
class InstallStep:
    key: str
    label: str
    kind: str             # venv | pip | download | check
    weight: float = 1.0   # share of the overall progress bar
    args: dict[str, Any] = field(default_factory=dict)


@dataclass
class VoiceOption:
    key: str              # preset:<id> | design:<db id> | clone:<db id>
    label: str
    kind: str             # preset | design | clone
    description: str = ""
    supports_instruction: bool = True


class ModelAdapter(ABC):
    id: str = ""
    display_name: str = ""
    short_description: str = ""
    description: str = ""
    license: str = ""
    license_url: str = ""
    homepage: str = ""
    vram_note: str = ""
    engine_note: str = ""
    capabilities: Capabilities = Capabilities()
    native_sample_rate: int | None = None
    python_version: str = "3.12"

    # ------------------------------------------------------------ locations
    def engine_dir(self) -> Path:
        return ENGINES_DIR / self.id

    def venv_dir(self) -> Path:
        return self.engine_dir() / "venv"

    def venv_python(self) -> Path:
        return self.venv_dir() / "Scripts" / "python.exe"

    @abstractmethod
    def worker_script(self) -> Path: ...

    # ------------------------------------------------------------- install
    @abstractmethod
    def weights(self) -> list[WeightSpec]: ...

    @abstractmethod
    def install_steps(self) -> list[InstallStep]: ...

    def verify_steps(self) -> list[InstallStep]:
        return [s for s in self.install_steps() if s.kind == "check"]

    def weights_size_bytes(self) -> int:
        return sum(w.size_bytes for w in self.weights())

    # ---------------------------------------------------------------- form
    @abstractmethod
    def params(self) -> list[ParamSpec]: ...

    def default_params(self) -> dict[str, Any]:
        return {p.key: p.default for p in self.params()}

    def voice_description(self, preset_id: str) -> str:
        return ""

    def preset_label(self, preset_id: str) -> str:
        return preset_id

    # ---------------------------------------------------------- requests
    @abstractmethod
    def build_generate(self, *, text: str, voice_key: str, instruction: str, params: dict[str, Any],
                       voice_record: Any, models_dir: Path, output_path: Path, out_format: str,
                       sample_rate: str, device: str, dtype: str) -> dict[str, Any]:
        """Return the JSON payload for the worker's `generate` command."""

    # ------------------------------------------------------------ batching
    supports_batching: bool = False
    BATCH_ITEM_KEYS = ("text", "speaker", "instruct", "ref_audio", "ref_text", "x_vector_only", "language",
                       "output_path")

    def batch_group(self, voice_key: str) -> str:
        """Items can share one batched worker call only if they have the same group (e.g. checkpoint)."""
        return voice_key.partition(":")[0]

    def merge_batch(self, payloads: list[dict[str, Any]]) -> dict[str, Any]:
        """Combine per-item generate payloads (same job, same group) into one batched request."""
        shared = {k: v for k, v in payloads[0].items() if k not in self.BATCH_ITEM_KEYS}
        shared["items"] = [{k: p[k] for k in self.BATCH_ITEM_KEYS if k in p} for p in payloads]
        return shared

    @abstractmethod
    def test_text(self) -> str: ...

    def test_speakers(self) -> list[str]:
        return []

    def model_path(self, models_dir: Path, variant: str) -> Path:
        return models_dir
