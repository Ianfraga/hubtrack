"""Projects, scans and remediation plans in SQLite."""
from __future__ import annotations

import base64
import json
import sqlite3
import threading
import time
import zlib
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, python TEXT, created REAL, plan TEXT DEFAULT '[]');
CREATE TABLE IF NOT EXISTS scans (
  id INTEGER PRIMARY KEY, project INTEGER NOT NULL, created REAL, summary TEXT, data BLOB, files BLOB);
CREATE INDEX IF NOT EXISTS scans_project ON scans (project, id);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
"""


def _pack(value) -> bytes:
    return zlib.compress(json.dumps(value).encode())


def _unpack(blob: bytes):
    return json.loads(zlib.decompress(blob))


class Store:
    def __init__(self, path: Path | str):
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.executescript(SCHEMA)
        if "source" not in {row["name"] for row in self._db.execute("PRAGMA table_info(projects)")}:
            self._db.execute("ALTER TABLE projects ADD COLUMN source TEXT")  # databases from 0.3 and earlier

    def _run(self, sql: str, args=()):
        with self._lock, self._db:
            return self._db.execute(sql, args)

    def _all(self, sql: str, args=()):
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    def save_scan(self, name: str, python: str | None, files: dict[str, bytes], data: dict,
                  project: int | None = None, source: dict | None = None) -> int:
        with self._lock:
            if project is None:
                project = self._run(
                    "INSERT INTO projects (name, python, created) VALUES (?, ?, ?)", (name, python, time.time())
                ).lastrowid
            if source is not None:
                self._run("UPDATE projects SET source = ? WHERE id = ?", (json.dumps(source), project))
            encoded = {p: base64.b64encode(b).decode() for p, b in files.items()}
            self._run(
                "INSERT INTO scans (project, created, summary, data, files) VALUES (?, ?, ?, ?, ?)",
                (project, time.time(), json.dumps(data["summary"]), _pack(data), _pack(encoded)),
            )
            return project

    def projects(self) -> list[dict]:
        rows = self._all(
            """SELECT p.id, p.name, p.source, s.created, s.summary FROM projects p
               JOIN scans s ON s.id = (SELECT MAX(id) FROM scans WHERE project = p.id)
               ORDER BY s.created DESC"""
        )
        return [{**dict(r), "summary": json.loads(r["summary"]), "source": json.loads(r["source"] or "null")} for r in rows]

    def project(self, project: int) -> dict | None:
        rows = self._all("SELECT * FROM projects WHERE id = ?", (project,))
        scans = self._all("SELECT * FROM scans WHERE project = ? ORDER BY id DESC LIMIT 2", (project,))
        if not rows or not scans:
            return None
        files = {p: base64.b64decode(b) for p, b in _unpack(scans[0]["files"]).items()}
        return {
            "id": project, "name": rows[0]["name"], "python": rows[0]["python"],
            "plan": json.loads(rows[0]["plan"]), "scan": _unpack(scans[0]["data"]), "files": files,
            "scan_id": scans[0]["id"], "source": json.loads(rows[0]["source"] or "null"),
            "previous": json.loads(scans[1]["summary"]) if len(scans) > 1 else None,
        }

    def setting(self, key: str, default=None):
        rows = self._all("SELECT value FROM settings WHERE key = ?", (key,))
        return json.loads(rows[0]["value"]) if rows else default

    def set_setting(self, key: str, value) -> None:
        self._run("INSERT OR REPLACE INTO settings VALUES (?, ?)", (key, json.dumps(value)))

    def set_plan(self, project: int, ids: list[str]) -> None:
        self._run("UPDATE projects SET plan = ? WHERE id = ?", (json.dumps(ids), project))

    def delete(self, project: int) -> None:
        self._run("DELETE FROM scans WHERE project = ?", (project,))
        self._run("DELETE FROM projects WHERE id = ?", (project,))
