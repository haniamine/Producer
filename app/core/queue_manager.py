"""Persistent job queue: schedules items onto engine workers (in batches), tracks progress, handles actions.

Batching: consecutive queued items of the same job that use the same checkpoint (and seed) are sent
to the worker as one batched request (Settings > Batch size). On an RTX 3060 this is several times
faster than one item at a time. A batch is the unit of cancellation inside the worker, so cancelling
one item re-queues its batch-mates; running out of VRAM halves the batch size and re-queues.
"""
from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal

from app.adapters import registry
from app.core.audio_check import post_settings
from app.core.db import Item, Job
from app.core.engine import EngineProcess
from app.engines.common import protocol

log = logging.getLogger(__name__)


@dataclass
class Batch:
    rid: str
    job_id: int
    model_id: str
    slot: int
    engine: EngineProcess
    item_ids: list[int]
    est_seconds: float = 1.0
    stage: str = "starting"
    audio_seconds: float = 0.0
    started: float = 0.0
    zombie: bool = False                                         # cancelled; waiting for the worker to confirm
    on_cancel: dict[int, str] = field(default_factory=dict)      # item -> "cancel" | "requeue"


def job_status_from(items: list[Item]) -> str:
    st = [i.status for i in items]
    if not st:
        return "done"
    if "running" in st:
        return "running"
    if "queued" in st:
        return "queued"
    if all(s == "done" for s in st):
        return "done"
    if all(s == "cancelled" for s in st):
        return "cancelled"
    if "failed" in st and "done" not in st:
        return "failed"
    return "partial"


class QueueManager(QObject):
    item_changed = Signal(int, int)     # job_id, item_id
    job_changed = Signal(int)           # job_id
    jobs_changed = Signal()             # added / removed / reordered
    paused_changed = Signal(bool)
    item_failed = Signal(int, int, str, str, str)  # job_id, item_id, code, message, details
    batch_finished = Signal(list, dict)            # item ids, worker result (timings, VRAM)

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.db = ctx.db
        self.batches: dict[str, Batch] = {}
        self.item_batch: dict[int, str] = {}
        self.batch_cap = 64            # lowered automatically after an out-of-memory error
        self.shutting_down = False
        self._sched = QTimer(self)
        self._sched.setSingleShot(True)
        self._sched.timeout.connect(self._schedule)
        ctx.installs.state_changed.connect(lambda _m: self.schedule())
        ctx.settings.changed.connect(self._on_setting)

    # ------------------------------------------------------------ lifecycle
    def start(self) -> None:
        n = self.db.recover_interrupted()
        if n:
            log.info("re-queued %d item(s) that were running when the app closed", n)
        for j in self.db.list_jobs():
            self._refresh_job(j.id, emit=False)
        self.schedule()

    def shutdown(self) -> None:
        # Leave running items as 'running' in the DB: they come back as queued on next start.
        self.shutting_down = True

    def _on_setting(self, key: str, _v) -> None:
        if key in ("max_concurrent", "batch_size"):
            if key == "batch_size":
                self.batch_cap = 64
            self.schedule()

    @property
    def paused(self) -> bool:
        return bool(self.ctx.settings.get("queue_paused"))

    def set_paused(self, paused: bool) -> None:
        self.ctx.settings.set("queue_paused", paused)
        self.paused_changed.emit(paused)
        for j in self.db.list_jobs():
            self.job_changed.emit(j.id)
        if not paused:
            self.schedule()

    def schedule(self) -> None:
        self._sched.start(0)

    @property
    def running(self) -> dict[int, Batch]:
        """item id -> live (non-cancelled) batch."""
        return {i: self.batches[r] for i, r in self.item_batch.items() if r in self.batches and not self.batches[r].zombie}

    # ------------------------------------------------------------ scheduling
    def _free_slots(self, model_id: str) -> list[int]:
        used = {b.slot for b in self.batches.values() if b.model_id == model_id and not b.zombie}
        return [s for s in range(self.ctx.engines.slots(model_id)) if s not in used]

    def _batch_key(self, job: Job, item: Item) -> tuple:
        a = registry.get(job.model_id)
        seed = item.seed if item.seed is not None else (job.spec.get("params") or {}).get("seed", -1)
        return a.batch_group(item.voice_key), seed, item.params or ""  # edited items only batch with equal params

    def _schedule(self) -> None:
        if self.shutting_down or self.paused:
            return
        installed = self.ctx.installs.installed_ids()
        while True:
            eligible = {m for m in installed if self._free_slots(m) and not self.ctx.installs.is_busy(m)}
            if not eligible:
                return
            item = self.db.next_queued_item(set(self.item_batch), eligible)
            if item is None:
                return
            job = self.db.get_job(item.job_id)
            if job is None:
                return
            group = [item]
            a = registry.get(job.model_id)
            size = min(self.batch_cap, max(1, int(self.ctx.settings.get("batch_size")))) if a.supports_batching else 1
            if size > 1:
                key = self._batch_key(job, item)
                for it in self.db.list_items(job.id):
                    if len(group) >= size:
                        break
                    if it.id != item.id and it.status == "queued" and it.id not in self.item_batch \
                            and self._batch_key(job, it) == key:
                        group.append(it)
            self._dispatch(job, group, self._free_slots(job.model_id)[0])

    def _payload(self, job: Job, item: Item) -> dict:
        a = registry.get(job.model_id)
        spec = job.spec
        params = dict(a.default_params())
        params.update(spec.get("params") or {})
        params.update(item.param_overrides())
        if item.seed is not None:
            params["seed"] = item.seed
        kind, _, ref = item.voice_key.partition(":")
        voice = self.db.get_voice(int(ref)) if kind in ("design", "clone") and ref.isdigit() else None
        s = self.ctx.settings
        payload = a.build_generate(
            text=item.text, voice_key=item.voice_key, instruction=item.instruction or spec.get("instruction", ""),
            params=params, voice_record=voice, models_dir=s.models_dir, output_path=Path(job.output_dir) / item.filename,
            out_format=spec.get("format") or s.get("output_format"),
            sample_rate=spec.get("sample_rate") or s.get("sample_rate"), device=s.get("device"), dtype=s.get("dtype"))
        payload["post"] = post_settings(s)
        return payload

    def _dispatch(self, job: Job, items: list[Item], slot: int) -> None:
        a = registry.get(job.model_id)
        payloads, ok_items = [], []
        for it in items:
            try:
                payloads.append(self._payload(job, it))
                ok_items.append(it)
            except ValueError as e:
                self._finish_item(job.id, it.id, "failed", error=str(e))
        if not ok_items:
            self.schedule()
            return
        payload = payloads[0] if len(payloads) == 1 else a.merge_batch(payloads)
        now = time.time()
        for it, p in zip(ok_items, payloads):
            self.ctx.player.release(p["output_path"])
            self.db.update_item(it.id, status="running", progress=0.0, error=None, error_details=None,
                                started_at=now, finished_at=None, priority=0, checks=None)
        ids = [it.id for it in ok_items]
        holder: dict = {}
        eng, rid = self.ctx.engines.request(
            job.model_id, "generate", payload, slot=slot,
            on_result=lambda d: self._on_result(holder.get("rid"), d),
            on_error=lambda c, m, det: self._on_error(holder.get("rid"), c, m, det, ids, job.id),
            on_progress=lambda msg: self._on_progress(holder.get("rid"), msg))
        holder["rid"] = rid
        if all(getattr(self.db.get_item(i), "status", None) != "running" for i in ids):
            return  # failed synchronously (engine missing): already handled by _on_error
        est = max(1.5, max(len(it.text) for it in ok_items) / 14.0)  # rough speech-rate estimate for the bar
        self.batches[rid] = Batch(rid, job.id, job.model_id, slot, eng, ids, est_seconds=est, started=now)
        for i in ids:
            self.item_batch[i] = rid
        self._refresh_job(job.id)
        for i in ids:
            self.item_changed.emit(job.id, i)

    # -------------------------------------------------------------- callbacks
    def _on_progress(self, rid: str | None, msg: dict) -> None:
        b = self.batches.get(rid or "")
        if not b or b.zombie:
            return
        b.stage = msg.get("stage", b.stage)
        if "audio_seconds" in msg:
            b.audio_seconds = float(msg["audio_seconds"])
        for i in b.item_ids:
            self.item_changed.emit(b.job_id, i)

    def progress_of(self, item_id: int) -> tuple[float, str] | None:
        b = self.running.get(item_id)
        if not b:
            return None
        n = len(b.item_ids)
        tag = f" (batch of {n})" if n > 1 else ""
        if b.stage == "loading":
            return 0.02, "Loading model…"
        if b.stage == "starting":
            return 0.0, "Waiting for engine…" + tag
        frac = min(0.95, b.audio_seconds / b.est_seconds) if b.est_seconds else 0.0
        return frac, f"{b.audio_seconds:.1f} s generated{tag}"

    def _release(self, rid: str | None) -> Batch | None:
        b = self.batches.pop(rid or "", None)
        if b:
            for i in b.item_ids:
                if self.item_batch.get(i) == rid:
                    self.item_batch.pop(i, None)
        return b

    def _on_result(self, rid: str | None, d: dict) -> None:
        if self.shutting_down:
            return
        b = self._release(rid)
        if b is None:
            return
        results = d.get("items") or [d]
        n = len(b.item_ids)
        for item_id, r in zip(b.item_ids, results):
            it = self.db.get_item(item_id)
            if it is None or it.status != "running":
                continue  # edited / deleted / re-queued meanwhile
            if r.get("error"):
                self._finish_item(b.job_id, item_id, "failed", error=r["error"])
                continue
            # processing time is shared by the batch: store each item's share so totals add up
            self._finish_item(b.job_id, item_id, "done", output_path=r.get("output_path"), duration=r.get("duration"),
                              gen_seconds=round(d.get("gen_seconds", 0) / n, 3), seed=d.get("seed"), progress=1.0,
                              checks=json.dumps(r["check"]) if r.get("check") else None)
        log.info("batch of %d done: %.2fs audio in %.2fs (load %.1fs, peak VRAM %s GB)", n, d.get("audio_seconds") or
                 d.get("duration") or 0, d.get("gen_seconds", 0), d.get("load_seconds", 0), d.get("vram_peak_gb"))
        self.batch_finished.emit(list(b.item_ids), d)
        self.schedule()

    def _on_error(self, rid: str | None, code: str, msg: str, details: str, ids: list[int], job_id: int) -> None:
        if self.shutting_down:
            return
        b = self._release(rid)
        on_cancel = b.on_cancel if b else {}
        oom_retry = code == protocol.OOM and len(ids) > 1
        if oom_retry:
            self.batch_cap = max(1, len(ids) // 2)
            log.warning("out of VRAM with a batch of %d: retrying with batches of %d", len(ids), self.batch_cap)
        title, hint = protocol.FRIENDLY.get(code, protocol.FRIENDLY[protocol.UNKNOWN])
        for item_id in ids:
            it = self.db.get_item(item_id)
            if it is None or it.status != "running":
                continue  # edited / deleted / re-queued meanwhile
            # cancelled by us -> per-item decision; engine stopped (install/repair) -> run it again later
            if oom_retry or (code == protocol.CANCELLED and on_cancel.get(item_id, "requeue") == "requeue"):
                self.db.update_item(item_id, status="queued", progress=0.0, started_at=None)
                self._refresh_job(job_id)
                self.item_changed.emit(job_id, item_id)
            elif code == protocol.CANCELLED:
                self._finish_item(job_id, item_id, "cancelled", error=None)
            else:
                self._finish_item(job_id, item_id, "failed", error=f"{title}: {msg}",
                                  error_details=f"{hint}\n\n{details}".strip())
        if not oom_retry and code != protocol.CANCELLED:
            self.item_failed.emit(job_id, ids[0], code, msg, details)
            if code in (protocol.NO_CUDA, protocol.MISSING_FILES) and b is not None:
                self.set_paused(True)  # systematic problem: don't burn through the whole queue
        self.schedule()

    def _finish_item(self, job_id: int, item_id: int, status: str, **fields) -> None:
        self.db.update_item(item_id, status=status, finished_at=time.time(), **fields)
        self._refresh_job(job_id)
        self.item_changed.emit(job_id, item_id)

    def _refresh_job(self, job_id: int, emit: bool = True) -> None:
        job = self.db.get_job(job_id)
        if not job:
            return
        status = job_status_from(self.db.list_items(job_id))
        if status != job.status:
            self.db.set_job_status(job_id, status)
        if emit:
            self.job_changed.emit(job_id)

    # ---------------------------------------------------------------- cancel
    def _cancel_batches(self, item_ids: set[int], mode: str) -> None:
        """Cancel the batches containing these items. mode: 'cancel' (mark cancelled) or 'detach'
        (the caller re-queues/deletes them). Other items of those batches are re-queued."""
        for rid in {self.item_batch[i] for i in item_ids if i in self.item_batch}:
            b = self.batches.get(rid)
            if not b or b.zombie:
                if b and mode == "cancel":
                    for i in item_ids & set(b.item_ids):
                        b.on_cancel[i] = "cancel"
                continue
            for i in b.item_ids:
                b.on_cancel[i] = "cancel" if (i in item_ids and mode == "cancel") else "requeue"
            b.zombie = True  # frees the slot now; the worker confirms the cancel shortly
            b.engine.cancel(rid)

    # ---------------------------------------------------------------- actions
    def add_job(self, name: str, model_id: str, spec: dict, output_dir: str, items: list[dict]) -> int:
        job_id = self.db.add_job(name, model_id, spec, output_dir, items)
        self.jobs_changed.emit()
        self.schedule()
        return job_id

    def add_or_merge_job(self, name: str, model_id: str, spec: dict, output_dir: str,
                         items: list[dict]) -> tuple[int, dict[str, int]]:
        """JSON batch: queue into the existing job with the same name, model and folder instead of adding a new
        one. A file already in that job is re-queued in place (no duplicate row). Older duplicate jobs are folded
        into the first one. Each item keeps the parameters and tone it was queued with, since a job holds only
        one set. Returns (job id, file name lower case -> item id)."""
        same = [j for j in self.db.list_jobs()
                if j.name == name and j.model_id == model_id and j.spec.get("source") == spec.get("source")
                and os.path.normcase(os.path.normpath(j.output_dir)) == os.path.normcase(os.path.normpath(output_dir))]
        if not same:
            job_id = self.add_job(name, model_id, spec, output_dir, items)
            return job_id, {i.filename.lower(): i.id for i in self.db.list_items(job_id)}
        target = same[0]

        def own(job: Job, it: Item) -> dict:  # this item's full settings, not relying on its job's spec
            return {"params": json.dumps({**(job.spec.get("params") or {}), **it.param_overrides()}),
                    "instruction": it.instruction or job.spec.get("instruction", "")}

        for it in self.db.list_items(target.id):
            self.db.update_item(it.id, **own(target, it))
        for other in same[1:]:
            o_items = self.db.list_items(other.id)
            if any(i.status == "running" or i.id in self.item_batch for i in o_items):
                continue  # fold it on a later queueing, once nothing of it is generating
            have = {i.filename.lower() for i in self.db.list_items(target.id)}
            for it in o_items:
                if it.filename.lower() in have:
                    self.db.delete_item(it.id)
                else:
                    self.db.update_item(it.id, job_id=target.id, **own(other, it))
            self.db.delete_job(other.id)
        base = {"params": {**(spec.get("params") or {})}, "instruction": spec.get("instruction", "")}
        existing = {i.filename.lower(): i for i in self.db.list_items(target.id)}
        new = []
        for d in items:
            d = {**d, "params": {**base["params"], **(d.get("params") or {})},
                 "instruction": d.get("instruction") or base["instruction"]}
            ex = existing.get(d["filename"].lower())
            if ex is None:
                new.append(d)
                continue
            self._cancel_batches({ex.id}, "detach")
            self.db.update_item(ex.id, line_no=d["line_no"], text=d["text"], voice_key=d["voice_key"],
                                voice_label=d["voice_label"], instruction=d["instruction"],
                                params=json.dumps(d["params"]), seed=d.get("seed"), status="queued", progress=0.0,
                                error=None, error_details=None, started_at=None, finished_at=None, priority=0)
        if new:
            self.db.append_items(target.id, new)
        self.db.renumber_items(target.id)
        self._refresh_job(target.id, emit=False)
        self.jobs_changed.emit()
        self.schedule()
        return target.id, {i.filename.lower(): i.id for i in self.db.list_items(target.id)}

    def replace_job(self, job_id: int, name: str, spec: dict, output_dir: str, items: list[dict]) -> None:
        self._cancel_batches({i.id for i in self.db.list_items(job_id)}, "detach")
        self.db.replace_job(job_id, name, spec, output_dir, items)
        self.jobs_changed.emit()
        self.schedule()

    def cancel_job(self, job_id: int) -> None:
        items = self.db.list_items(job_id)
        for it in items:
            if it.status == "queued":
                self.db.update_item(it.id, status="cancelled", finished_at=time.time())
        self._cancel_batches({it.id for it in items if it.status == "running"}, "cancel")
        self._refresh_job(job_id)
        for it in items:
            self.item_changed.emit(job_id, it.id)
        self.schedule()

    def cancel_item(self, item_id: int) -> None:
        it = self.db.get_item(item_id)
        if not it:
            return
        if it.status == "queued":
            self._finish_item(it.job_id, item_id, "cancelled")
        elif it.status == "running":
            self._cancel_batches({item_id}, "cancel")
            self.schedule()

    def requeue(self, job_id: int, item_ids: list[int] | None = None, *, new_seed: bool = False,
                only_unfinished: bool = False) -> int:
        items = self.db.list_items(job_id)
        targets = [i for i in items if (item_ids is None or i.id in item_ids)
                   and (not only_unfinished or i.status in ("failed", "cancelled"))]
        self._cancel_batches({i.id for i in targets}, "detach")
        for it in targets:
            self.db.update_item(it.id, status="queued", progress=0.0, error=None, error_details=None,
                                started_at=None, finished_at=None, seed=-1 if new_seed else it.seed)
        self._refresh_job(job_id)
        for it in targets:
            self.item_changed.emit(job_id, it.id)
        self.schedule()
        return len(targets)

    def edit_item(self, item_id: int, *, text: str, voice_key: str, voice_label: str, instruction: str,
                  params: dict, seed: int | None, priority: bool = False) -> None:
        """Save new settings for one item and queue it again. Same file name and folder: the file is overwritten."""
        it = self.db.get_item(item_id)
        if it is None:
            return
        self._cancel_batches({item_id}, "detach")
        self.db.update_item(item_id, text=text, voice_key=voice_key, voice_label=voice_label, instruction=instruction,
                            params=json.dumps(params) if params else None, seed=seed, status="queued", progress=0.0,
                            error=None, error_details=None, started_at=None, finished_at=None,
                            priority=1 if priority else 0)
        self._refresh_job(it.job_id)
        self.item_changed.emit(it.job_id, item_id)
        self.schedule()

    def delete_job(self, job_id: int, delete_files: bool) -> list[str]:
        items = self.db.list_items(job_id)
        self._cancel_batches({i.id for i in items}, "detach")
        errors = []
        job = self.db.get_job(job_id)
        if delete_files and job:
            for it in items:
                for p in filter(None, {it.output_path, str(Path(job.output_dir) / it.filename)}):
                    self.ctx.player.release(p)
                    try:
                        if os.path.isfile(p):
                            os.remove(p)
                    except OSError as e:
                        errors.append(f"{p}: {e}")
            try:
                d = Path(job.output_dir)
                if d.is_dir() and not any(d.iterdir()) and d != self.ctx.settings.output_dir:
                    d.rmdir()
            except OSError:
                pass
        self.db.delete_job(job_id)
        self.jobs_changed.emit()
        self.schedule()
        return errors

    def move_job(self, job_id: int, delta: int) -> None:
        if self.db.move_job(job_id, delta):
            self.jobs_changed.emit()
            self.schedule()
