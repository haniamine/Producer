"""SQLite persistence: settings, installed models, custom voices, jobs and items.

All access happens on the GUI thread (installs and generation run in subprocesses
driven by QProcess signals), so a single connection is enough.
"""
from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

SCHEMA_VERSION = 3

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS installed_models (
    model_id   TEXT PRIMARY KEY,
    status     TEXT NOT NULL,           -- not_installed | installing | installed | error
    error      TEXT,
    details    TEXT,
    extra      TEXT NOT NULL DEFAULT '{}',
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS voices (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    model_id      TEXT NOT NULL,
    kind          TEXT NOT NULL,        -- design | clone
    name          TEXT NOT NULL,
    description   TEXT NOT NULL DEFAULT '',
    ref_audio     TEXT,
    ref_text      TEXT,
    x_vector_only INTEGER NOT NULL DEFAULT 0,
    language      TEXT,
    created_at    REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL,
    model_id   TEXT NOT NULL,
    status     TEXT NOT NULL,           -- queued | running | done | failed | cancelled | partial
    position   INTEGER NOT NULL,
    spec       TEXT NOT NULL,           -- full form state (JSON) used to rebuild/edit the job
    output_dir TEXT NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS items (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id      INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    idx         INTEGER NOT NULL,
    line_no     INTEGER NOT NULL,
    text        TEXT NOT NULL,
    voice_key   TEXT NOT NULL,
    voice_label TEXT NOT NULL,
    instruction TEXT NOT NULL DEFAULT '',
    filename    TEXT NOT NULL,
    status      TEXT NOT NULL,          -- queued | running | done | failed | cancelled
    progress    REAL NOT NULL DEFAULT 0,
    seed        INTEGER,
    output_path TEXT,
    duration    REAL,
    gen_seconds REAL,
    error       TEXT,
    error_details TEXT,
    started_at  REAL,
    finished_at REAL,
    params      TEXT,                   -- per-item model parameter overrides (JSON), set by Edit
    priority    INTEGER NOT NULL DEFAULT 0, -- 1 = generate before the rest of the queue (Save & regenerate)
    checks      TEXT                    -- audio measurements of the finished file (JSON), see core/audio_check.py
);
CREATE INDEX IF NOT EXISTS idx_items_job ON items(job_id, idx);
"""


@dataclass
class Job:
    id: int
    name: str
    model_id: str
    status: str
    position: int
    spec: dict[str, Any]
    output_dir: str
    created_at: float
    updated_at: float


@dataclass
class Item:
    id: int
    job_id: int
    idx: int
    line_no: int
    text: str
    voice_key: str
    voice_label: str
    instruction: str
    filename: str
    status: str
    progress: float = 0.0
    seed: int | None = None
    output_path: str | None = None
    duration: float | None = None
    gen_seconds: float | None = None
    error: str | None = None
    error_details: str | None = None
    started_at: float | None = None
    finished_at: float | None = None
    params: str | None = None           # JSON object of model parameters overriding the job's, or None
    priority: int = 0
    checks: str | None = None           # JSON object of audio measurements of the finished file, or None

    def check_info(self) -> dict[str, Any]:
        try:
            d = json.loads(self.checks) if self.checks else {}
        except ValueError:
            return {}
        return d if isinstance(d, dict) else {}

    def param_overrides(self) -> dict[str, Any]:
        try:
            d = json.loads(self.params) if self.params else {}
        except ValueError:
            return {}
        return d if isinstance(d, dict) else {}


@dataclass
class Voice:
    id: int
    model_id: str
    kind: str
    name: str
    description: str = ""
    ref_audio: str | None = None
    ref_text: str | None = None
    x_vector_only: bool = False
    language: str | None = None
    created_at: float = field(default_factory=time.time)


class Database:
    def __init__(self, path: Path | str):
        self.path = str(path)
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.executescript(SCHEMA)
        cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(items)")}
        if "params" not in cols:  # databases from version 1
            self.conn.execute("ALTER TABLE items ADD COLUMN params TEXT")
        if "priority" not in cols:
            self.conn.execute("ALTER TABLE items ADD COLUMN priority INTEGER NOT NULL DEFAULT 0")
        if "checks" not in cols:  # databases from before the audio clean-up
            self.conn.execute("ALTER TABLE items ADD COLUMN checks TEXT")
        self.conn.execute("PRAGMA user_version = %d" % SCHEMA_VERSION)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    # ---------------------------------------------------------------- settings
    def get_setting(self, key: str, default: Any = None) -> Any:
        row = self.conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def set_setting(self, key: str, value: Any) -> None:
        self.conn.execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value)),
        )
        self.conn.commit()

    # ---------------------------------------------------------- installed models
    def model_state(self, model_id: str) -> dict[str, Any]:
        row = self.conn.execute("SELECT * FROM installed_models WHERE model_id=?", (model_id,)).fetchone()
        if not row:
            return {"status": "not_installed", "error": None, "details": None, "extra": {}}
        return {
            "status": row["status"],
            "error": row["error"],
            "details": row["details"],
            "extra": json.loads(row["extra"] or "{}"),
        }

    def set_model_state(self, model_id: str, status: str, error: str | None = None,
                        details: str | None = None, extra: dict | None = None) -> None:
        cur = self.model_state(model_id)
        merged = dict(cur.get("extra") or {})
        if extra:
            merged.update(extra)
        self.conn.execute(
            "INSERT INTO installed_models(model_id, status, error, details, extra, updated_at) "
            "VALUES(?,?,?,?,?,?) ON CONFLICT(model_id) DO UPDATE SET status=excluded.status, "
            "error=excluded.error, details=excluded.details, extra=excluded.extra, updated_at=excluded.updated_at",
            (model_id, status, error, details, json.dumps(merged), time.time()),
        )
        self.conn.commit()

    # ------------------------------------------------------------------ voices
    def list_voices(self, model_id: str) -> list[Voice]:
        rows = self.conn.execute(
            "SELECT * FROM voices WHERE model_id=? ORDER BY kind, name COLLATE NOCASE", (model_id,)
        ).fetchall()
        return [self._voice(r) for r in rows]

    def get_voice(self, voice_id: int) -> Voice | None:
        r = self.conn.execute("SELECT * FROM voices WHERE id=?", (voice_id,)).fetchone()
        return self._voice(r) if r else None

    def add_voice(self, model_id: str, kind: str, name: str, description: str = "",
                  ref_audio: str | None = None, ref_text: str | None = None,
                  x_vector_only: bool = False, language: str | None = None) -> int:
        cur = self.conn.execute(
            "INSERT INTO voices(model_id, kind, name, description, ref_audio, ref_text, x_vector_only, language, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (model_id, kind, name, description, ref_audio, ref_text, int(x_vector_only), language, time.time()),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def delete_voice(self, voice_id: int) -> None:
        self.conn.execute("DELETE FROM voices WHERE id=?", (voice_id,))
        self.conn.commit()

    @staticmethod
    def _voice(r: sqlite3.Row) -> Voice:
        return Voice(id=r["id"], model_id=r["model_id"], kind=r["kind"], name=r["name"],
                     description=r["description"], ref_audio=r["ref_audio"], ref_text=r["ref_text"],
                     x_vector_only=bool(r["x_vector_only"]), language=r["language"], created_at=r["created_at"])

    # -------------------------------------------------------------------- jobs
    def add_job(self, name: str, model_id: str, spec: dict, output_dir: str, items: Iterable[dict]) -> int:
        now = time.time()
        pos = self.conn.execute("SELECT COALESCE(MAX(position), 0) + 1 FROM jobs").fetchone()[0]
        cur = self.conn.execute(
            "INSERT INTO jobs(name, model_id, status, position, spec, output_dir, created_at, updated_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (name, model_id, "queued", pos, json.dumps(spec), output_dir, now, now),
        )
        job_id = int(cur.lastrowid)
        self._insert_items(job_id, items)
        self.conn.commit()
        return job_id

    def replace_job(self, job_id: int, name: str, spec: dict, output_dir: str, items: Iterable[dict]) -> None:
        self.conn.execute("DELETE FROM items WHERE job_id=?", (job_id,))
        self.conn.execute(
            "UPDATE jobs SET name=?, spec=?, output_dir=?, status='queued', updated_at=? WHERE id=?",
            (name, json.dumps(spec), output_dir, time.time(), job_id),
        )
        self._insert_items(job_id, items)
        self.conn.commit()

    def _insert_items(self, job_id: int, items: Iterable[dict]) -> None:
        self.conn.executemany(
            "INSERT INTO items(job_id, idx, line_no, text, voice_key, voice_label, instruction, filename, status, seed, "
            "params) VALUES(?,?,?,?,?,?,?,?, 'queued', ?, ?)",
            [(job_id, it["idx"], it["line_no"], it["text"], it["voice_key"], it["voice_label"],
              it.get("instruction", ""), it["filename"], it.get("seed"),
              json.dumps(it["params"]) if it.get("params") else None) for it in items],
        )

    def list_jobs(self) -> list[Job]:
        rows = self.conn.execute("SELECT * FROM jobs ORDER BY position").fetchall()
        return [self._job(r) for r in rows]

    def get_job(self, job_id: int) -> Job | None:
        r = self.conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return self._job(r) if r else None

    def set_job_status(self, job_id: int, status: str) -> None:
        self.conn.execute("UPDATE jobs SET status=?, updated_at=? WHERE id=?", (status, time.time(), job_id))
        self.conn.commit()

    def delete_job(self, job_id: int) -> None:
        self.conn.execute("DELETE FROM jobs WHERE id=?", (job_id,))
        self.conn.commit()

    def move_job(self, job_id: int, delta: int) -> bool:
        jobs = self.list_jobs()
        ids = [j.id for j in jobs]
        if job_id not in ids:
            return False
        i = ids.index(job_id)
        j = i + delta
        if j < 0 or j >= len(ids):
            return False
        ids[i], ids[j] = ids[j], ids[i]
        self.conn.executemany("UPDATE jobs SET position=? WHERE id=?", [(p + 1, jid) for p, jid in enumerate(ids)])
        self.conn.commit()
        return True

    @staticmethod
    def _job(r: sqlite3.Row) -> Job:
        return Job(id=r["id"], name=r["name"], model_id=r["model_id"], status=r["status"], position=r["position"],
                   spec=json.loads(r["spec"]), output_dir=r["output_dir"],
                   created_at=r["created_at"], updated_at=r["updated_at"])

    # ------------------------------------------------------------------- items
    def list_items(self, job_id: int) -> list[Item]:
        rows = self.conn.execute("SELECT * FROM items WHERE job_id=? ORDER BY idx", (job_id,)).fetchall()
        return [Item(**dict(r)) for r in rows]

    def get_item(self, item_id: int) -> Item | None:
        r = self.conn.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
        return Item(**dict(r)) if r else None

    def update_item(self, item_id: int, **fields: Any) -> None:
        if not fields:
            return
        cols = ", ".join(f"{k}=?" for k in fields)
        self.conn.execute(f"UPDATE items SET {cols} WHERE id=?", (*fields.values(), item_id))
        self.conn.commit()

    def append_items(self, job_id: int, items: Iterable[dict]) -> None:
        """Add items at the end of a job (idx continues after the last one)."""
        start = self.conn.execute("SELECT COALESCE(MAX(idx), 0) FROM items WHERE job_id=?", (job_id,)).fetchone()[0]
        self._insert_items(job_id, [{**it, "idx": start + n} for n, it in enumerate(items, start=1)])
        self.conn.execute("UPDATE jobs SET updated_at=? WHERE id=?", (time.time(), job_id))
        self.conn.commit()

    def delete_item(self, item_id: int) -> None:
        self.conn.execute("DELETE FROM items WHERE id=?", (item_id,))
        self.conn.commit()

    def renumber_items(self, job_id: int) -> None:
        """idx 1..n in line_no order (JSON batch jobs: line_no is the XXX of the file name)."""
        ids = [r[0] for r in self.conn.execute(
            "SELECT id FROM items WHERE job_id=? ORDER BY line_no, id", (job_id,)).fetchall()]
        self.conn.executemany("UPDATE items SET idx=? WHERE id=?", [(n, i) for n, i in enumerate(ids, start=1)])
        self.conn.commit()

    def next_queued_item(self, exclude_ids: set[int], installed_models: set[str]) -> Item | None:
        rows = self.conn.execute(
            "SELECT items.* FROM items JOIN jobs ON jobs.id = items.job_id "
            "WHERE items.status='queued' ORDER BY items.priority DESC, jobs.position, items.idx"
        ).fetchall()
        for r in rows:
            if r["id"] in exclude_ids:
                continue
            job = self.get_job(r["job_id"])
            if job and job.model_id in installed_models:
                return Item(**dict(r))
        return None

    def recover_interrupted(self) -> int:
        """Items/jobs that were running when the app closed go back to the queue."""
        cur = self.conn.execute(
            "UPDATE items SET status='queued', progress=0, started_at=NULL WHERE status='running'"
        )
        self.conn.execute("UPDATE jobs SET status='queued' WHERE status='running'")
        self.conn.commit()
        return cur.rowcount
