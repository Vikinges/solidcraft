"""Talks to the MCP server over stdio like a client would: initialize, list tools, build, screenshot."""
import json
import subprocess
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
p = subprocess.Popen([sys.executable, "-m", "linart_cad.mcp_server"], cwd=root, stdin=subprocess.PIPE,
                     stdout=subprocess.PIPE, text=True, encoding="utf-8")


def rpc(i, method, params=None):
    p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params or {}}) + "\n")
    p.stdin.flush()
    return json.loads(p.stdout.readline())


print(rpc(1, "initialize", {"protocolVersion": "2025-06-18"})["result"]["serverInfo"])
p.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
tools = rpc(2, "tools/list")["result"]["tools"]
print(len(tools), "tools")
r = rpc(3, "tools/call", {"name": "enclosure", "arguments": {"name": "T", "inner_width": 40, "inner_depth": 30,
                                                              "inner_height": 15}})
print(r["result"]["content"][0]["text"])
r = rpc(4, "tools/call", {"name": "screenshot", "arguments": {"view": "isometric", "path": "mcp_test.png"}})
print([c["type"] for c in r["result"]["content"]], r["result"]["content"][0]["text"].splitlines()[0])
r = rpc(5, "tools/call", {"name": "fillet", "arguments": {"body": "nothing", "radius": 1}})
print(r["result"]["isError"], r["result"]["content"][0]["text"].splitlines()[0])
p.stdin.close()
p.wait(timeout=60)
