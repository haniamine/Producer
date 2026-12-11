"""Qwen3-TTS 1.7B adapter.

Verified against the official repo README (github.com/QwenLM/Qwen3-TTS), the qwen-tts 0.1.1
package source, and the Hugging Face repos' config.json / generation_config.json:
  * three 1.7B checkpoints: CustomVoice (9 preset speakers + instruction), VoiceDesign
    (voice from a text description) and Base (voice cloning from reference audio);
  * each checkpoint repo already contains its speech tokenizer (speech_tokenizer/), so the
    separate Qwen3-TTS-Tokenizer-12Hz repo is not needed for generation;
  * generation kwargs exposed by qwen-tts: do_sample, top_k, top_p, temperature,
    repetition_penalty, subtalker_* and max_new_tokens (defaults from generation_config.json);
  * there is NO speed or seed argument: speed is requested through the instruction text,
    and the seed is applied by our worker via torch.manual_seed before each generation;
  * output is 24 kHz mono (speech tokenizer output_sample_rate = 24000);
  * the model classes declare _supports_sdpa, so attn_implementation="sdpa" is used on Windows
    (flash-attn is optional and not required).
Preset speakers are NOT hard-coded: the worker reads them from the installed CustomVoice
checkpoint (config.json talker_config.spk_id, the same source get_supported_speakers() uses).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from app.adapters.base import (
    Capabilities, InstallStep, ModelAdapter, ParamSpec, WeightSpec,
)
from app.paths import ENGINE_SCRIPTS_DIR

TORCH_INDEX = "https://download.pytorch.org/whl/cu128"   # CUDA 12.8 wheels, supports RTX 30xx (sm_86)
TORCH_PKGS = ["torch==2.9.1", "torchaudio==2.9.1"]         # contemporary with qwen-tts 0.1.1 / transformers 4.57.3
QWEN_PKGS = ["qwen-tts==0.1.1", "hf_xet"]  # hf_xet: parallel chunked downloads from the HF Hub

# Short descriptions from the README speaker table (used as hints only; the list itself
# comes from the installed model).
SPEAKER_NOTES = {
    "vivian": "Bright, slightly edgy young female voice. Native: Chinese.",
    "serena": "Warm, gentle young female voice. Native: Chinese.",
    "uncle_fu": "Seasoned male voice with a low, mellow timbre. Native: Chinese.",
    "dylan": "Youthful Beijing male voice. Native: Chinese (Beijing dialect).",
    "eric": "Lively Chengdu male voice, slightly husky. Native: Chinese (Sichuan dialect).",
    "ryan": "Dynamic male voice with strong rhythmic drive. Native: English.",
    "aiden": "Sunny American male voice with a clear midrange. Native: English.",
    "ono_anna": "Playful Japanese female voice, light and nimble. Native: Japanese.",
    "sohee": "Warm Korean female voice with rich emotion. Native: Korean.",
}

# From the CustomVoice/Base config.json (codec_language_id, dialect entries excluded) plus "auto".
LANGUAGES = ["Auto", "English", "Chinese", "French", "German", "Italian", "Japanese", "Korean",
             "Portuguese", "Russian", "Spanish"]

VARIANT_FOLDERS = {
    "custom_voice": "Qwen3-TTS-12Hz-1.7B-CustomVoice",
    "voice_design": "Qwen3-TTS-12Hz-1.7B-VoiceDesign",
    "base": "Qwen3-TTS-12Hz-1.7B-Base",
}


class Qwen3TTSAdapter(ModelAdapter):
    id = "qwen3-tts-1.7b"
    display_name = "Qwen3-TTS 1.7B"
    short_description = "9 preset voices, voice design from text, 3-second voice cloning, 10 languages."
    description = (
        "Open TTS model family from the Qwen team. Installs three 1.7B checkpoints: "
        "CustomVoice (9 preset speakers with tone/emotion instructions), VoiceDesign (create a voice "
        "from a text description) and Base (clone a voice from a short reference clip). "
        "Languages: Chinese, English, Japanese, Korean, German, French, Russian, Portuguese, Spanish, Italian."
    )
    license = "Apache-2.0"
    license_url = "https://huggingface.co/Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice"
    homepage = "https://github.com/QwenLM/Qwen3-TTS"
    vram_note = "≈ 6 GB (one checkpoint loaded at a time, bf16)"
    engine_note = "PyTorch 2.9.1 + CUDA 12.8, qwen-tts 0.1.1, SDPA attention"
    capabilities = Capabilities(preset_voices=True, voice_design=True, voice_cloning=True, instruction=True)
    native_sample_rate = 24000
    supports_batching = True  # generate_* accept lists (README "batch inference"); one checkpoint per batch

    def worker_script(self) -> Path:
        return ENGINE_SCRIPTS_DIR / "qwen3_tts" / "worker.py"

    # ------------------------------------------------------------- install
    def weights(self) -> list[WeightSpec]:
        # sizes: sum of repo files reported by the Hugging Face API (2026-12-08)
        return [
            WeightSpec("Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice", VARIANT_FOLDERS["custom_voice"],
                       "CustomVoice 1.7B (preset voices)", 4_520_218_951),
            WeightSpec("Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign", VARIANT_FOLDERS["voice_design"],
                       "VoiceDesign 1.7B (voice from description)", 4_520_163_832),
            WeightSpec("Qwen/Qwen3-TTS-12Hz-1.7B-Base", VARIANT_FOLDERS["base"],
                       "Base 1.7B (voice cloning)", 4_544_229_700),
        ]

    def install_steps(self) -> list[InstallStep]:
        steps = [
            InstallStep("venv", "Create isolated Python 3.12 environment", "venv", 0.5),
            InstallStep("torch", "Install PyTorch 2.9.1 (CUDA 12.8)", "pip", 4.0,
                        {"packages": TORCH_PKGS, "index_url": TORCH_INDEX}),
            InstallStep("qwen", "Install qwen-tts 0.1.1 and dependencies", "pip", 2.0,
                        {"packages": QWEN_PKGS}),
            InstallStep("check_runtime", "Check PyTorch, CUDA and qwen-tts", "check", 0.3,
                        {"check": "runtime", "imports": ["qwen_tts"],
                         "dist": ["qwen-tts", "transformers", "torch", "torchaudio", "huggingface_hub"]}),
        ]
        for w in self.weights():
            steps.append(InstallStep(f"dl_{w.folder}", f"Download {w.label}", "download", 4.0,
                                     {"repo_id": w.repo_id, "folder": w.folder, "size": w.size_bytes}))
        steps.append(InstallStep("check_files", "Verify downloaded weights", "check", 0.3, {"check": "files"}))
        return steps

    # ---------------------------------------------------------------- form
    def params(self) -> list[ParamSpec]:
        return [
            ParamSpec("language", "Language", "choice", "Auto",
                      options=[(lang, lang) for lang in LANGUAGES],
                      help="Auto detects the language per line. Setting it explicitly is more reliable."),
            ParamSpec("seed", "Seed", "seed", -1, min=-1, max=2_147_483_647,
                      help="-1 = random (the seed used is saved per file so it can be reproduced)."),
            ParamSpec("temperature", "Temperature", "float", 0.9, 0.1, 2.0, 0.05,
                      help="Higher = more varied delivery, lower = more stable."),
            ParamSpec("top_k", "Top-k", "int", 50, 1, 200, 1),
            ParamSpec("top_p", "Top-p", "float", 1.0, 0.05, 1.0, 0.05),
            ParamSpec("repetition_penalty", "Repetition penalty", "float", 1.05, 1.0, 2.0, 0.01, advanced=True),
            ParamSpec("max_new_tokens", "Max codec tokens", "int", 8192, 256, 8192, 256, decimals=0,
                      help="Upper bound on output length (12.5 tokens ≈ 1 s of audio).", advanced=True),
            ParamSpec("subtalker_temperature", "Sub-talker temperature", "float", 0.9, 0.1, 2.0, 0.05, advanced=True),
            ParamSpec("subtalker_top_k", "Sub-talker top-k", "int", 50, 1, 200, 1, advanced=True),
            ParamSpec("subtalker_top_p", "Sub-talker top-p", "float", 1.0, 0.05, 1.0, 0.05, advanced=True),
        ]

    def voice_description(self, preset_id: str) -> str:
        return SPEAKER_NOTES.get(preset_id.lower(), "")

    def preset_label(self, preset_id: str) -> str:
        return "_".join(p[:1].upper() + p[1:] for p in preset_id.split("_"))

    def model_path(self, models_dir: Path, variant: str) -> Path:
        return models_dir / VARIANT_FOLDERS[variant]

    def test_text(self) -> str:
        return "Hello! This is a short test of TTS Studio, running locally on your graphics card."

    def test_speakers(self) -> list[str]:
        # preferred for the English test sentence (README: native English speakers); falls back to the first one
        return ["ryan", "aiden"]

    # ---------------------------------------------------------- requests
    def build_generate(self, *, text: str, voice_key: str, instruction: str, params: dict[str, Any],
                       voice_record: Any, models_dir: Path, output_path: Path, out_format: str,
                       sample_rate: str, device: str, dtype: str) -> dict[str, Any]:
        kind, _, ref = voice_key.partition(":")
        gen = {k: params[k] for k in ("temperature", "top_k", "top_p", "repetition_penalty", "max_new_tokens",
                                      "subtalker_temperature", "subtalker_top_k", "subtalker_top_p")
               if k in params and params[k] is not None}
        payload: dict[str, Any] = {
            "text": text,
            "language": params.get("language") or "Auto",
            "seed": int(params.get("seed", -1)),
            "gen": gen,
            "device": device,
            "dtype": dtype,
            "output_path": str(output_path),
            "format": out_format,
            "sample_rate": None if sample_rate == "native" else int(sample_rate),
        }
        if kind == "preset":
            payload.update(variant="custom_voice", speaker=ref, instruct=instruction or "")
        elif kind == "design":
            if voice_record is None:
                raise ValueError("The designed voice used by this item no longer exists.")
            desc = voice_record.description.strip()
            if instruction:
                desc = f"{desc.rstrip('.')}. {instruction}"
            payload.update(variant="voice_design", instruct=desc)
        elif kind == "clone":
            if voice_record is None:
                raise ValueError("The cloned voice used by this item no longer exists.")
            if not voice_record.ref_audio or not Path(voice_record.ref_audio).exists():
                raise ValueError(f"Reference audio for voice '{voice_record.name}' is missing: {voice_record.ref_audio}")
            payload.update(variant="base", ref_audio=voice_record.ref_audio, ref_text=voice_record.ref_text or "",
                           x_vector_only=bool(voice_record.x_vector_only))
        else:
            raise ValueError(f"Unknown voice type: {voice_key}")
        payload["model_path"] = str(self.model_path(models_dir, payload["variant"]))
        return payload
