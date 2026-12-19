"""Let a local model (LM Studio, Ollama, llama.cpp server: any OpenAI-compatible endpoint) build a part.

    python agent_local.py "a 60x40x20 mm enclosure for an ESP32 with a USB-C hole on the left"
    python agent_local.py --model openai/gpt-oss-20b --url http://127.0.0.1:1234/v1 "..."
    python agent_local.py --bench            # run the benchmark tasks in bench_tasks.json

The model only sees the LinArt CAD tools (about 25, flat arguments). Every tool result goes back
as a short text: OK/ERROR, the message and the list of bodies with their sizes and corners.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
from linart_cad import SYSTEM_PROMPT, Cad, openai_tools  # noqa: E402
from linart_cad.mcp_server import _text  # noqa: E402

HERE = Path(__file__).resolve().parent
try:  # models answer with any Unicode; a redirected Windows console would choke on it
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def chat(url, model, messages, tools, temperature=0.2, timeout=600):
    r = requests.post(url.rstrip("/") + "/chat/completions", timeout=timeout, json={
        "model": model, "messages": messages, "tools": tools, "tool_choice": "auto",
        "temperature": temperature, "max_tokens": 4096})
    r.raise_for_status()
    return r.json()["choices"][0]["message"]


TOOLSETS = [("full", False), ("full", True), ("core", True)]  # tried in order until the model's context fits


def _too_long(e: Exception) -> bool:
    body = getattr(getattr(e, "response", None), "text", "") or str(e)
    return "context" in body and ("exceed" in body or "too long" in body or "n_ctx" in body)


def run(task: str, model: str, url: str, cad: Cad, max_steps: int = 40, verbose: bool = True,
        toolset: str = "auto") -> dict:
    levels = TOOLSETS if toolset == "auto" else [(toolset, toolset != "full")]
    level = 0
    tools = openai_tools(*levels[level])
    messages = [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": task}]
    calls = errors = 0
    t0 = time.time()
    for _ in range(max_steps):
        while True:
            # keep the start of the conversation and its recent turns: small contexts fill up fast
            if len(messages) > 26:
                cut = 2
                while cut < len(messages) - 20 and messages[cut]["role"] == "tool":
                    cut += 1
                tail = messages[-20:]
                while tail and tail[0]["role"] == "tool":
                    tail = tail[1:]
                messages = messages[:2] + tail
            try:
                msg = chat(url, model, messages, tools)
                break
            except requests.HTTPError as e:
                if _too_long(e) and level + 1 < len(levels):
                    level += 1
                    tools = openai_tools(*levels[level])
                    if verbose:
                        print("(context too small: tools now %s%s)" % (levels[level][0],
                                                                       ", compact" if levels[level][1] else ""))
                    continue
                if _too_long(e):
                    raise RuntimeError("the model's context is too small for the tools: load it with a larger "
                                       "context, e.g. lms load %s --context-length 16384" % model)
                raise
        tcs = msg.get("tool_calls") or []
        messages.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": tcs} if tcs
                        else {"role": "assistant", "content": msg.get("content") or ""})
        if not tcs:
            if verbose:
                print("MODEL:", (msg.get("content") or "").strip()[:500])
            break
        for tc in tcs:
            fn = tc.get("function") or {}
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except json.JSONDecodeError:
                args, res = None, {"ok": False, "error": "arguments were not valid JSON: send a JSON object"}
            if args is not None:
                res = cad.run_tool(fn.get("name"), args)
            calls += 1
            errors += 0 if res.get("ok") else 1
            txt = _text(res)
            if verbose:
                print("CALL %s %s\n  -> %s" % (fn.get("name"), json.dumps(args, ensure_ascii=False)[:300],
                                              txt.splitlines()[0][:300]))
            messages.append({"role": "tool", "tool_call_id": tc.get("id") or fn.get("name"), "content": txt})
    return {"calls": calls, "errors": errors, "seconds": round(time.time() - t0, 1),
            "bodies": cad._summary(50)}


def _find(bodies: dict, name: str):
    """The body the task means: an exact name, else the biggest whose name contains it."""
    n = name.lower()
    if n in bodies:
        return bodies[n]
    hits = [v for k, v in bodies.items() if n in k]
    return max(hits, key=lambda b: b["volume_mm3"]) if hits else None


def check(result: dict, expect: dict) -> list[str]:
    """Problems with the finished design, by the task's expectations (empty list = pass)."""
    bodies = {b["name"].lower(): b for b in result["bodies"]}
    bad = []
    if "min_bodies" in expect and len(bodies) < expect["min_bodies"]:
        bad.append("only %d bodies, expected at least %d" % (len(bodies), expect["min_bodies"]))
    for name, size in (expect.get("sizes") or {}).items():
        b = _find(bodies, name)
        if not b:
            bad.append("no body named like %r" % name)
            continue
        for i, want in enumerate(size):
            if want is not None and abs(b["size"][i] - want) > max(0.5, 0.02 * want):
                bad.append("%s size %s, expected %s" % (b["name"], b["size"], size))
                break
    for name, size in (expect.get("min_sizes") or {}).items():
        b = _find(bodies, name)
        if not b:
            bad.append("no body named like %r" % name)
        elif any(want is not None and b["size"][i] < want - 0.5 for i, want in enumerate(size)):
            bad.append("%s size %s, expected at least %s" % (b["name"], b["size"], size))
    for name, (lo, hi) in (expect.get("volume_range") or {}).items():
        b = _find(bodies, name)
        if b and not (lo <= b["volume_mm3"] <= hi):
            bad.append("%s volume %.0f outside %s..%s" % (b["name"], b["volume_mm3"], lo, hi))
    return bad


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("task", nargs="?")
    ap.add_argument("--model", default="qwen3.8-27b")
    ap.add_argument("--url", default="http://127.0.0.1:1234/v1")
    ap.add_argument("--bench", action="store_true")
    ap.add_argument("--only", help="bench: comma-separated task ids")
    ap.add_argument("--save", help="save the design to this .sc when done")
    a = ap.parse_args()
    if a.bench:
        tasks = json.loads((HERE / "bench_tasks.json").read_text(encoding="utf-8"))
        if a.only:
            tasks = [t for t in tasks if t["id"] in a.only.split(",")]
        rows = []
        for t in tasks:
            cad = Cad()
            print("\n=== %s (%s)" % (t["id"], a.model))
            try:
                res = run(t["task"], a.model, a.url, cad)
                bad = check(res, t.get("expect") or {})
            except Exception as e:
                res, bad = {"calls": 0, "errors": 0, "seconds": 0}, ["run failed: %s" % e]
            cad.save("bench_%s_%s.sc" % (t["id"], a.model.replace("/", "_")))
            cad.close()
            rows.append({"task": t["id"], "pass": not bad, "problems": bad, "calls": res["calls"],
                         "errors": res["errors"], "seconds": res["seconds"]})
            print("RESULT", "PASS" if not bad else "FAIL", bad)
        out = HERE / ("bench_result_%s.json" % a.model.replace("/", "_"))
        out.write_text(json.dumps(rows, indent=1), encoding="utf-8")
        print("\n%s: %d/%d passed -> %s" % (a.model, sum(r["pass"] for r in rows), len(rows), out))
        return
    if not a.task:
        ap.error("give a task or --bench")
    cad = Cad()
    res = run(a.task, a.model, a.url, cad)
    if a.save:
        print(cad.save(a.save)["message"])
    print(json.dumps({k: res[k] for k in ("calls", "errors", "seconds")}))
    for b in res["bodies"]:
        print(" ", b["name"], b["size"])
    cad.close()


if __name__ == "__main__":
    main()
