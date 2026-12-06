#!/usr/bin/env python3
"""Persistent SQLite state machine for the Autonomous Stream Production Agent.

Tracks recordings across 13 lifecycle states, prevents duplicate processing using
a fast content+metadata fingerprint, and allows clean crash/reboot recovery.
"""
import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

STATES = (
    "DETECTADA",
    "ESPERANDO_FINALIZACION",
    "SINCRONIZANDO",
    "SINCRONIZADA",
    "TRANSCRIBIENDO",
    "ANALIZANDO",
    "ESPERANDO_CONFIRMACION",
    "SEGMENTANDO",
    "EDITANDO",
    "GENERANDO_METADATOS",
    "SUBIENDO_YOUTUBE",
    "VERIFICANDO",
    "COMPLETADA",
    "ERROR",
)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def compute_fingerprint(file_path: Path) -> str:
    """Fast unique fingerprint: SHA-256 of first 4MB + last 4MB + file size + filename."""
    st = file_path.stat()
    size = st.st_size
    h = hashlib.sha256()
    h.update(f"{file_path.name}|{size}|".encode("utf-8"))
    chunk = 4 * 1024 * 1024
    with file_path.open("rb") as f:
        h.update(f.read(chunk))
        if size > chunk:
            f.seek(max(0, size - chunk))
            h.update(f.read(chunk))
    return h.hexdigest()


class StateDB:
    def __init__(self, db_path: str = "agent/state.db"):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_schema(self):
        with self._conn() as c:
            c.executescript("""
            CREATE TABLE IF NOT EXISTS recordings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fingerprint TEXT UNIQUE NOT NULL,
                file_path TEXT NOT NULL,
                file_name TEXT NOT NULL,
                file_size INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                duration_sec REAL DEFAULT 0,
                state TEXT NOT NULL,
                calendar_channel TEXT,
                detected_channel TEXT,
                channel_confirmed INTEGER DEFAULT 0,
                drive_synced INTEGER DEFAULT 0,
                drive_file_id TEXT,
                transcript_path TEXT,
                analysis_json TEXT,
                last_error TEXT,
                failed_stage TEXT,
                retry_count INTEGER DEFAULT 0,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS segments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                recording_id INTEGER NOT NULL REFERENCES recordings(id),
                segment_index INTEGER NOT NULL,
                topic_name TEXT NOT NULL,
                start_sec REAL NOT NULL,
                end_sec REAL NOT NULL,
                hook_start_sec REAL,
                hook_end_sec REAL,
                final_duration_sec REAL,
                edited_path TEXT,
                edit_log_json TEXT,
                title TEXT,
                description TEXT,
                tags_json TEXT,
                channel_key TEXT,
                state TEXT NOT NULL DEFAULT 'PENDIENTE',
                youtube_video_id TEXT,
                youtube_url TEXT,
                privacy_verified TEXT,
                last_error TEXT,
                updated_at TEXT NOT NULL,
                UNIQUE(recording_id, segment_index)
            );

            CREATE TABLE IF NOT EXISTS event_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                level TEXT NOT NULL,
                recording_id INTEGER,
                stage TEXT,
                message TEXT NOT NULL
            );
            """)

    def log_event(self, level: str, message: str, recording_id: Optional[int] = None, stage: Optional[str] = None):
        with self._conn() as c:
            c.execute(
                "INSERT INTO event_logs (ts, level, recording_id, stage, message) VALUES (?, ?, ?, ?, ?)",
                (utc_now(), level, recording_id, stage, message),
            )

    def get_by_fingerprint(self, fp: str) -> Optional[Dict[str, Any]]:
        with self._conn() as c:
            row = c.execute("SELECT * FROM recordings WHERE fingerprint = ?", (fp,)).fetchone()
            return dict(row) if row else None

    def get_by_path(self, path: str) -> Optional[Dict[str, Any]]:
        with self._conn() as c:
            row = c.execute("SELECT * FROM recordings WHERE file_path = ?", (path,)).fetchone()
            return dict(row) if row else None

    def register_recording(
        self,
        file_path: Path,
        duration_sec: float,
        calendar_channel: Optional[str],
        fingerprint: Optional[str] = None,
    ) -> Optional[int]:
        fp = fingerprint or compute_fingerprint(file_path)
        existing = self.get_by_fingerprint(fp)
        if existing:
            return None  # Duplicate prevented
        st = file_path.stat()
        now = utc_now()
        with self._conn() as c:
            cur = c.execute(
                """INSERT INTO recordings
                (fingerprint, file_path, file_name, file_size, created_at, duration_sec,
                 state, calendar_channel, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, 'DETECTADA', ?, ?)""",
                (fp, str(file_path.resolve()), file_path.name, st.st_size, now, duration_sec, calendar_channel, now),
            )
            rec_id = cur.lastrowid
        self.log_event("INFO", f"Grabación registrada: {file_path.name} ({duration_sec:.1f}s)", rec_id, "DETECTADA")
        return rec_id

    def update_recording(self, rec_id: int, **fields):
        if "state" in fields and fields["state"] not in STATES:
            raise ValueError(f"Estado inválido: {fields['state']}")
        fields["updated_at"] = utc_now()
        cols = ", ".join(f"{k} = ?" for k in fields)
        vals = list(fields.values()) + [rec_id]
        with self._conn() as c:
            c.execute(f"UPDATE recordings SET {cols} WHERE id = ?", vals)

    def mark_error(self, rec_id: int, stage: str, err: str):
        with self._conn() as c:
            c.execute(
                """UPDATE recordings
                   SET state='ERROR', failed_stage=?, last_error=?, retry_count=retry_count+1, updated_at=?
                   WHERE id=?""",
                (stage, err, utc_now(), rec_id),
            )
        self.log_event("ERROR", f"[{stage}] {err}", rec_id, stage)

    def list_pending_recordings(self) -> List[Dict[str, Any]]:
        """Return all recordings not yet COMPLETADA and not blocked waiting for user confirmation."""
        with self._conn() as c:
            rows = c.execute(
                "SELECT * FROM recordings WHERE state NOT IN ('COMPLETADA', 'ESPERANDO_CONFIRMACION') ORDER BY id ASC"
            ).fetchall()
            return [dict(r) for r in rows]

    def upsert_segment(self, recording_id: int, segment_index: int, **fields) -> int:
        fields["updated_at"] = utc_now()
        with self._conn() as c:
            row = c.execute(
                "SELECT id FROM segments WHERE recording_id=? AND segment_index=?",
                (recording_id, segment_index),
            ).fetchone()
            if row:
                cols = ", ".join(f"{k} = ?" for k in fields)
                c.execute(f"UPDATE segments SET {cols} WHERE id = ?", list(fields.values()) + [row["id"]])
                return row["id"]
            fields["recording_id"] = recording_id
            fields["segment_index"] = segment_index
            cols = ", ".join(fields.keys())
            qs = ", ".join("?" for _ in fields)
            cur = c.execute(f"INSERT INTO segments ({cols}) VALUES ({qs})", list(fields.values()))
            return cur.lastrowid

    def get_segments(self, recording_id: int) -> List[Dict[str, Any]]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT * FROM segments WHERE recording_id=? ORDER BY segment_index ASC",
                (recording_id,),
            ).fetchall()
            return [dict(r) for r in rows]
