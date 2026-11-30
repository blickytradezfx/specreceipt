"""Stdio MCP server for SpecReceipt receipts (Content-Length framing)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.layer import get_layer  # noqa: E402

PROTOCOL = "2024-11-05"

TOOLS = [
    {
        "name": "what_did_this_say",
        "description": (
            "Return a dated, source-cited receipt of what a public API or MCP "
            "contract said on a given date (or the latest snapshot if date is omitted)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {
                    "type": "string",
                    "description": "Source id or URL from the SpecReceipt allowlist.",
                },
                "date": {
                    "type": "string",
                    "description": "ISO date or timestamp. Latest snapshot if omitted.",
                },
            },
            "required": ["source"],
        },
    },
    {
        "name": "what_changed",
        "description": (
            "Return stored diffs for a source since a date, with citations back to snapshots."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {"type": "string"},
                "since": {
                    "type": "string",
                    "description": "ISO date or timestamp to start from.",
                },
            },
            "required": ["source"],
        },
    },
    {
        "name": "is_this_still_safe_to_call",
        "description": (
            "Receipt of whether a public contract still lists an operation, and whether "
            "the contract text has changed. This is not a production-safety guarantee."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {"type": "string"},
                "operation": {
                    "type": "string",
                    "description": "operationId, HTTP method+path, or MCP tool name.",
                },
            },
            "required": ["source"],
        },
    },
]


def _call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    layer = get_layer()
    try:
        if name == "what_did_this_say":
            return layer.what_did_this_say(arguments.get("source") or "", arguments.get("date"))
        if name == "what_changed":
            return layer.what_changed(arguments.get("source") or "", arguments.get("since"))
        if name == "is_this_still_safe_to_call":
            return layer.is_this_still_safe_to_call(
                arguments.get("source") or "", arguments.get("operation")
            )
        return {"status": "error", "reason": f"unknown tool: {name}"}
    finally:
        layer.close()


def _tool_result(id_, payload: dict[str, Any], is_error: bool = False) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": id_,
        "result": {
            "content": [{"type": "text", "text": json.dumps(payload, indent=2, default=str)}],
            "isError": is_error,
        },
    }


def handle(msg: dict[str, Any]) -> dict[str, Any] | None:
    method = msg.get("method")
    id_ = msg.get("id")
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": id_,
            "result": {
                "protocolVersion": PROTOCOL,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "specreceipt", "version": "0.1.0"},
                "instructions": (
                    "SpecReceipt returns dated receipts of public API and MCP contracts. "
                    "Answers are not safety guarantees."
                ),
            },
        }
    if method in {"notifications/initialized", "notifications/cancelled"}:
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": id_, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": id_, "result": {"tools": TOOLS}}
    if method == "tools/call":
        params = msg.get("params") or {}
        name = params.get("name")
        arguments = params.get("arguments") or {}
        payload = _call(name, arguments)
        is_error = payload.get("status") == "error"
        return _tool_result(id_, payload, is_error=is_error)
    if id_ is not None:
        return {
            "jsonrpc": "2.0",
            "id": id_,
            "error": {"code": -32601, "message": f"method not found: {method}"},
        }
    return None


def write_message(payload: dict[str, Any]) -> None:
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    header = f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii")
    sys.stdout.buffer.write(header + raw)
    sys.stdout.buffer.flush()


def read_message() -> dict[str, Any] | None:
    headers: dict[str, str] = {}
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            return None
        if line in {b"\r\n", b"\n"}:
            break
        try:
            key, value = line.decode("ascii", errors="replace").split(":", 1)
        except ValueError:
            # Fallback: a bare JSON line (useful for local tests).
            text = line.decode("utf-8", errors="replace").strip()
            if text.startswith("{"):
                return json.loads(text)
            continue
        headers[key.strip().lower()] = value.strip()
    length = int(headers.get("content-length") or 0)
    if not length:
        return None
    body = sys.stdin.buffer.read(length)
    if not body:
        return None
    return json.loads(body.decode("utf-8"))


def main() -> None:
    while True:
        try:
            msg = read_message()
        except json.JSONDecodeError:
            continue
        if msg is None:
            break
        reply = handle(msg)
        if reply is not None:
            write_message(reply)


if __name__ == "__main__":
    main()
