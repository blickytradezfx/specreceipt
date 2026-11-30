"""Small HTTP API and static site for SpecReceipt."""

from __future__ import annotations

import argparse
import json
import mimetypes
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.layer import get_layer  # noqa: E402

SITE = ROOT / "site"


def _json(handler: BaseHTTPRequestHandler, code: int, payload: dict) -> None:
    body = json.dumps(payload, indent=2, default=str).encode("utf-8") + b"\n"
    handler.send_response(code)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Access-Control-Allow-Origin", "*")
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    handler.wfile.write(body)


def _params(handler: BaseHTTPRequestHandler) -> dict:
    parsed = urlparse(handler.path)
    q = {k: v[0] if v else "" for k, v in parse_qs(parsed.query).items()}
    length = int(handler.headers.get("Content-Length") or 0)
    if length and handler.command == "POST":
        raw = handler.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
            if isinstance(data, dict):
                for k, v in data.items():
                    if v is not None and k not in q:
                        q[k] = v
        except json.JSONDecodeError:
            pass
    return q


class Handler(BaseHTTPRequestHandler):
    server_version = "SpecReceipt/0.1"

    def log_message(self, fmt: str, *args) -> None:
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_POST(self) -> None:  # noqa: N802
        self.do_GET()

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        if path in {"/v1/what_did_this_say", "/what_did_this_say"}:
            p = _params(self)
            layer = get_layer()
            try:
                result = layer.what_did_this_say(p.get("source") or p.get("url") or "", p.get("date"))
            finally:
                layer.close()
            _json(self, 200 if result.get("status") == "ok" else 404, result)
            return
        if path in {"/v1/what_changed", "/what_changed"}:
            p = _params(self)
            layer = get_layer()
            try:
                result = layer.what_changed(p.get("source") or p.get("url") or "", p.get("since"))
            finally:
                layer.close()
            _json(self, 200 if result.get("status") == "ok" else 404, result)
            return
        if path in {"/v1/is_this_still_safe_to_call", "/is_this_still_safe_to_call"}:
            p = _params(self)
            layer = get_layer()
            try:
                result = layer.is_this_still_safe_to_call(
                    p.get("source") or p.get("url") or "", p.get("operation")
                )
            finally:
                layer.close()
            _json(self, 200 if result.get("status") == "ok" else 404, result)
            return
        if path in {"/v1/sources", "/sources"}:
            layer = get_layer()
            try:
                result = layer.catalog()
            finally:
                layer.close()
            _json(self, 200, result)
            return
        if path in {"/health", "/v1/health"}:
            layer = get_layer()
            try:
                result = dict(layer.catalog().get("stats") or {})
                result["backend"] = layer.mode
            finally:
                layer.close()
            result["ok"] = True
            _json(self, 200, result)
            return
        self._serve_static(path)

    def _serve_static(self, path: str) -> None:
        if path == "/":
            file_path = SITE / "index.html"
        else:
            rel = path.lstrip("/")
            file_path = (SITE / rel).resolve()
            if not str(file_path).startswith(str(SITE.resolve())):
                _json(self, 403, {"status": "error", "reason": "forbidden"})
                return
        if file_path.is_dir():
            file_path = file_path / "index.html"
        if not file_path.exists():
            _json(self, 404, {"status": "not_found", "reason": "no such path"})
            return
        data = file_path.read_bytes()
        ctype = mimetypes.guess_type(str(file_path))[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    args = parser.parse_args()
    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"SpecReceipt HTTP on http://{args.host}:{args.port}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped", flush=True)
        httpd.server_close()


if __name__ == "__main__":
    main()
