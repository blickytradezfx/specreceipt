"""Parse operation names out of a normalized snapshot file."""

from __future__ import annotations

import json
from pathlib import Path


def extract_ops(normalized: str, kind: str) -> list[str]:
    ops: list[str] = []
    try:
        data = json.loads(normalized)
    except json.JSONDecodeError:
        return ops
    if not isinstance(data, dict):
        return ops
    if "paths" in data:
        for path, item in (data.get("paths") or {}).items():
            if not isinstance(item, dict):
                continue
            for method, body in item.items():
                if method.startswith("x-") or method in {
                    "parameters",
                    "summary",
                    "description",
                    "servers",
                }:
                    continue
                if not isinstance(body, dict):
                    continue
                op_id = body.get("operationId") or f"{method.upper()} {path}"
                ops.append(str(op_id))
        return sorted(set(ops))
    server = data.get("server") or data
    if isinstance(server, dict) and (kind == "mcp_manifest" or "name" in server and "remotes" in server or "packages" in server):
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


def extract_ops_from_file(path: str | None, kind: str) -> list[str]:
    if not path or not Path(path).exists():
        return []
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    return extract_ops(text, kind)
