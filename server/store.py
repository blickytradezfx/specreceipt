"""SQLite catalog for SpecReceipt snapshots and diffs."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
SNAPSHOT_DIR = DATA_DIR / "snapshots"
DIFF_DIR = DATA_DIR / "diffs"
DB_PATH = DATA_DIR / "catalog.sqlite"


def connect(db_path: Path = DB_PATH) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
    DIFF_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS sources (
            id TEXT PRIMARY KEY,
            url TEXT NOT NULL,
            kind TEXT NOT NULL,
            title TEXT,
            notes TEXT,
            official_source TEXT
        );
        CREATE TABLE IF NOT EXISTS snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_id TEXT NOT NULL,
            fetched_at TEXT NOT NULL,
            content_hash TEXT,
            status TEXT NOT NULL,
            http_status INTEGER,
            content_type TEXT,
            byte_count INTEGER,
            raw_path TEXT,
            normalized_path TEXT,
            error TEXT,
            FOREIGN KEY (source_id) REFERENCES sources(id)
        );
        CREATE TABLE IF NOT EXISTS diffs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_id TEXT NOT NULL,
            from_snapshot_id INTEGER,
            to_snapshot_id INTEGER NOT NULL,
            from_hash TEXT,
            to_hash TEXT,
            fetched_at TEXT NOT NULL,
            diff_path TEXT,
            summary TEXT,
            FOREIGN KEY (source_id) REFERENCES sources(id)
        );
        CREATE INDEX IF NOT EXISTS idx_snap_source_time
            ON snapshots(source_id, fetched_at);
        CREATE INDEX IF NOT EXISTS idx_diff_source_time
            ON diffs(source_id, fetched_at);
        """
    )
    return con


def upsert_source(con: sqlite3.Connection, src: dict[str, Any]) -> None:
    con.execute(
        """
        INSERT INTO sources (id, url, kind, title, notes, official_source)
        VALUES (:id, :url, :kind, :title, :notes, :official_source)
        ON CONFLICT(id) DO UPDATE SET
            url=excluded.url,
            kind=excluded.kind,
            title=excluded.title,
            notes=excluded.notes,
            official_source=excluded.official_source
        """,
        {
            "id": src["id"],
            "url": src["url"],
            "kind": src.get("kind") or "unknown",
            "title": src.get("title"),
            "notes": src.get("notes"),
            "official_source": src.get("official_source"),
        },
    )


def latest_snapshot(con: sqlite3.Connection, source_id: str) -> Optional[sqlite3.Row]:
    return con.execute(
        """
        SELECT * FROM snapshots
        WHERE source_id = ? AND status = 'ok'
        ORDER BY fetched_at DESC, id DESC
        LIMIT 1
        """,
        (source_id,),
    ).fetchone()


def snapshot_at_or_before(
    con: sqlite3.Connection, source_id: str, when: str
) -> Optional[sqlite3.Row]:
    return con.execute(
        """
        SELECT * FROM snapshots
        WHERE source_id = ? AND status = 'ok' AND fetched_at <= ?
        ORDER BY fetched_at DESC, id DESC
        LIMIT 1
        """,
        (source_id, when),
    ).fetchone()


def first_ok_snapshot(con: sqlite3.Connection, source_id: str) -> Optional[sqlite3.Row]:
    return con.execute(
        """
        SELECT * FROM snapshots
        WHERE source_id = ? AND status = 'ok'
        ORDER BY fetched_at ASC, id ASC
        LIMIT 1
        """,
        (source_id,),
    ).fetchone()


def insert_snapshot(con: sqlite3.Connection, row: dict[str, Any]) -> int:
    cur = con.execute(
        """
        INSERT INTO snapshots (
            source_id, fetched_at, content_hash, status, http_status,
            content_type, byte_count, raw_path, normalized_path, error
        ) VALUES (
            :source_id, :fetched_at, :content_hash, :status, :http_status,
            :content_type, :byte_count, :raw_path, :normalized_path, :error
        )
        """,
        row,
    )
    return int(cur.lastrowid)


def insert_diff(con: sqlite3.Connection, row: dict[str, Any]) -> int:
    cur = con.execute(
        """
        INSERT INTO diffs (
            source_id, from_snapshot_id, to_snapshot_id, from_hash, to_hash,
            fetched_at, diff_path, summary
        ) VALUES (
            :source_id, :from_snapshot_id, :to_snapshot_id, :from_hash, :to_hash,
            :fetched_at, :diff_path, :summary
        )
        """,
        row,
    )
    return int(cur.lastrowid)


def get_source(con: sqlite3.Connection, source_id: str) -> Optional[sqlite3.Row]:
    return con.execute("SELECT * FROM sources WHERE id = ?", (source_id,)).fetchone()


def find_source(con: sqlite3.Connection, key: str) -> Optional[sqlite3.Row]:
    row = get_source(con, key)
    if row:
        return row
    return con.execute(
        "SELECT * FROM sources WHERE url = ? OR id LIKE ?",
        (key, f"%{key}%"),
    ).fetchone()


def list_sources(con: sqlite3.Connection) -> list[sqlite3.Row]:
    return list(con.execute("SELECT * FROM sources ORDER BY id"))


def diffs_since(
    con: sqlite3.Connection, source_id: str, since: str
) -> list[sqlite3.Row]:
    return list(
        con.execute(
            """
            SELECT * FROM diffs
            WHERE source_id = ? AND fetched_at >= ?
            ORDER BY fetched_at ASC, id ASC
            """,
            (source_id, since),
        )
    )


def receipt_from_snapshot(
    con: sqlite3.Connection, source: sqlite3.Row, snap: sqlite3.Row
) -> dict[str, Any]:
    body = None
    path = snap["normalized_path"] or snap["raw_path"]
    if path and Path(path).exists():
        text = Path(path).read_text(encoding="utf-8", errors="replace")
        if len(text) > 20_000:
            body = text[:20_000] + "\n… [truncated for API response; full snapshot is on disk]"
        else:
            body = text
    return {
        "source_id": source["id"],
        "title": source["title"],
        "kind": source["kind"],
        "source_url": source["url"],
        "official_source": source["official_source"],
        "fetched_at": snap["fetched_at"],
        "content_hash": snap["content_hash"],
        "status": snap["status"],
        "http_status": snap["http_status"],
        "content_type": snap["content_type"],
        "byte_count": snap["byte_count"],
        "citation": {
            "source_url": source["url"],
            "fetched_at": snap["fetched_at"],
            "content_hash": snap["content_hash"],
            "snapshot_id": snap["id"],
        },
        "body": body,
    }


def stats(con: sqlite3.Connection) -> dict[str, Any]:
    n_src = con.execute("SELECT COUNT(*) FROM sources").fetchone()[0]
    n_ok = con.execute(
        "SELECT COUNT(DISTINCT source_id) FROM snapshots WHERE status='ok'"
    ).fetchone()[0]
    n_fail = con.execute(
        "SELECT COUNT(*) FROM snapshots WHERE status!='ok'"
    ).fetchone()[0]
    n_snap = con.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0]
    n_diff = con.execute("SELECT COUNT(*) FROM diffs").fetchone()[0]
    return {
        "sources": n_src,
        "sources_with_ok_snapshot": n_ok,
        "snapshots": n_snap,
        "failed_snapshots": n_fail,
        "diffs": n_diff,
    }
