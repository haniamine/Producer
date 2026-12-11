"""Pure logic for the JSON batch tab: parse a JSON list of lines, name the files, group them into queue jobs.

JSON format (a top-level list, or an object with an "items" list and optional "defaults"):

    [
      {"text": "One critic called it a masterpiece.", "voice": "NARRATOR_v1",
       "output": "E:/Studio/Film/videos/dune3/audio", "batch": "dune3", "scene": 1,
       "instruction": "Intimate and intriguing, slightly slower."},
      ...
    ]

Per item: text (required; alias "narration"), voice, output (folder), batch, scene (1 or "S01"; alias "id"
when it looks like S01), instruction (alias "tone"), index (optional; defaults to the 1-based position in
the list) and seed (optional, overrides the Parameters seed).

File name: XXX_SYY_<first 10 chars>__<last 10 chars>.<ext>, e.g. 001_S01_One_critic__s_based_on.wav
(XXX = index, YY = scene, characters taken from the text after removing punctuation; a text of 20
characters or fewer is used whole).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from app.core.jobs import PlannedItem, safe_filename, slug

ALIASES: dict[str, tuple[str, ...]] = {
    "text": ("text", "narration"),
    "voice": ("voice", "speaker"),
    "output": ("output", "output_dir", "folder"),
    "batch": ("batch", "batch_name", "batchname"),
    "scene": ("scene", "scene_no", "scene_number"),
    "instruction": ("instruction", "tone", "emotion"),
    "index": ("index",),
    "seed": ("seed",),
}
KNOWN = {a for names in ALIASES.values() for a in names} | {"id"}
SCENE_RE = re.compile(r"^\s*S?\s*0*(\d+)\s*$", re.IGNORECASE)


@dataclass
class Entry:
    index: int                    # XXX in the file name (unique in the list)
    scene: int                    # YY in the file name
    text: str
    voice: str = ""               # as written in the JSON (resolved to a voice key later)
    output: str = ""              # as written in the JSON (resolved to a folder later)
    batch: str = ""
    instruction: str = ""
    seed: int | None = None
    position: int = 0             # 1-based position in the JSON list
    error: str = ""               # per-item problem; the item is shown but cannot be queued


@dataclass
class ParseResult:
    entries: list[Entry] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)      # problems with the whole document
    warnings: list[str] = field(default_factory=list)


def _get(obj: dict[str, Any], key: str) -> Any:
    lower = {str(k).lower(): v for k, v in obj.items()}
    for name in ALIASES[key]:
        if name in lower and lower[name] is not None:
            return lower[name]
    return None


def parse_scene(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float) and value.is_integer():
        return int(value) if value >= 0 else None
    if isinstance(value, str):
        m = SCENE_RE.match(value)
        if m:
            return int(m.group(1))
    return None


def _int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value.strip())
    return None


def parse(content: str) -> ParseResult:
    res = ParseResult()
    if not content.strip():
        res.errors.append("The JSON is empty.")
        return res
    try:
        data = json.loads(content)
    except json.JSONDecodeError as e:
        res.errors.append(f"Invalid JSON at line {e.lineno}, column {e.colno}: {e.msg}")
        return res
    defaults: dict[str, Any] = {}
    if isinstance(data, dict):
        if isinstance(data.get("defaults"), dict):
            defaults = data["defaults"]
        data = data.get("items")
        if not isinstance(data, list):
            res.errors.append('Expected a list of items, or an object with an "items" list.')
            return res
    if not isinstance(data, list):
        res.errors.append('Expected a list of items, or an object with an "items" list.')
        return res

    unknown: set[str] = set()
    for pos, raw in enumerate(data, start=1):
        if not isinstance(raw, dict):
            res.entries.append(Entry(index=pos, scene=0, text="", position=pos, error="Not an object"))
            continue
        obj = {**defaults, **raw}
        unknown |= {str(k) for k in obj if str(k).lower() not in KNOWN}
        text = _get(obj, "text")
        text = " ".join(str(text).split()) if text is not None else ""
        e = Entry(index=pos, scene=0, text=text, position=pos)
        for key in ("voice", "output", "batch", "instruction"):
            v = _get(obj, key)
            setattr(e, key, str(v).strip() if v is not None else "")
        errs = []
        if not text:
            errs.append("no text")
        sc = _get(obj, "scene")
        if sc is None and isinstance(obj.get("id"), str) and SCENE_RE.match(obj["id"]):
            sc = obj["id"]
        if sc is not None:
            n = parse_scene(sc)
            if n is None:
                errs.append(f"invalid scene {sc!r}")
            else:
                e.scene = n
        ix = _get(obj, "index")
        if ix is not None:
            n = _int(ix)
            if n is None or n < 0:
                errs.append(f"invalid index {ix!r}")
            else:
                e.index = n
        sd = _get(obj, "seed")
        if sd is not None:
            n = _int(sd)
            if n is None:
                errs.append(f"invalid seed {sd!r}")
            else:
                e.seed = n
        e.error = "; ".join(errs)
        res.entries.append(e)

    seen: dict[int, int] = {}
    for e in res.entries:
        if e.index in seen and not e.error:
            e.error = f"index {e.index} already used by item {seen[e.index]}"
        seen.setdefault(e.index, e.position)
    if unknown:
        res.warnings.append(f"Ignored field(s): {', '.join(sorted(unknown))}")
    if not res.entries:
        res.errors.append("The list has no items.")
    return res


def rewrite(content: str, positions: list[int]) -> str:
    """Return the JSON with only the items at these 1-based positions, in this order (delete / reorder).

    Keeps an {"defaults": ..., "items": [...]} wrapper. Items without an explicit "index" are renumbered by
    their new position, like any edit of the JSON list. Raises ValueError if the JSON is not a valid list.
    """
    data = json.loads(content)
    items = data.get("items") if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise ValueError('Expected a list of items, or an object with an "items" list.')
    kept = [items[p - 1] for p in positions if 1 <= p <= len(items)]
    if isinstance(data, dict):
        data["items"] = kept
    else:
        data = kept
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def text_tag(text: str, n: int = 10) -> str:
    """First n and last n characters of the text (punctuation removed, spaces as _), joined by '__'."""
    s = slug(text, 10 ** 6)
    if len(s) <= 2 * n:
        return s
    head = s[:n].strip("_") or s[:n]
    tail = s[-n:].strip("_") or s[-n:]
    return f"{head}__{tail}"


def audio_filename(index: int, scene: int, text: str, ext: str) -> str:
    return safe_filename(f"{index:03d}_S{scene:02d}_{text_tag(text)}") + f".{ext}"


def resolve_output(output: str, base_dir: Path, batch: str) -> Path:
    """Absolute output folders are kept; relative ones are relative to base_dir; empty = base_dir/<batch>."""
    if not output:
        return base_dir / safe_filename(slug(batch or "json_batch", 60), 80)
    p = Path(output.replace("\\", "/")).expanduser()
    return p if p.is_absolute() else base_dir / p


@dataclass
class Planned:
    entry: Entry
    voice_key: str = ""
    voice_label: str = ""
    folder: Path | None = None
    filename: str = ""
    error: str = ""

    @property
    def path(self) -> str:
        return str(self.folder / self.filename) if self.folder and self.filename else ""

    @property
    def ok(self) -> bool:
        return not self.error


def plan(entries: list[Entry], *, base_dir: Path, ext: str, default_voice: str,
         resolve_voice: Callable[[str], tuple[str, str] | None]) -> list[Planned]:
    """resolve_voice(name) -> (voice_key, label) or None. default_voice is a voice key ('' = none)."""
    out: list[Planned] = []
    used: dict[str, int] = {}
    for e in entries:
        p = Planned(e)
        if e.error:
            p.error = e.error
            out.append(p)
            continue
        if e.voice:
            r = resolve_voice(e.voice)
            if r is None:
                p.error = f"unknown voice '{e.voice}'"
            else:
                p.voice_key, p.voice_label = r
        elif default_voice:
            r = resolve_voice(default_voice)
            if r is None:
                p.error = "the default voice is not available"
            else:
                p.voice_key, p.voice_label = r
        else:
            p.error = "no voice (set one in the JSON or pick a default voice)"
        p.folder = resolve_output(e.output, base_dir, e.batch)
        p.filename = audio_filename(e.index, e.scene, e.text, ext)
        key = p.path.lower()
        if not p.error and key in used:
            p.error = f"same output file as item {used[key]}"
        used.setdefault(key, e.position)
        out.append(p)
    return out


@dataclass
class JobGroup:
    name: str
    folder: Path
    planned: list[Planned]

    def items(self, instruction_fallback: str = "") -> list[PlannedItem]:
        return [PlannedItem(idx=i, line_no=p.entry.index, text=p.entry.text, voice_key=p.voice_key,
                            voice_label=p.voice_label, instruction=p.entry.instruction or instruction_fallback,
                            filename=p.filename, seed=p.entry.seed)
                for i, p in enumerate(self.planned, start=1)]


def group_jobs(planned: list[Planned]) -> list[JobGroup]:
    """One queue job per (batch name, output folder), in order of first appearance; items keep list order."""
    groups: dict[tuple[str, str], JobGroup] = {}
    folders_per_batch: dict[str, set[str]] = {}
    for p in planned:
        if not p.ok or p.folder is None:
            continue
        batch = p.entry.batch or "JSON batch"
        folders_per_batch.setdefault(batch, set()).add(str(p.folder).lower())
        key = (batch, str(p.folder).lower())
        if key not in groups:
            groups[key] = JobGroup(batch, p.folder, [])
        groups[key].planned.append(p)
    for (batch, _f), g in groups.items():
        if len(folders_per_batch[batch]) > 1:
            g.name = f"{batch} ({g.folder.name})"
    return list(groups.values())
