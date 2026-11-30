"""Export or restore the public static receipts layer (no raw snapshot blobs)."""

from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.store import (  # noqa: E402
    DATA_DIR,
    DB_PATH,
    DIFF_DIR,
    SNAPSHOT_DIR,
    connect,
    insert_diff,
    insert_snapshot,
    upsert_source,
)

DEFAULT_OUT = ROOT / "site" / "receipts"

UA = "SpecReceipt/0.1 (+https://github.com/blickytradezfx/specreceipt)"


def fetch_receipts(base_url: str, dest: Path) -> Path:
    """Download a published receipts tree into dest, then return dest."""
    dest.mkdir(parents=True, exist_ok=True)
    base = base_url.rstrip("/") + "/"

    def get(rel: str) -> bytes:
        url = base + rel.lstrip("/")
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.read()

    index_raw = get("index.json")
    (dest / "index.json").write_bytes(index_raw)
    index = json.loads(index_raw.decode("utf-8"))
    for item in index.get("sources") or []:
        rel = item.get("path")
        if not rel:
            continue
        path = dest / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        rec_raw = get(rel)
        path.write_bytes(rec_raw)
        rec = json.loads(rec_raw.decode("utf-8"))
        for entry in rec.get("history") or []:
            blob = entry.get("blob")
            if blob:
                bpath = dest / blob
                if not bpath.exists():
                    bpath.parent.mkdir(parents=True, exist_ok=True)
                    bpath.write_bytes(get(blob))
        for diff in rec.get("diffs") or []:
            drel = diff.get("path")
            if drel:
                dpath = dest / drel
                if not dpath.exists():
                    dpath.parent.mkdir(parents=True, exist_ok=True)
                    try:
                        dpath.write_bytes(get(drel))
                    except Exception as exc:
                        print(f"skip diff {drel}: {exc}", flush=True)
        time.sleep(0.02)
    try:
        corpus = dest / "corpus"
        corpus.mkdir(exist_ok=True)
        (corpus / "catalog.sqlite").write_bytes(get("corpus/catalog.sqlite"))
    except Exception as exc:
        print(f"no remote catalog.sqlite: {exc}", flush=True)
    print(json.dumps({"ok": True, "dest": str(dest), "sources": len(index.get("sources") or [])}))
    return dest




def _load_text(path: str | None) -> str | None:
    if not path:
        return None
    p = Path(path)
    if not p.exists():
        return None
    return p.read_text(encoding="utf-8", errors="replace")


def export_receipts(out_dir: Path = DEFAULT_OUT, db_path: Path = DB_PATH) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    blobs = out_dir / "blobs"
    sources_dir = out_dir / "sources"
    diffs_dir = out_dir / "diffs"
    corpus = out_dir / "corpus"
    blobs.mkdir(exist_ok=True)
    sources_dir.mkdir(exist_ok=True)
    diffs_dir.mkdir(exist_ok=True)
    corpus.mkdir(exist_ok=True)

    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    written_blobs: set[str] = set()
    index_sources = []

    sources = list(con.execute("SELECT * FROM sources ORDER BY id"))
    for src in sources:
        snaps = list(
            con.execute(
                "SELECT * FROM snapshots WHERE source_id = ? ORDER BY fetched_at ASC, id ASC",
                (src["id"],),
            )
        )
        history = []
        latest_ok = None
        for snap in snaps:
            entry = {
                "snapshot_id": snap["id"],
                "fetched_at": snap["fetched_at"],
                "content_hash": snap["content_hash"],
                "status": snap["status"],
                "http_status": snap["http_status"],
                "content_type": snap["content_type"],
                "byte_count": snap["byte_count"],
                "error": snap["error"],
            }
            if snap["status"] == "ok" and snap["content_hash"]:
                digest = snap["content_hash"]
                blob_rel = f"blobs/{digest}.txt"
                if digest not in written_blobs:
                    text = _load_text(snap["normalized_path"])
                    if text is None:
                        text = _load_text(snap["raw_path"])
                    if text is not None:
                        (out_dir / blob_rel).write_text(text, encoding="utf-8")
                        written_blobs.add(digest)
                if digest in written_blobs or (out_dir / blob_rel).exists():
                    entry["blob"] = blob_rel
                    written_blobs.add(digest)
                latest_ok = entry
            history.append(entry)

        diffs = []
        for diff in con.execute(
            "SELECT * FROM diffs WHERE source_id = ? ORDER BY fetched_at ASC, id ASC",
            (src["id"],),
        ):
            from_h = (diff["from_hash"] or "none")[:12]
            to_h = (diff["to_hash"] or "none")[:12]
            rel = f"diffs/{src['id']}_{from_h}_{to_h}.diff"
            summary = {}
            if diff["summary"]:
                try:
                    summary = json.loads(diff["summary"])
                except json.JSONDecodeError:
                    summary = {"raw": diff["summary"]}
            text = _load_text(diff["diff_path"])
            if text is not None:
                (out_dir / rel).write_text(text, encoding="utf-8")
            diffs.append(
                {
                    "from_snapshot_id": diff["from_snapshot_id"],
                    "to_snapshot_id": diff["to_snapshot_id"],
                    "from_hash": diff["from_hash"],
                    "to_hash": diff["to_hash"],
                    "fetched_at": diff["fetched_at"],
                    "summary": summary,
                    "path": rel if text is not None else None,
                }
            )

        record = {
            "id": src["id"],
            "title": src["title"],
            "kind": src["kind"],
            "url": src["url"],
            "official_source": src["official_source"],
            "notes": src["notes"],
            "latest": latest_ok,
            "history": history,
            "diffs": diffs,
        }
        rel = f"sources/{src['id']}.json"
        (out_dir / rel).write_text(json.dumps(record, indent=2, default=str) + "\n", encoding="utf-8")
        index_sources.append(
            {
                "id": src["id"],
                "title": src["title"],
                "kind": src["kind"],
                "url": src["url"],
                "official_source": src["official_source"],
                "latest_fetched_at": latest_ok["fetched_at"] if latest_ok else None,
                "latest_hash": latest_ok["content_hash"] if latest_ok else None,
                "latest_status": latest_ok["status"] if latest_ok else "none",
                "path": rel,
            }
        )

    stats = {
        "sources": len(sources),
        "sources_with_ok_snapshot": sum(1 for s in index_sources if s["latest_status"] == "ok"),
        "snapshots": con.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0],
        "failed_snapshots": con.execute("SELECT COUNT(*) FROM snapshots WHERE status!='ok'").fetchone()[0],
        "diffs": con.execute("SELECT COUNT(*) FROM diffs").fetchone()[0],
        "blobs": len(written_blobs),
    }
    generated = con.execute("SELECT MAX(fetched_at) FROM snapshots").fetchone()[0]
    index = {
        "generated_at": generated,
        "stats": stats,
        "sources": index_sources,
    }
    (out_dir / "index.json").write_text(json.dumps(index, indent=2) + "\n", encoding="utf-8")

    # Compact catalog for the next CI restore (no raw blobs).
    if Path(db_path).exists():
        dest = corpus / "catalog.sqlite"
        con.close()
        shutil.copy2(db_path, dest)
        # VACUUM a copy after stripping raw/normalized paths? Keep paths; restore rewrites them.
    else:
        con.close()

    manifest = {"ok": True, "out_dir": str(out_dir), "stats": stats}
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(manifest, indent=2))
    return manifest


def restore_receipts(receipts_dir: Path, data_dir: Path = DATA_DIR) -> dict:
    """Rebuild sqlite + normalized snapshot files from a receipts tree."""
    index_path = receipts_dir / "index.json"
    if not index_path.exists():
        raise SystemExit(f"no receipts index at {index_path}")
    data_dir.mkdir(parents=True, exist_ok=True)
    snap_dir = data_dir / "snapshots"
    diff_dir = data_dir / "diffs"
    snap_dir.mkdir(parents=True, exist_ok=True)
    diff_dir.mkdir(parents=True, exist_ok=True)

    db_path = data_dir / "catalog.sqlite"
    seed = receipts_dir / "corpus" / "catalog.sqlite"
    if seed.exists() and not db_path.exists():
        shutil.copy2(seed, db_path)

    # Always rebuild from JSON so paths point at files we actually restore.
    if db_path.exists():
        db_path.unlink()

    # Point store paths at the restore target.
    import server.store as store

    store.DATA_DIR = data_dir
    store.SNAPSHOT_DIR = snap_dir
    store.DIFF_DIR = diff_dir
    store.DB_PATH = db_path

    con = connect(db_path)
    index = json.loads(index_path.read_text(encoding="utf-8"))
    restored_snaps = 0
    restored_diffs = 0
    for item in index.get("sources") or []:
        src_path = receipts_dir / item["path"]
        if not src_path.exists():
            continue
        rec = json.loads(src_path.read_text(encoding="utf-8"))
        upsert_source(
            con,
            {
                "id": rec["id"],
                "url": rec["url"],
                "kind": rec.get("kind") or "unknown",
                "title": rec.get("title"),
                "notes": rec.get("notes"),
                "official_source": rec.get("official_source"),
            },
        )
        id_map: dict[int, int] = {}
        for entry in rec.get("history") or []:
            norm_path = None
            blob_rel = entry.get("blob")
            digest = entry.get("content_hash")
            fetched = entry.get("fetched_at") or "unknown"
            if blob_rel and digest:
                blob = receipts_dir / blob_rel
                if blob.exists():
                    folder = snap_dir / rec["id"] / f"{fetched[:10]}_{digest[:12]}"
                    folder.mkdir(parents=True, exist_ok=True)
                    dest = folder / "normalized.txt"
                    dest.write_text(blob.read_text(encoding="utf-8", errors="replace"), encoding="utf-8")
                    norm_path = str(dest)
            old_id = entry.get("snapshot_id")
            new_id = insert_snapshot(
                con,
                {
                    "source_id": rec["id"],
                    "fetched_at": fetched,
                    "content_hash": digest,
                    "status": entry.get("status") or "unknown",
                    "http_status": entry.get("http_status"),
                    "content_type": entry.get("content_type"),
                    "byte_count": entry.get("byte_count"),
                    "raw_path": None,
                    "normalized_path": norm_path,
                    "error": entry.get("error"),
                },
            )
            if old_id is not None:
                id_map[int(old_id)] = new_id
            restored_snaps += 1
        for diff in rec.get("diffs") or []:
            diff_path = None
            if diff.get("path"):
                src_diff = receipts_dir / diff["path"]
                if src_diff.exists():
                    dest = diff_dir / src_diff.name
                    dest.write_text(src_diff.read_text(encoding="utf-8", errors="replace"), encoding="utf-8")
                    diff_path = str(dest)
            from_old = diff.get("from_snapshot_id")
            to_old = diff.get("to_snapshot_id")
            insert_diff(
                con,
                {
                    "source_id": rec["id"],
                    "from_snapshot_id": id_map.get(from_old) if from_old is not None else None,
                    "to_snapshot_id": id_map.get(to_old) if to_old is not None else 0,
                    "from_hash": diff.get("from_hash"),
                    "to_hash": diff.get("to_hash"),
                    "fetched_at": diff.get("fetched_at"),
                    "diff_path": diff_path,
                    "summary": json.dumps(diff.get("summary") or {}),
                },
            )
            restored_diffs += 1
        con.commit()
    con.close()
    result = {"ok": True, "snapshots": restored_snaps, "diffs": restored_diffs, "db": str(db_path)}
    print(json.dumps(result, indent=2))
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Export or restore the static receipts layer.")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--db", type=Path, default=DB_PATH)
    parser.add_argument("--restore", type=Path, default=None, help="Receipts directory to restore into data/")
    parser.add_argument("--fetch-from", type=str, default=None, help="Download a published receipts base URL, then restore")
    parser.add_argument("--data-dir", type=Path, default=DATA_DIR)
    args = parser.parse_args()
    if args.fetch_from:
        dest = Path("/tmp/prev-receipts")
        fetch_receipts(args.fetch_from, dest)
        restore_receipts(dest, args.data_dir)
    elif args.restore:
        restore_receipts(args.restore, args.data_dir)
    else:
        export_receipts(args.out, args.db)


if __name__ == "__main__":
    main()
