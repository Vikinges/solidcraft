"""MCP server over stdio for the LinArt CAD tools (no SDK needed: newline-delimited JSON-RPC 2.0).

    python -m linart_cad.mcp_server            # headless design
    LINART_CAD_CONNECT=127.0.0.1:7878 python -m linart_cad.mcp_server   # drive the open app

Add it to an MCP client (LM Studio, Claude Desktop, Open WebUI via mcpo, ...) as command `python`,
args ["-m", "linart_cad.mcp_server"], with this folder on PYTHONPATH.
"""
from __future__ import annotations

import json
import sys

from . import __version__
from .tools import SYSTEM_PROMPT, Cad, tool_specs

PROTOCOL = "2025-06-18"


def _send(msg: dict):
    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _text(result: dict) -> str:
    """Short text first (small models read the top), the full result as JSON after it."""
    head = ("OK: " + result.get("message", "")) if result.get("ok") else ("ERROR: " + result.get("error", ""))
    if result.get("hint"):
        head += "\nHINT: " + result["hint"]
    lines = [head]
    for b in result.get("bodies") or []:
        lines.append("- %s: size %s, min %s, max %s" % (b["name"], b["size"], b["min"], b["max"]))
    return "\n".join(lines)


def main():
    cad = None
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            _send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
            continue
        rid, method, params = req.get("id"), req.get("method"), req.get("params") or {}
        if rid is None:  # a notification
            continue
        try:
            if method == "initialize":
                res = {"protocolVersion": params.get("protocolVersion") or PROTOCOL,
                       "capabilities": {"tools": {"listChanged": False}},
                       "serverInfo": {"name": "linart-cad", "version": __version__},
                       "instructions": SYSTEM_PROMPT}
            elif method == "ping":
                res = {}
            elif method == "tools/list":
                res = {"tools": tool_specs()}
            elif method == "tools/call":
                if cad is None:
                    cad = Cad()
                out = cad.run_tool(params.get("name"), params.get("arguments") or {})
                content = [{"type": "text", "text": _text(out)}]
                if out.get("image_path"):
                    try:
                        import base64
                        with open(out["image_path"], "rb") as f:
                            content.append({"type": "image", "mimeType": "image/png",
                                            "data": base64.b64encode(f.read()).decode()})
                    except OSError:
                        pass
                res = {"content": content, "structuredContent": out, "isError": not out.get("ok")}
            else:
                _send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "unknown method %s" % method}})
                continue
            _send({"jsonrpc": "2.0", "id": rid, "result": res})
        except Exception as e:
            _send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32000, "message": str(e)[:500]}})
    if cad:
        cad.close()


if __name__ == "__main__":
    main()
