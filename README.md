# TTS Studio

A local desktop app (Windows, PySide6) that installs open-source text-to-speech models from its
Settings tab and batch-generates audio files with them. Nothing leaves your machine except the
model/package downloads.

Supported model today: **Qwen3-TTS 1.7B** (Apache-2.0, [QwenLM/Qwen3-TTS](https://github.com/QwenLM/Qwen3-TTS)):

| Checkpoint (Hugging Face) | Used for |
|---|---|
| `Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice` | 9 preset speakers + tone/emotion instruction |
| `Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign` | create a voice from a text description |
| `Qwen/Qwen3-TTS-12Hz-1.7B-Base` | clone a voice from a short reference clip (+ transcript) |

## Quick start

1. Double-click **`run.bat`**. The first run creates `.venv` with Python 3.12 and installs PySide6 + uv.
   (`run.bat --console` keeps a console window open with the logs.)
2. **Settings → Qwen3-TTS 1.7B → Install.** Creates the engine environment, installs PyTorch 2.9.1 (CUDA 12.8)
   and qwen-tts 0.1.1, then downloads the three checkpoints (13.6 GB). The download resumes if interrupted.
3. **Test voice** generates and plays one short sample.
4. **Create**: type or import text, pick voices, then **Add to queue**. **Queue** shows progress and files.
5. **JSON batch**: paste or open a JSON list (one object per audio file), click **Show list**, then queue the
   ticked items or the whole list.

Requirements: Windows 10/11 x64, Python 3.12 (`py -3.12`), an NVIDIA GPU with a recent driver (CUDA 12.8 wheels;
an RTX 3060 12 GB is plenty). CPU mode works but is very slow.

## Open and build (VS Code tasks)

Open the `spee-nook` folder in VS Code. **Terminal > Run Task…** lists these tasks:

| Task | What it does |
|---|---|
| Open TTS Studio | `run.bat`: run from source (creates `.venv` on first run) |
| Open TTS Studio (console log) | same, with the log in the terminal |
| **Build TTS Studio (exe)** (Ctrl+Shift+B) | `build.bat`: unit tests + PyInstaller → `dist\TTS Studio\TTS Studio.exe` |
| Build TTS Studio (portable exe) | `build.bat --portable` |
| Open built exe | starts `dist\TTS Studio\TTS Studio.exe` |
| Run unit tests | `python -m unittest` |

F5 runs the app under the debugger (`.vscode/launch.json`, Python extension).

The build is one folder (about 180 MB, no console window) with `uv.exe` next to the exe. Torch and the models are
never bundled: they stay in the engine venv and are installed from Settings. A normal build writes
`tts-studio.root` next to the exe, pointing at this folder, so the exe uses the same data, queue, engines and
model weights as `run.bat` (only one of the two can be open at a time). A `--portable` build skips that file:
the exe keeps `data\`, `engines\`, `models\` and `output\` in its own folder, so the folder can be moved. To create
engines it uses the Windows `py` launcher's Python 3.12 if installed, otherwise uv downloads Python 3.12 into
`data\cache`.

## Features

- **Settings**: a card per model (description, license, disk size, VRAM, status), Install with live log and
  progress, Cancel, Uninstall (optionally deletes weights), Verify / repair, Test voice. Preferences: theme
  (dark/light/system), output folder, file naming pattern, WAV/FLAC, 24 kHz native or 48 kHz resampled,
  models folder, device (cuda/cpu), dtype (bf16/fp16/fp32), max concurrent jobs, batch size.
- **Audio clean-up** (Settings, on by default, applied to every file the queue generates): adds final
  punctuation when a text has none, softens the last 25 ms and adds silence after the last word (300 ms),
  matches every file's loudness (-20 LUFS, peaks under -1 dBFS), and measures pitch and endings. The Queue's
  **Check** column marks with ⚠ the files worth listening to: a cut-off last word, a tone higher or lower than
  the rest of the job, or a sentence that starts much higher than the previous one ends. Hover for details;
  Regenerate (new random seed) gives another take.
- **Create**: one big text area (1 line or 1 paragraph = 1 file) or a table with per-line voice /
  instruction / file name; import `.txt` or `.csv` (columns `text, voice, instruction, filename`).
  Multi-select voices (every line × every voice), ▶ preview per preset voice, voice design
  (save a named voice from a description, optional "locked" clone of its sample), voice cloning
  (reference clip + transcript, or x-vector only). Global tone instruction, overridable per line.
  Model parameters come from the adapter's schema. A live preview shows how many files will be produced.
- **JSON batch**: paste or open a `.json` list; **Show list** validates it and lists every item (index, scene,
  text, voice, batch, file name, live status). Tick items and **Queue selected**, or **Queue all**; right-click a
  row to queue / play / open its folder. Model, default voice, tone / emotion and parameters cards like Create.
  Item fields: `text` (required, alias `narration`), `voice` (a voice name or key), `output` (folder: absolute,
  or relative to the base folder), `batch`, `scene` (`3` or `"S03"`), `instruction` (overrides the tone card),
  `index` (defaults to the position in the list) and `seed`. A top-level object `{"defaults": {...}, "items": [...]}`
  is also accepted. Files are named `XXX_SYY_<first 10 chars>__<last 10 chars>.wav` (XXX = index, YY = scene,
  text without punctuation, spaces as `_`; a text of 20 characters or fewer is used whole), e.g.
  `001_S01_One_critic__asterpiece.wav`. One queue job per batch name and folder. Items already queued are
  skipped; overwriting existing files asks first. Queue > Edit on such a job points back to this tab.
- **Model box** (bottom of the sidebar): shows whether the model is Stopped, Starting, Loading model, Ready or
  Generating (colour dot, details in the tooltip) with a start / stop button. Start loads the checkpoint used
  last (preset voices by default) so the first generation doesn't wait for it; Stop shuts the engine down and
  frees the VRAM. Stopping while the queue has work pauses the queue first (running items go back to queued),
  otherwise the queue would restart the engine. Stopping (and closing the app while the model is loaded) shows a
  "Stopping the model" dialog with a progress bar that blocks the window until the engine has exited (a few
  seconds; an engine that doesn't exit is killed after 4 s, 2.5 s when closing), instead of freezing the window.
  Settings > **Preload the model when the app starts** does the Start automatically after launch (off by
  default). Without it, the first generation loads the model as before.
- **Drafts survive restarts**: the Create form (text or table, voices, tone, parameters, job name, an edit in
  progress) and the whole JSON batch tab (JSON, list, ticks, settings, which items were queued) are saved in the
  settings table (`draft:create`, `draft:json_batch`) shortly after each change and on close.
- **Queue**: jobs expand to their items (line × voice) with status, progress, audio duration, output and errors.
  Play, open file, open folder, cancel (stops the running generation cleanly), edit (reopens the job in
  Create; saving re-queues it), regenerate (same settings, optional new seeds), retry failed, delete
  (optionally with files), move up/down, pause/resume. The queue lives in SQLite: jobs that were running when
  the app closed come back as queued.
- Frameless window with a custom title bar. Native drag, Aero Snap, Win+Arrow, double-click maximise, resize from
  every edge, DWM shadow. Our own taskbar icon (AppUserModelID).

## Architecture

```
app/
  main.py               entry point (AppUserModelID, logging, single-instance lock, theme, window)
  context.py            services wiring (DB, settings, installs, engines, queue, player)
  core/                 no widgets: db.py (SQLite), settings.py, installer.py + install_service.py,
                        engine.py (worker client), queue_manager.py, jobs.py (split/CSV/naming/planning), player.py,
                        json_batch.py (JSON list parsing, XXX_SYY naming, output folders, job grouping),
                        model_service.py (model state for the sidebar, start / stop / preload)
  adapters/             ModelAdapter interface (base.py) + qwen3_tts.py + registry.py
  engines/common/       stdlib-only protocol + scripts that run inside engine venvs (download, runtime check)
  engines/qwen3_tts/    worker.py - the model process (torch lives only here)
  gui/                  frameless window, title bar, sidebar, themes/QSS, icons, pages (create, json_batch, queue,
                        settings), params_form.py (Parameters card shared by Create and JSON batch), model_status.py
                        (sidebar Model box), busy_dialog.py (blocking progress dialog), dialogs
assets/                 logo.svg, logo.ico (16-256 px), PNGs
engines/<model_id>/venv one isolated venv per model, created by the app
models/                 downloaded weights (configurable)
data/                   SQLite DB, logs (rotating), voices, previews, caches (uv/pip/HF/temp kept on this drive)
output/                 generated audio (configurable)
```

- **The GUI process never imports torch.** Each model has its own venv. Its worker (`engines/<model>/worker.py`)
  runs as a subprocess and talks JSON lines over stdin/stdout: `ping`, `info`, `list_voices`, `load`,
  `generate`, `unload`, `cancel`, `shutdown`. Replies are `ready`, `progress`, `result`, `error` (with an error code:
  `no_cuda`, `oom`, `download_failed`, `disk_full`, `missing_files`, ...). The model stays loaded between jobs.
  Only one checkpoint is kept in VRAM: switching between preset / designed / cloned voices reloads.
- **Batching**: the queue sends up to *batch size* (Settings, default 4) items of the same job in one
  `generate` call (qwen-tts accepts lists). Items are grouped only when they use the same checkpoint and the
  same seed setting. If a batch runs out of VRAM, the batch size is halved and the items are re-queued.
  Each item's "generation time" is the batch time split evenly. Seeds stay reproducible for the same batch
  composition, but the same seed can give a slightly different take in a batch of 4 than alone.
- **Cancel** is clean: qwen-tts doesn't forward extra kwargs to the talker, so the worker wraps
  `model.talker.generate` and adds a Hugging Face `StoppingCriteria`. That hook reports generated codec tokens
  (12.5 tokens = 1 s of audio) for progress and stops generation when a cancel arrives.
- **Adding a model** = a new `ModelAdapter` (metadata, capabilities, parameter schema, install steps,
  weights, `build_generate`) + a worker script, registered in `adapters/registry.py`. The Create form
  builds itself from `capabilities` and `params()`.

## Verified facts used for Qwen3-TTS (not guessed)

From the official README, the `qwen-tts` 0.1.1 source and the checkpoints' `config.json` / `generation_config.json`:

- API: `Qwen3TTSModel.from_pretrained(path, device_map, dtype, attn_implementation)`, `generate_custom_voice`,
  `generate_voice_design`, `create_voice_clone_prompt` + `generate_voice_clone`, all returning `(wavs, sr)`.
- Speakers are read from the installed checkpoint (`talker_config.spk_id`, the data behind
  `get_supported_speakers()`): aiden, dylan, eric, ono_anna, ryan, serena, sohee, uncle_fu, vivian.
  Languages: auto + Chinese, English, French, German, Italian, Japanese, Korean, Portuguese, Russian, Spanish.
- Generation parameters exposed: temperature, top_k, top_p, repetition_penalty, max_new_tokens and the
  sub-talker variants (defaults 0.9 / 50 / 1.0 / 1.05 / 8192). **There is no speed or seed argument.** Speed is
  asked for in the instruction text. The seed is applied by the worker with `torch.manual_seed` and saved per file.
- Output is 24 kHz (speech tokenizer `output_sample_rate`); "48 kHz" in Settings is a resample.
- The models declare SDPA support, so `attn_implementation="sdpa"` is used: flash-attn is not needed on Windows.
- Each checkpoint repo already contains `speech_tokenizer/`, so the separate tokenizer repo is not downloaded.

Harmless warnings in the install log: "flash-attn is not installed" (SDPA is used) and "SoX could not be found"
(only the 25 Hz tokenizer uses SoX, not these 12 Hz models).

## Measured performance (RTX 3060 12 GB, bf16, SDPA)

2 lines × 2 preset voices (Serena, Ryan), English, about 5 s of audio per file, generated through the GUI queue:

| Batch size | Audio | Generation time | Audio per minute of generation | Torch peak VRAM (allocated / reserved) |
|---|---|---|---|---|
| 1 | 21.1 s | 54.9 s | **23.1 s/min** (RTF 2.6) | 4.08 / 4.15 GB |
| 4 (default) | 21.7 s | 16.0 s | **81.4 s/min** (RTF 0.74) | 4.57 / 5.04 GB |

The first job after starting also loads the model, about 3.5 s. Batch 8 on longer text measured about 109 s/min at
5.6 GB peak. Generation is limited by Python overhead (GPU about 30 % busy), which is why batching helps so much.
Disk: 13.6 GB of weights (3 checkpoints) + 5.3 GB engine venv.

## Tests and tools

```
.venv\Scripts\python.exe -m unittest discover -s tests -v   # pure-logic unit tests (core + JSON batch)
.venv\Scripts\python.exe tools\verify_window.py             # native frameless behaviour (hit-tests, maximise)
.venv\Scripts\python.exe tools\make_icons.py                # rebuild logo PNG/ICO from assets\logo.svg
.venv\Scripts\python.exe -u tools\e2e_install.py <dir>      # clicks Install in the real GUI
.venv\Scripts\python.exe -u tools\e2e_batch.py <dir>        # Test voice + 2x2 batch on the GPU, prints speed/VRAM
.venv\Scripts\python.exe -u tools\e2e_actions.py <dir>      # queue actions on the GPU: pause, reorder, cancel, retry,
                                                            # edit, regenerate, delete, restart persistence
.venv\Scripts\python.exe -m app --page 1 --theme light --screenshot out.png   # screenshot (theme not saved)
```

Logs: `data\logs\tts-studio.log` (rotating, 5 × 2 MB). Engine stderr is included.
