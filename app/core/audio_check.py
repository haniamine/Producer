"""Flags for finished clips, from the measurements the engine stores per item (engines/common/audio_post.py).

A clip is flagged when it is worth listening to and maybe regenerating:
  * its ending looks cut (the last sound stops less than 50 ms before the end of the raw output);
  * its overall tone is off compared with the rest of the job (median pitch, in semitones);
  * it starts much higher than the previous clip ends (abrupt join between two sentences);
  * its loudness could not reach the target without clipping (very peaky take).
Pure Python (no numpy): runs in the GUI.
"""
from __future__ import annotations

import math
from statistics import median
from typing import Any, Iterable

TONE_LIMIT_ST = 2.5      # clip median pitch vs job median
JOIN_LIMIT_ST = 7.0      # next clip start vs previous clip end (a new sentence normally restarts 2-5 st higher)
LOUDNESS_SHORT_DB = 1.5  # how far below the target a peak-limited clip may stay


def post_settings(settings) -> dict[str, Any]:
    """The clean-up options sent with every generate request."""
    return {
        "clean_end": bool(settings.get("post_clean_end")),
        "silence_ms": int(settings.get("post_silence_ms")),
        "normalize": bool(settings.get("post_normalize")),
        "target_lufs": float(settings.get("post_target_lufs")),
        "check": bool(settings.get("post_check")),
    }


def semitones(a: float, b: float) -> float:
    return 12 * math.log2(b / a)


def flags(items: Iterable[Any]) -> dict[int, list[str]]:
    """Return {item_id: [reason, ...]} for the flagged items of one job (items need .id, .idx, .status, .check_info())."""
    done = sorted((it for it in items if it.status == "done" and it.check_info()), key=lambda it: it.idx)
    out: dict[int, list[str]] = {}

    def add(it, msg: str) -> None:
        out.setdefault(it.id, []).append(msg)

    pitches = [it.check_info().get("pitch_hz") for it in done]
    pitches = [p for p in pitches if p]
    job_pitch = median(pitches) if len(pitches) >= 3 else None

    prev = None
    for it in done:
        c = it.check_info()
        if c.get("cut_end"):
            add(it, f"The last word may be cut off (the sound stops {c.get('end_decay_ms', 0)} ms before the end). "
                    "Listen to the end.")
        p = c.get("pitch_hz")
        if job_pitch and p:
            d = semitones(job_pitch, p)
            if abs(d) >= TONE_LIMIT_ST:
                add(it, f"Tone {'higher' if d > 0 else 'lower'} than the rest of the job ({d:+.1f} semitones).")
        if prev is not None and prev.idx == it.idx - 1:
            pe, s = prev.check_info().get("end_hz"), c.get("start_hz")
            if pe and s:
                j = semitones(pe, s)
                if j >= JOIN_LIMIT_ST:
                    add(it, f"Starts {j:.0f} semitones higher than clip {prev.idx} ends: the join may sound abrupt.")
        if c.get("peak_limited") and c.get("final_lufs") is not None and c.get("target_lufs") is not None:
            short = c["target_lufs"] - c["final_lufs"]
            if short >= LOUDNESS_SHORT_DB:
                add(it, f"{short:.1f} dB quieter than the others (peaks prevented a louder level).")
        prev = it
    return out


def summary(item_flags: list[str] | None, has_check: bool) -> tuple[str, str]:
    """(text, colour token) for the Queue's Check column."""
    if item_flags:
        return f"⚠ {len(item_flags)}", "warning"
    if has_check:
        return "OK", "success"
    return "", "muted"


ADVICE = "To get another take: select the file and click Regenerate (new random seed)."
