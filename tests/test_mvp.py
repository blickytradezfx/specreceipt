#!/usr/bin/env python3
"""Local tests for the store, HTTP API, and MCP stdio framing."""

from __future__ import annotations

import io
import json
import sys
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from http.server import ThreadingHTTPServer  # noqa: E402
from server.http_api import Handler  # noqa: E402
from server.mcp_stdio import handle, write_message  # noqa: E402
from server.queries import is_this_still_safe_to_call, what_changed, what_did_this_say  # noqa: E402
from server.store import connect, stats  # noqa: E402


def test_catalog_has_ok_snapshots() -> None:
    con = connect()
    try:
        s = stats(con)
        assert s["sources"] >= 100, s
        assert s["sources_with_ok_snapshot"] >= 50, s
    finally:
        con.close()


def test_weather_receipt() -> None:
    con = connect()
    try:
        receipt = what_did_this_say(con, "gov-weather-nws-openapi")
        if receipt.get("status") != "ok":
            # Official URL may have failed; try any ok openapi source.
            from server.store import list_sources, latest_snapshot

            fallback = None
            for src in list_sources(con):
                snap = latest_snapshot(con, src["id"])
                if snap:
                    fallback = src["id"]
                    break
            assert fallback, "no successful snapshots at all"
            receipt = what_did_this_say(con, fallback)
        assert receipt["status"] == "ok"
        assert receipt["content_hash"]
        assert receipt["citation"]["source_url"]
        assert "disclaimer" in receipt
        changed = what_changed(con, receipt["source_id"])
        assert changed["status"] == "ok"
        safe = is_this_still_safe_to_call(con, receipt["source_id"])
        assert safe["status"] == "ok"
        assert safe["verdict"] in {"unchanged", "changed", "listed", "missing", "unknown"}
    finally:
        con.close()




def test_remote_receipts_layer() -> None:
    import tempfile
    from server.layer import RemoteLayer
    from collector.export_receipts import export_receipts

    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "receipts"
        export_receipts(out)
        layer = RemoteLayer(str(out))
        try:
            cat = layer.catalog()
            assert cat["stats"]["sources_with_ok_snapshot"] >= 50, cat["stats"]
            sid = "meta-mcp-registry-openapi"
            receipt = layer.what_did_this_say(sid)
            assert receipt["status"] == "ok", receipt
            assert receipt["content_hash"]
            assert receipt["citation"]["source_url"]
            assert "disclaimer" in receipt
            changed = layer.what_changed(sid)
            assert changed["status"] == "ok"
            safe = layer.is_this_still_safe_to_call(sid)
            assert safe["status"] == "ok"
            assert safe["verdict"] in {"unchanged", "changed", "listed", "missing", "unknown"}
        finally:
            layer.close()


def test_http() -> None:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    time.sleep(0.1)
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as resp:
            data = json.loads(resp.read().decode())
        assert data.get("ok") is True
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as resp:
            html = resp.read().decode()
        assert "SpecReceipt" in html
        assert "coming soon" in html.lower()
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/docs.html", timeout=5) as resp:
            docs = resp.read().decode()
        assert "what_did_this_say" in docs
    finally:
        httpd.shutdown()


def test_mcp_initialize_and_tools() -> None:
    reply = handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}},
        }
    )
    assert reply["result"]["serverInfo"]["name"] == "specreceipt"
    listed = handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    names = {t["name"] for t in listed["result"]["tools"]}
    assert names == {"what_did_this_say", "what_changed", "is_this_still_safe_to_call"}
    buf = io.BytesIO()
    orig = sys.stdout
    class W:
        buffer = buf
        def write(self, *a, **k):
            pass
        def flush(self):
            pass
    # write_message uses sys.stdout.buffer
    sys.stdout = W()  # type: ignore
    sys.stdout.buffer = buf
    try:
        write_message({"ok": True})
    finally:
        sys.stdout = orig
    raw = buf.getvalue()
    assert raw.startswith(b"Content-Length:")
    assert b"\r\n\r\n" in raw


def main() -> None:
    test_catalog_has_ok_snapshots()
    print("ok catalog")
    test_weather_receipt()
    print("ok receipts")
    test_remote_receipts_layer()
    print("ok remote layer")
    test_http()
    print("ok http")
    test_mcp_initialize_and_tools()
    print("ok mcp")
    print("all tests passed")


if __name__ == "__main__":
    main()
