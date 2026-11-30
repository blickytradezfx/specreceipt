"""Daily snapshot collector for public API/MCP specs and docs."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from difflib import unified_diff
from html.parser import HTMLParser
from pathlib import Path
from typing import Optional
from urllib.parse import urljoin, urlparse, quote, urlunsplit, urlsplit
from urllib.robotparser import RobotFileParser

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.store import (  # noqa: E402
    DATA_DIR,
    DIFF_DIR,
    SNAPSHOT_DIR,
    connect,
    insert_diff,
    insert_snapshot,
    latest_snapshot,
    upsert_source,
)

UA = "SpecReceipt/0.1 (+local public-spec corpus; polite daily snapshots)"
MAX_BYTES = 1_500_000
TIMEOUT = 25
DEFAULT_DELAY = 0.8
ALLOWLIST = ROOT / "allowlist" / "sources.json"

def safe_url(url: str) -> str:
    """Re-quote path/query so spaces in directory URLs do not crash urllib."""
    parts = urlsplit(url)
    path = quote(parts.path, safe="/%:@-._~")
    query = quote(parts.query, safe="=&%:@-._~")
    return urlunsplit((parts.scheme, parts.netloc, path, query, parts.fragment))




class TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._skip = 0
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in {"script", "style", "noscript"}:
            self._skip += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "noscript"} and self._skip:
            self._skip -= 1

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        text = re.sub(r"\s+", " ", data).strip()
        if text:
            self.parts.append(text)


class RobotsCache:
    def __init__(self) -> None:
        self._cache: dict[str, Optional[RobotFileParser]] = {}

    def allowed(self, url: str) -> bool:
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"}:
            return False
        origin = f"{parsed.scheme}://{parsed.netloc}"
        if origin not in self._cache:
            rp = RobotFileParser()
            robots_url = urljoin(origin, "/robots.txt")
            try:
                req = urllib.request.Request(robots_url, headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=15) as resp:
                    raw = resp.read(20_000).decode("utf-8", errors="replace")
                rp.parse(raw.splitlines())
                self._cache[origin] = rp
            except Exception:
                # If robots.txt is missing or unreadable, be conservative for HTML
                # pages and permissive for clearly advertised machine specs.
                self._cache[origin] = None
        rp = self._cache[origin]
        if rp is None:
            return True
        return rp.can_fetch(UA, url)


ROBOTS = RobotsCache()


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def normalize(content: bytes, content_type: str, url: str) -> str:
    ctype = (content_type or "").lower()
    text = content.decode("utf-8", errors="replace")
    looks_json = "json" in ctype or url.rstrip("/").endswith(".json") or text.lstrip()[:1] in "{["
    if looks_json:
        try:
            return json.dumps(json.loads(text), sort_keys=True, indent=2, ensure_ascii=False) + "\n"
        except json.JSONDecodeError:
            pass
    if "html" in ctype or text.lstrip()[:15].lower().startswith(("<!doctype", "<html")):
        parser = TextExtractor()
        try:
            parser.feed(text)
            return "\n".join(parser.parts) + "\n"
        except Exception:
            return re.sub(r"\s+", " ", text)
    # YAML or other text: keep stable trailing newline, strip NULs.
    return text.replace("\x00", "").replace("\r\n", "\n")


def extract_ops(normalized: str, kind: str) -> list[str]:
    ops: list[str] = []
    try:
        data = json.loads(normalized)
    except json.JSONDecodeError:
        return ops
    if kind in {"openapi", "docs"} and isinstance(data, dict) and "paths" in data:
        for path, item in (data.get("paths") or {}).items():
            if not isinstance(item, dict):
                continue
            for method, body in item.items():
                if method.startswith("x-") or method in {"parameters", "summary", "description", "servers"}:
                    continue
                if not isinstance(body, dict):
                    continue
                op_id = body.get("operationId") or f"{method.upper()} {path}"
                ops.append(str(op_id))
        return sorted(set(ops))
    if kind == "mcp_manifest" and isinstance(data, dict):
        server = data.get("server") or data
        name = server.get("name")
        if name:
            ops.append(f"server:{name}")
        for tool in server.get("tools") or []:
            if isinstance(tool, dict) and tool.get("name"):
                ops.append(f"tool:{tool['name']}")
        for remote in server.get("remotes") or []:
            if isinstance(remote, dict) and remote.get("url"):
                ops.append(f"remote:{remote['url']}")
        return ops
    return ops


def fetch(url: str) -> tuple[int, str, bytes]:
    req = urllib.request.Request(
        safe_url(url),
        headers={
            "User-Agent": UA,
            "Accept": "application/json, application/yaml, text/yaml, text/plain, text/html;q=0.8, */*;q=0.5",
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        status = getattr(resp, "status", 200) or 200
        ctype = resp.headers.get("Content-Type") or ""
        chunks: list[bytes] = []
        total = 0
        while True:
            piece = resp.read(64_000)
            if not piece:
                break
            total += len(piece)
            if total > MAX_BYTES:
                raise RuntimeError(f"response exceeded {MAX_BYTES} bytes")
            chunks.append(piece)
        return status, ctype, b"".join(chunks)


def snapshot_one(con, src: dict, fetched_at: str) -> dict:
    source_id = src["id"]
    url = src["url"]
    kind = src.get("kind") or "unknown"
    result = {
        "source_id": source_id,
        "fetched_at": fetched_at,
        "content_hash": None,
        "status": "error",
        "http_status": None,
        "content_type": None,
        "byte_count": None,
        "raw_path": None,
        "normalized_path": None,
        "error": None,
    }

    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        result["status"] = "skipped"
        result["error"] = "only http(s) URLs are fetched"
        insert_snapshot(con, result)
        return result

    if kind in {"docs", "changelog"} and urlparse(url).path.endswith((".html", "/", "")):
        if not ROBOTS.allowed(url):
            result["status"] = "skipped"
            result["error"] = "robots.txt disallows this URL for our user-agent"
            insert_snapshot(con, result)
            return result
    elif not ROBOTS.allowed(url):
        # Machine-readable specs advertised as public APIs: if robots blocks, record it and skip.
        result["status"] = "skipped"
        result["error"] = "robots.txt disallows this URL for our user-agent"
        insert_snapshot(con, result)
        return result

    try:
        status, ctype, raw = fetch(url)
    except urllib.error.HTTPError as exc:
        result["http_status"] = exc.code
        result["status"] = "not_found" if exc.code == 404 else "error"
        result["error"] = f"HTTP {exc.code} {exc.reason}"
        insert_snapshot(con, result)
        return result
    except urllib.error.URLError as exc:
        result["status"] = "source_unreachable"
        result["error"] = str(exc.reason if getattr(exc, "reason", None) else exc)
        insert_snapshot(con, result)
        return result
    except Exception as exc:
        result["status"] = "error"
        result["error"] = str(exc)
        insert_snapshot(con, result)
        return result

    digest = sha256_bytes(raw)
    normalized = normalize(raw, ctype, url)
    day = fetched_at[:10]
    folder = SNAPSHOT_DIR / source_id / f"{day}_{digest[:12]}"
    folder.mkdir(parents=True, exist_ok=True)
    raw_path = folder / "raw.bin"
    norm_path = folder / "normalized.txt"
    raw_path.write_bytes(raw)
    norm_path.write_text(normalized, encoding="utf-8")
    (folder / "meta.json").write_text(
        json.dumps(
            {
                "source_id": source_id,
                "url": url,
                "fetched_at": fetched_at,
                "content_hash": digest,
                "http_status": status,
                "content_type": ctype,
                "byte_count": len(raw),
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    result.update(
        {
            "content_hash": digest,
            "status": "ok",
            "http_status": status,
            "content_type": ctype,
            "byte_count": len(raw),
            "raw_path": str(raw_path),
            "normalized_path": str(norm_path),
        }
    )
    prev = latest_snapshot(con, source_id)
    new_id = insert_snapshot(con, result)

    if prev and prev["content_hash"] and prev["content_hash"] != digest:
        old_text = ""
        if prev["normalized_path"] and Path(prev["normalized_path"]).exists():
            old_text = Path(prev["normalized_path"]).read_text(encoding="utf-8", errors="replace")
        diff_lines = list(
            unified_diff(
                old_text.splitlines(),
                normalized.splitlines(),
                fromfile=f"{source_id}@{prev['fetched_at']}",
                tofile=f"{source_id}@{fetched_at}",
                lineterm="",
            )
        )
        # Keep diffs bounded.
        if len(diff_lines) > 4000:
            diff_lines = diff_lines[:4000] + ["… [diff truncated]"]
        diff_text = "\n".join(diff_lines) + "\n"
        diff_path = DIFF_DIR / f"{source_id}_{prev['id']}_{new_id}.diff"
        diff_path.write_text(diff_text, encoding="utf-8")
        old_ops = extract_ops(old_text, kind) if old_text else []
        new_ops = extract_ops(normalized, kind)
        added = sorted(set(new_ops) - set(old_ops))
        removed = sorted(set(old_ops) - set(new_ops))
        summary = {
            "added_operations": added[:50],
            "removed_operations": removed[:50],
            "added_count": len(added),
            "removed_count": len(removed),
            "line_count": len(diff_lines),
        }
        insert_diff(
            con,
            {
                "source_id": source_id,
                "from_snapshot_id": prev["id"],
                "to_snapshot_id": new_id,
                "from_hash": prev["content_hash"],
                "to_hash": digest,
                "fetched_at": fetched_at,
                "diff_path": str(diff_path),
                "summary": json.dumps(summary),
            },
        )
        result["changed"] = True
        result["summary"] = summary
    else:
        result["changed"] = False
    return result


def load_allowlist(path: Path = ALLOWLIST) -> list[dict]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    return payload["sources"] if isinstance(payload, dict) and "sources" in payload else payload


def needs_snapshot(con, src: dict, retry_failed: bool) -> bool:
    if not retry_failed:
        return True
    row = latest_snapshot(con, src["id"])
    return row is None


def run(
    delay: float = DEFAULT_DELAY,
    limit: Optional[int] = None,
    retry_failed: bool = False,
) -> dict:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    sources = load_allowlist()
    fetched_at = now_iso()
    con = connect()
    ok = fail = skipped = changed = 0
    results = []
    try:
        # Always upsert the current allowlist so URL/title fixes are stored,
        # then optionally skip sources that already have an ok snapshot.
        pending = []
        for src in sources:
            upsert_source(con, src)
            if needs_snapshot(con, src, retry_failed):
                pending.append(src)
        con.commit()
        if limit:
            pending = pending[:limit]
        sources = pending
        for i, src in enumerate(sources, 1):
            print(f"[{i}/{len(sources)}] {src['id']} {src['url']}", flush=True)
            row = snapshot_one(con, src, fetched_at)
            con.commit()
            results.append(
                {
                    "id": src["id"],
                    "status": row["status"],
                    "http_status": row.get("http_status"),
                    "hash": row.get("content_hash"),
                    "changed": row.get("changed"),
                    "error": row.get("error"),
                }
            )
            if row["status"] == "ok":
                ok += 1
                if row.get("changed"):
                    changed += 1
            elif row["status"] == "skipped":
                skipped += 1
            else:
                fail += 1
                print(f"    -> {row['status']}: {row.get('error')}", flush=True)
            if i < len(sources):
                time.sleep(delay)
        summary = {
            "fetched_at": fetched_at,
            "total": len(sources),
            "ok": ok,
            "failed": fail,
            "skipped": skipped,
            "changed": changed,
        }
        log_path = DATA_DIR / "logs"
        log_path.mkdir(parents=True, exist_ok=True)
        (log_path / f"run-{fetched_at.replace(':','')}.json").write_text(
            json.dumps({"summary": summary, "results": results}, indent=2) + "\n",
            encoding="utf-8",
        )
        print(json.dumps(summary, indent=2), flush=True)
        return summary
    finally:
        con.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Snapshot allowlisted public specs.")
    parser.add_argument("--delay", type=float, default=DEFAULT_DELAY)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument(
        "--retry-failed",
        action="store_true",
        help="Only fetch allowlist sources that do not yet have an ok snapshot.",
    )
    args = parser.parse_args()
    run(delay=args.delay, limit=args.limit, retry_failed=args.retry_failed)


if __name__ == "__main__":
    main()
