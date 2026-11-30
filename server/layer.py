"""Local SQLite or public static-receipts backend for queries."""

from __future__ import annotations

import json
import os
import sqlite3
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urljoin, urlparse

from server.collect_ops import extract_ops, extract_ops_from_file
from server.queries import (
    DISCLAIMER,
    catalog as local_catalog,
    is_this_still_safe_to_call as local_safe,
    what_changed as local_changed,
    what_did_this_say as local_say,
)
from server.store import DB_PATH, connect, stats

PUBLIC_RECEIPTS_BASE = "https://blickytradezfx.github.io/specreceipt/receipts"
UA = "SpecReceipt/0.1 (+https://github.com/blickytradezfx/specreceipt)"
TIMEOUT = 20
BODY_LIMIT = 20_000


def receipts_base_from_env() -> Optional[str]:
    if "SPECRECEIPT_RECEIPTS_BASE" in os.environ:
        return os.environ.get("SPECRECEIPT_RECEIPTS_BASE", "").strip()
    return None


def local_has_data(db_path: Path = DB_PATH) -> bool:
    if not db_path.exists():
        return False
    try:
        con = sqlite3.connect(db_path)
        try:
            n = con.execute("SELECT COUNT(*) FROM snapshots WHERE status='ok'").fetchone()[0]
            return n > 0
        finally:
            con.close()
    except sqlite3.Error:
        return False


class LocalLayer:
    def __init__(self, con: sqlite3.Connection) -> None:
        self.con = con
        self.mode = "local"

    def close(self) -> None:
        self.con.close()

    def what_did_this_say(self, source: str, date: Optional[str] = None) -> dict[str, Any]:
        return local_say(self.con, source, date)

    def what_changed(self, source: str, since: Optional[str] = None) -> dict[str, Any]:
        return local_changed(self.con, source, since)

    def is_this_still_safe_to_call(self, source: str, operation: Optional[str] = None) -> dict[str, Any]:
        return local_safe(self.con, source, operation)

    def catalog(self) -> dict[str, Any]:
        result = local_catalog(self.con)
        result["backend"] = "local"
        return result


class RemoteLayer:
    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/") + "/"
        self.mode = "remote"
        self._index: Optional[dict[str, Any]] = None
        self._sources: dict[str, dict[str, Any]] = {}
        self._blobs: dict[str, str] = {}
        is_file = urlparse(self.base).scheme in {"", "file"}
        self._root = Path(urlparse(self.base).path) if is_file or not urlparse(self.base).scheme else None
        if not urlparse(self.base).scheme and not self.base.startswith("/"):
            # relative path
            self._root = Path(base)
        if urlparse(self.base).scheme in {"", "file"} or (self.base.startswith("/") and "://" not in base):
            self._root = Path(urlparse(self.base).path if urlparse(self.base).scheme == "file" else base)

    def close(self) -> None:
        return

    def _get(self, rel: str) -> bytes:
        rel = rel.lstrip("/")
        if self._root is not None:
            path = (self._root / rel).resolve()
            if not str(path).startswith(str(self._root.resolve())):
                raise PermissionError(rel)
            return path.read_bytes()
        url = urljoin(self.base, rel)
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json, text/plain, */*"})
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return resp.read()

    def _get_json(self, rel: str) -> dict[str, Any]:
        return json.loads(self._get(rel).decode("utf-8"))

    def index(self) -> dict[str, Any]:
        if self._index is None:
            self._index = self._get_json("index.json")
        return self._index

    def load_source(self, key: str) -> Optional[dict[str, Any]]:
        key = (key or "").strip()
        if not key:
            return None
        if key in self._sources:
            return self._sources[key]
        idx = self.index()
        match = None
        for item in idx.get("sources") or []:
            if item.get("id") == key or item.get("url") == key:
                match = item
                break
        if match is None:
            lowered = key.lower()
            for item in idx.get("sources") or []:
                if lowered in (item.get("id") or "").lower() or lowered in (item.get("url") or "").lower():
                    match = item
                    break
        if match is None or not match.get("path"):
            return None
        rec = self._get_json(match["path"])
        self._sources[rec["id"]] = rec
        self._sources[key] = rec
        return rec

    def blob(self, rel: str | None) -> Optional[str]:
        if not rel:
            return None
        if rel in self._blobs:
            return self._blobs[rel]
        try:
            text = self._get(rel).decode("utf-8", errors="replace")
        except (OSError, urllib.error.URLError, urllib.error.HTTPError):
            return None
        self._blobs[rel] = text
        return text

    def _clip(self, text: Optional[str]) -> Optional[str]:
        if text is None:
            return None
        if len(text) > BODY_LIMIT:
            return text[:BODY_LIMIT] + "\n… [truncated for API response; full snapshot is in the public receipts archive]"
        return text

    def _entry_on_or_before(self, rec: dict[str, Any], when: Optional[str]) -> Optional[dict[str, Any]]:
        ok_entries = [e for e in rec.get("history") or [] if e.get("status") == "ok" and e.get("content_hash")]
        if not ok_entries:
            return rec.get("latest")
        if not when:
            return rec.get("latest") or ok_entries[-1]
        bound = when
        if len(when) == 10 and when[4] == "-" and when[7] == "-":
            bound = when + "T23:59:59Z"
        chosen = None
        for entry in ok_entries:
            fetched = entry.get("fetched_at") or ""
            if fetched <= bound:
                chosen = entry
        return chosen

    def what_did_this_say(self, source: str, date: Optional[str] = None) -> dict[str, Any]:
        rec = self.load_source(source)
        if not rec:
            return {"status": "not_found", "reason": f"unknown source: {source}", "disclaimer": DISCLAIMER}
        entry = self._entry_on_or_before(rec, date)
        if not entry:
            return {
                "status": "not_found",
                "reason": f"no successful snapshot of {rec['id']} on or before {date or 'now'}",
                "source_id": rec["id"],
                "source_url": rec.get("url"),
                "disclaimer": DISCLAIMER,
            }
        body = self._clip(self.blob(entry.get("blob")))
        return {
            "status": "ok",
            "source_id": rec["id"],
            "title": rec.get("title"),
            "kind": rec.get("kind"),
            "source_url": rec.get("url"),
            "official_source": rec.get("official_source"),
            "fetched_at": entry.get("fetched_at"),
            "content_hash": entry.get("content_hash"),
            "http_status": entry.get("http_status"),
            "content_type": entry.get("content_type"),
            "byte_count": entry.get("byte_count"),
            "citation": {
                "source_url": rec.get("url"),
                "fetched_at": entry.get("fetched_at"),
                "content_hash": entry.get("content_hash"),
                "snapshot_id": entry.get("snapshot_id"),
                "receipts_url": urljoin(self.base, entry["blob"]) if entry.get("blob") else None,
            },
            "body": body,
            "query_date": date,
            "disclaimer": DISCLAIMER,
            "backend": "remote",
        }

    def what_changed(self, source: str, since: Optional[str] = None) -> dict[str, Any]:
        rec = self.load_source(source)
        if not rec:
            return {"status": "not_found", "reason": f"unknown source: {source}", "disclaimer": DISCLAIMER}
        history = [e for e in rec.get("history") or [] if e.get("status") == "ok"]
        start = history[0] if history else rec.get("latest")
        latest = rec.get("latest") or (history[-1] if history else None)
        if not latest:
            return {
                "status": "not_found",
                "reason": f"no successful snapshot of {rec['id']} yet",
                "source_id": rec["id"],
                "disclaimer": DISCLAIMER,
            }
        bound = since or ""
        if since and len(since) == 10 and since[4] == "-" and since[7] == "-":
            bound = since + "T00:00:00Z"
        recorded = []
        for diff in rec.get("diffs") or []:
            fetched = diff.get("fetched_at") or ""
            if bound and fetched < bound:
                continue
            excerpt = None
            if diff.get("path"):
                text = self.blob(diff["path"])
                if text:
                    excerpt = text if len(text) <= 8000 else text[:8000] + "\n… [diff truncated]"
            recorded.append(
                {
                    "fetched_at": diff.get("fetched_at"),
                    "from_hash": diff.get("from_hash"),
                    "to_hash": diff.get("to_hash"),
                    "summary": diff.get("summary") or {},
                    "diff_excerpt": excerpt,
                    "citation": {
                        "source_url": rec.get("url"),
                        "fetched_at": diff.get("fetched_at"),
                        "from_hash": diff.get("from_hash"),
                        "to_hash": diff.get("to_hash"),
                    },
                }
            )
        unchanged = (
            latest
            and start
            and latest.get("content_hash") == start.get("content_hash")
            and not recorded
        )
        return {
            "status": "ok",
            "source_id": rec["id"],
            "title": rec.get("title"),
            "source_url": rec.get("url"),
            "since": since,
            "baseline_snapshot": {
                "snapshot_id": start.get("snapshot_id"),
                "fetched_at": start.get("fetched_at"),
                "content_hash": start.get("content_hash"),
            }
            if start
            else None,
            "latest_snapshot": {
                "snapshot_id": latest.get("snapshot_id"),
                "fetched_at": latest.get("fetched_at"),
                "content_hash": latest.get("content_hash"),
            },
            "unchanged": bool(unchanged),
            "changes": recorded,
            "change_count": len(recorded),
            "disclaimer": DISCLAIMER,
            "backend": "remote",
        }

    def is_this_still_safe_to_call(self, source: str, operation: Optional[str] = None) -> dict[str, Any]:
        rec = self.load_source(source)
        if not rec:
            return {"status": "not_found", "reason": f"unknown source: {source}", "disclaimer": DISCLAIMER}
        history = [e for e in rec.get("history") or [] if e.get("status") == "ok"]
        latest = rec.get("latest") or (history[-1] if history else None)
        first = history[0] if history else latest
        if not latest:
            return {
                "status": "not_found",
                "reason": f"no successful snapshot of {rec['id']} yet",
                "source_id": rec["id"],
                "disclaimer": DISCLAIMER,
            }
        latest_text = self.blob(latest.get("blob")) or ""
        first_text = self.blob(first.get("blob")) if first else ""
        latest_ops = extract_ops(latest_text, rec.get("kind") or "")
        first_ops = extract_ops(first_text or "", rec.get("kind") or "") if first_text else []
        added = sorted(set(latest_ops) - set(first_ops))
        removed = sorted(set(first_ops) - set(latest_ops))
        verdict = "unchanged"
        detail = "The latest snapshot hash matches the first snapshot, or no operation list is available yet."
        if first and first.get("content_hash") != latest.get("content_hash"):
            verdict = "changed"
            detail = "The public contract text has changed since the first snapshot in this archive."
        op_state = None
        if operation:
            op = operation.strip()
            present = any(op == item or op.lower() in item.lower() for item in latest_ops)
            was_present = any(op == item or op.lower() in item.lower() for item in first_ops)
            if present and (not was_present or op not in removed):
                op_state = "present_in_latest"
                if verdict == "unchanged":
                    verdict = "listed"
                    detail = f"Operation {op!r} is still listed in the latest public contract snapshot."
                else:
                    detail = f"Operation {op!r} is still listed, but other parts of the contract have changed."
            elif was_present and not present:
                op_state = "removed"
                verdict = "missing"
                detail = f"Operation {op!r} was listed earlier and is not in the latest snapshot."
            else:
                op_state = "not_listed"
                verdict = "unknown"
                detail = (
                    f"Operation {op!r} was not found in the latest snapshot's operation list. "
                    "It may be named differently, or this source may not expose operations."
                )
        if not latest_ops and not operation:
            if verdict == "unchanged":
                verdict = "listed"
                detail = "We have a current snapshot. This source does not expose a parsed operation list."
        return {
            "status": "ok",
            "verdict": verdict,
            "detail": detail,
            "operation": operation,
            "operation_state": op_state,
            "source_id": rec["id"],
            "title": rec.get("title"),
            "source_url": rec.get("url"),
            "latest": {
                "fetched_at": latest.get("fetched_at"),
                "content_hash": latest.get("content_hash"),
                "snapshot_id": latest.get("snapshot_id"),
            },
            "first_snapshot": {
                "fetched_at": first.get("fetched_at"),
                "content_hash": first.get("content_hash"),
                "snapshot_id": first.get("snapshot_id"),
            }
            if first
            else None,
            "added_operations": added[:50],
            "removed_operations": removed[:50],
            "citation": {
                "source_url": rec.get("url"),
                "fetched_at": latest.get("fetched_at"),
                "content_hash": latest.get("content_hash"),
                "snapshot_id": latest.get("snapshot_id"),
            },
            "disclaimer": DISCLAIMER,
            "backend": "remote",
        }

    def catalog(self) -> dict[str, Any]:
        idx = self.index()
        return {
            "generated_at": idx.get("generated_at"),
            "stats": idx.get("stats") or {},
            "sources": idx.get("sources") or [],
            "backend": "remote",
            "receipts_base": self.base,
        }


def get_layer(con: Optional[sqlite3.Connection] = None):
    if con is not None:
        return LocalLayer(con)
    env = receipts_base_from_env()
    if env:
        return RemoteLayer(env)
    if env == "" and "SPECRECEIPT_RECEIPTS_BASE" in os.environ:
        return LocalLayer(connect())
    if local_has_data():
        return LocalLayer(connect())
    return RemoteLayer(PUBLIC_RECEIPTS_BASE)
