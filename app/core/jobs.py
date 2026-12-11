"""Pure job logic: text splitting, CSV/TXT import, line x voice expansion and file naming."""
from __future__ import annotations

import csv
import io
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


@dataclass
class Row:
    text: str
    voice: str = ""          # optional per-line voice key (overrides the selected voices)
    instruction: str = ""    # optional per-line tone instruction (overrides the global one)
    filename: str = ""       # optional per-line output name (without extension)
    line_no: int = 0


@dataclass
class PlannedItem:
    idx: int
    line_no: int
    text: str
    voice_key: str
    voice_label: str
    instruction: str
    filename: str
    seed: int | None = None


@dataclass
class Plan:
    items: list[PlannedItem] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def split_text(text: str, mode: str) -> list[str]:
    """mode 'line': every non-empty line is one file; 'paragraph': blocks separated by blank lines."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if mode == "paragraph":
        blocks = re.split(r"\n\s*\n", text)
        return [" ".join(ln.strip() for ln in b.split("\n") if ln.strip()) for b in blocks if b.strip()]
    return [ln.strip() for ln in text.split("\n") if ln.strip()]


def read_text_file(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-16", "cp1252"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def parse_csv(content: str) -> tuple[list[dict[str, str]], list[str]]:
    """Columns (case-insensitive): text, voice, instruction, filename. Header row required unless 1 column."""
    errors: list[str] = []
    sample = content[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    rows = list(csv.reader(io.StringIO(content), dialect))
    rows = [r for r in rows if any(c.strip() for c in r)]
    if not rows:
        return [], ["The CSV file is empty."]
    header = [h.strip().lower() for h in rows[0]]
    if "text" in header:
        idx = {name: header.index(name) for name in ("text", "voice", "instruction", "filename") if name in header}
        unknown = [h for h in header if h and h not in ("text", "voice", "instruction", "filename")]
        if unknown:
            errors.append(f"Ignored unknown column(s): {', '.join(unknown)}")
        body = rows[1:]
    elif all(len(r) == 1 for r in rows):
        idx = {"text": 0}
        body = rows
    else:
        return [], ["The CSV needs a header row with at least a 'text' column (optional: voice, instruction, filename)."]
    out = []
    for r in body:
        rec = {k: (r[i].strip() if i < len(r) else "") for k, i in idx.items()}
        if rec.get("text"):
            out.append(rec)
    return out, errors


def slug(s: str, max_len: int = 40) -> str:
    s = INVALID.sub("", s).strip()
    s = re.sub(r"[^\w\s-]", "", s)  # drop punctuation (Unicode letters/digits are kept)
    s = re.sub(r"\s+", "_", s)
    s = re.sub(r"_+", "_", s).strip("._ ")
    return s[:max_len].rstrip("._ ") or "audio"


def safe_filename(name: str, max_len: int = 120) -> str:
    name = INVALID.sub("_", name).strip().rstrip(". ")
    if name.upper() in RESERVED:
        name = f"_{name}"
    return name[:max_len] or "audio"


def format_name(pattern: str, *, index: int, line: int, voice: str, text: str, job: str, filename: str) -> str:
    now = time.localtime()
    fields: dict[str, Any] = {
        "index": index, "line": line, "voice": slug(voice, 30), "text": slug(text, 40), "job": slug(job, 40),
        "date": time.strftime("%Y%m%d", now), "time": time.strftime("%H%M%S", now), "filename": slug(filename, 80),
    }
    return safe_filename(pattern.format(**fields))


def plan_items(rows: list[Row], voices: list[tuple[str, str]], *, pattern: str, job_name: str, ext: str,
               voice_labels: dict[str, str]) -> Plan:
    """Expand rows x voices (voice-major so the engine switches checkpoints as rarely as possible).

    voices: selected (key, label) pairs. A row with its own voice produces exactly one item.
    """
    plan = Plan()
    pairs: list[tuple[int, Row, str]] = []
    order = {k: i for i, (k, _l) in enumerate(voices)}
    for row in rows:
        if row.voice:
            if row.voice not in voice_labels:
                plan.errors.append(f"Line {row.line_no}: unknown voice '{row.voice}'")
                continue
            pairs.append((order.get(row.voice, len(order)), row, row.voice))
        else:
            for k, _l in voices:
                pairs.append((order[k], row, k))
    if not pairs:
        if not plan.errors:
            plan.errors.append("Nothing to generate: add some text and select at least one voice.")
        return plan
    pairs.sort(key=lambda p: (p[0], p[1].line_no))
    multi_voice = len({p[2] for p in pairs}) > 1
    used: set[str] = set()
    for i, (_o, row, vkey) in enumerate(pairs, start=1):
        vlabel = voice_labels[vkey]
        try:
            if row.filename:
                base = safe_filename(row.filename if not multi_voice else f"{row.filename}_{slug(vlabel, 30)}")
            else:
                base = format_name(pattern, index=i, line=row.line_no, voice=vlabel, text=row.text,
                                   job=job_name, filename=row.filename)
        except (KeyError, ValueError, IndexError) as e:
            plan.errors.append(f"File naming pattern error: {e!r}. Valid tokens: "
                               "{index} {line} {voice} {text} {job} {date} {time} {filename}")
            return plan
        name, n = base, 2
        while name.lower() in used:
            name = f"{base}_{n}"
            n += 1
        used.add(name.lower())
        plan.items.append(PlannedItem(idx=i, line_no=row.line_no, text=row.text, voice_key=vkey, voice_label=vlabel,
                                      instruction=row.instruction, filename=f"{name}.{ext}"))
    return plan
