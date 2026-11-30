"""Query helpers for receipts: what was said, what changed, is it still listed."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from server.collect_ops import extract_ops_from_file
from server.store import (
    diffs_since,
    find_source,
    first_ok_snapshot,
    get_source,
    latest_snapshot,
    list_sources,
    receipt_from_snapshot,
    snapshot_at_or_before,
    stats,
)

DISCLAIMER = (
    "This is a receipt of what a public contract said when we last fetched it. "
    "It is not a guarantee that a call is safe in production, that the vendor "
    "will honor the contract, or that every breaking change was visible in the spec."
)


def _parse_date(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    value = value.strip()
    if not value:
        return None
    if len(value) == 10 and value[4] == "-" and value[7] == "-":
        return value + "T23:59:59Z"
    return value


def resolve_source(con, key: str):
    if not key:
        return None
    return find_source(con, key.strip())


def what_did_this_say(con, source: str, date: Optional[str] = None) -> dict[str, Any]:
    src = resolve_source(con, source)
    if not src:
        return {"status": "not_found", "reason": f"unknown source: {source}", "disclaimer": DISCLAIMER}
    when = _parse_date(date)
    if when:
        snap = snapshot_at_or_before(con, src["id"], when)
        if not snap:
            return {
                "status": "not_found",
                "reason": f"no successful snapshot of {src['id']} on or before {when}",
                "source_id": src["id"],
                "source_url": src["url"],
                "disclaimer": DISCLAIMER,
            }
    else:
        snap = latest_snapshot(con, src["id"])
        if not snap:
            return {
                "status": "not_found",
                "reason": f"no successful snapshot of {src['id']} yet",
                "source_id": src["id"],
                "source_url": src["url"],
                "disclaimer": DISCLAIMER,
            }
    receipt = receipt_from_snapshot(con, src, snap)
    receipt["query_date"] = date
    receipt["disclaimer"] = DISCLAIMER
    receipt["status"] = "ok"
    return receipt


def what_changed(con, source: str, since: Optional[str] = None) -> dict[str, Any]:
    src = resolve_source(con, source)
    if not src:
        return {"status": "not_found", "reason": f"unknown source: {source}", "disclaimer": DISCLAIMER}
    since_ts = _parse_date(since) or "0000-01-01T00:00:00Z"
    # If since is a date, compare from the snapshot at that date to latest.
    start = snapshot_at_or_before(con, src["id"], since_ts) if since else first_ok_snapshot(con, src["id"])
    latest = latest_snapshot(con, src["id"])
    if not latest:
        return {
            "status": "not_found",
            "reason": f"no successful snapshot of {src['id']} yet",
            "source_id": src["id"],
            "disclaimer": DISCLAIMER,
        }
    recorded = []
    for row in diffs_since(con, src["id"], since_ts if since else "0000-01-01T00:00:00Z"):
        summary = {}
        if row["summary"]:
            try:
                summary = json.loads(row["summary"])
            except json.JSONDecodeError:
                summary = {"raw": row["summary"]}
        excerpt = None
        if row["diff_path"] and Path(row["diff_path"]).exists():
            text = Path(row["diff_path"]).read_text(encoding="utf-8", errors="replace")
            excerpt = text if len(text) < 12_000 else text[:12_000] + "\n… [truncated]"
        recorded.append(
            {
                "fetched_at": row["fetched_at"],
                "from_hash": row["from_hash"],
                "to_hash": row["to_hash"],
                "from_snapshot_id": row["from_snapshot_id"],
                "to_snapshot_id": row["to_snapshot_id"],
                "summary": summary,
                "diff_excerpt": excerpt,
                "citation": {
                    "source_url": src["url"],
                    "fetched_at": row["fetched_at"],
                    "content_hash": row["to_hash"],
                },
            }
        )
    unchanged = latest and start and latest["content_hash"] == start["content_hash"] and not recorded
    return {
        "status": "ok",
        "source_id": src["id"],
        "title": src["title"],
        "source_url": src["url"],
        "since": since,
        "baseline_snapshot": {
            "snapshot_id": start["id"],
            "fetched_at": start["fetched_at"],
            "content_hash": start["content_hash"],
        }
        if start
        else None,
        "latest_snapshot": {
            "snapshot_id": latest["id"],
            "fetched_at": latest["fetched_at"],
            "content_hash": latest["content_hash"],
        },
        "unchanged": bool(unchanged),
        "changes": recorded,
        "change_count": len(recorded),
        "disclaimer": DISCLAIMER,
    }


def is_this_still_safe_to_call(
    con, source: str, operation: Optional[str] = None
) -> dict[str, Any]:
    src = resolve_source(con, source)
    if not src:
        return {"status": "not_found", "reason": f"unknown source: {source}", "disclaimer": DISCLAIMER}
    latest = latest_snapshot(con, src["id"])
    if not latest:
        return {
            "status": "not_found",
            "reason": f"no successful snapshot of {src['id']} yet",
            "source_id": src["id"],
            "disclaimer": DISCLAIMER,
        }
    first = first_ok_snapshot(con, src["id"])
    latest_ops = extract_ops_from_file(latest["normalized_path"], src["kind"])
    first_ops = extract_ops_from_file(first["normalized_path"], src["kind"]) if first else []
    added = sorted(set(latest_ops) - set(first_ops))
    removed = sorted(set(first_ops) - set(latest_ops))
    verdict = "unchanged"
    detail = "The latest snapshot hash matches the first snapshot, or no operation list is available yet."
    if first and first["content_hash"] != latest["content_hash"]:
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
                detail = (
                    f"Operation {op!r} is still listed, but other parts of the contract have changed."
                )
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
        "source_id": src["id"],
        "title": src["title"],
        "source_url": src["url"],
        "latest": {
            "fetched_at": latest["fetched_at"],
            "content_hash": latest["content_hash"],
            "snapshot_id": latest["id"],
        },
        "first_snapshot": {
            "fetched_at": first["fetched_at"],
            "content_hash": first["content_hash"],
            "snapshot_id": first["id"],
        }
        if first
        else None,
        "added_operations": added[:50],
        "removed_operations": removed[:50],
        "citation": {
            "source_url": src["url"],
            "fetched_at": latest["fetched_at"],
            "content_hash": latest["content_hash"],
            "snapshot_id": latest["id"],
        },
        "disclaimer": DISCLAIMER,
    }


def catalog(con) -> dict[str, Any]:
    rows = []
    for src in list_sources(con):
        latest = latest_snapshot(con, src["id"])
        rows.append(
            {
                "id": src["id"],
                "title": src["title"],
                "kind": src["kind"],
                "url": src["url"],
                "latest_fetched_at": latest["fetched_at"] if latest else None,
                "latest_hash": latest["content_hash"] if latest else None,
                "latest_status": latest["status"] if latest else "none",
            }
        )
    return {"generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "stats": stats(con), "sources": rows}
