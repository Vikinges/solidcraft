"""Translate every dumped Fusion history (history/*.json) into SolidCraft, while the dump runs.

Picks up each JSON once it has been quiet for 20 s, runs fusion_history_to_sc.py on it (WORKERS at
a time), mirrors the Fusion project folders under OUT, and keeps summary.csv / summary.md current.
Stops when the Fusion dump log says it is done and nothing is left.
"""
import csv
import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HIST = Path.home() / "Documents" / "FusionExport" / "history"
LOG = Path.home() / "Documents" / "FusionExport" / "export_log.txt"
OUT = Path.home() / "Documents" / "SolidCraft" / "history"
TOOL = Path(__file__).with_name("fusion_history_to_sc.py")
WORK = Path(__file__).with_name("_work")
WORKERS = 3
TIMEOUT = 2400


def safe(s):
    return "".join("_" if ch in '<>:"/\\|?*' else ch for ch in s).strip() or "_"


def target_of(js):
    data = json.loads(js.read_text(encoding="utf-8"))
    parts = [safe(p) for p in (data.get("path") or "").split("/") if p]
    return OUT.joinpath(*parts, js.stem + ".sc"), data


def translate(js):
    sc, data = target_of(js)
    sc.parent.mkdir(parents=True, exist_ok=True)
    rep = sc.with_suffix(".report.json")
    wd = WORK / js.stem
    wd.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    try:
        r = subprocess.run([sys.executable, str(TOOL), str(js), str(sc), str(rep)], cwd=wd,
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=TIMEOUT)
        err = "" if r.returncode == 0 else (r.stderr.strip().splitlines() or ["exit %d" % r.returncode])[-1][:300]
    except subprocess.TimeoutExpired:
        err = "timeout after %ds" % TIMEOUT
    modeling = sum(1 for it in data.get("timeline", []) if it.get("type") in (
        "Sketch", "ExtrudeFeature", "RevolveFeature", "FilletFeature", "ChamferFeature", "HoleFeature",
        "ShellFeature", "SweepFeature", "LoftFeature", "MirrorFeature", "RectangularPatternFeature",
        "CircularPatternFeature", "CombineFeature", "OffsetFacesFeature"))
    groups = sum(1 for it in data.get("timeline", []) if it.get("type") == "Group")
    row = {"design": data.get("name"), "path": data.get("path"), "sc": str(sc) if sc.exists() else "",
           "seconds": round(time.time() - t0), "error": err, "fusion_history_steps": modeling,
           "collapsed_groups": groups if modeling == 0 else 0,
           "verdict": ""}
    if rep.exists():
        rp = json.loads(rep.read_text(encoding="utf-8"))
        st = rp.get("steps", {})
        bodies = rp.get("bodies", [])
        row.update(steps_ok=st.get("ok", 0), steps_failed=st.get("failed", 0),
                   steps_unsupported=st.get("unsupported", 0),
                   bodies=len(bodies), bodies_exact=sum(1 for b in bodies if b.get("match")),
                   first_divergence=(rp.get("first_divergence") or {}).get("name", ""))
        unsup = {}
        for s in rp.get("timeline", []):
            if s.get("status") == "unsupported":
                unsup[s.get("why")] = unsup.get(s.get("why"), 0) + 1
        row["unsupported_kinds"] = ", ".join("%s x%d" % kv for kv in sorted(unsup.items()))
    b, e = row.get("bodies") or 0, row.get("bodies_exact") or 0
    if modeling == 0:
        row["verdict"] = "regroup: re-dump with groups opened" if groups else "no history in Fusion: keep the STEP copy"
    elif b and e == b:
        row["verdict"] = "history: exact"
    elif e:
        row["verdict"] = "history: partial (%d/%d bodies exact)" % (e, b)
    else:
        row["verdict"] = "history: not usable, keep the STEP copy"
    return row


def write_summary(rows):
    cols = ["design", "path", "verdict", "fusion_history_steps", "bodies_exact", "bodies", "steps_ok", "steps_failed", "steps_unsupported",
            "unsupported_kinds", "first_divergence", "seconds", "error", "sc"]
    with (OUT / "summary.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in sorted(rows, key=lambda r: (r.get("path") or "", r.get("design") or "")):
            w.writerow(r)
    full = sum(1 for r in rows if r.get("bodies") and r.get("bodies_exact") == r.get("bodies"))
    lines = ["# Fusion -> SolidCraft history migration", "",
             "Designs translated: %d. All bodies exact: %d." % (len(rows), full), "",
             "| Design | Project | Verdict | Exact bodies | Steps ok / failed / unsupported | Not supported | Error |",
             "|---|---|---|---|---|---|---|"]
    for r in sorted(rows, key=lambda r: (r.get("path") or "", r.get("design") or "")):
        lines.append("| %s | %s | %s | %s/%s | %s / %s / %s | %s | %s |" % (
            r.get("design"), (r.get("path") or "").split("/")[-1], r.get("verdict", ""), r.get("bodies_exact", "-"), r.get("bodies", "-"),
            r.get("steps_ok", "-"), r.get("steps_failed", "-"), r.get("steps_unsupported", "-"),
            r.get("unsupported_kinds", ""), r.get("error", "")))
    (OUT / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    started = time.time()
    done, rows, futures = set(), [], {}
    with ThreadPoolExecutor(WORKERS) as pool:
        while True:
            now = time.time()
            for js in sorted(HIST.glob("*[[]*[]].json")):
                if js in done or js in futures:
                    continue
                if now - js.stat().st_mtime < 20 or js.stat().st_mtime < started - 6 * 3600:
                    continue
                futures[js] = pool.submit(translate, js)
            for js, fu in list(futures.items()):
                if fu.done():
                    try:
                        rows.append(fu.result())
                    except Exception as e:
                        rows.append({"design": js.stem, "error": str(e)[:300]})
                    done.add(js)
                    del futures[js]
                    write_summary(rows)
            lines = LOG.read_text(encoding="utf-8", errors="replace").splitlines() if LOG.exists() else []
            starts = [i for i, t in enumerate(lines) if "history dump start" in t]
            tail = lines[starts[-1]:] if starts else []
            if any("history dump done" in t for t in tail) and not futures and \
                    all(js in done for js in HIST.glob("*[[]*[]].json")):
                break
            time.sleep(15)
    write_summary(rows)
    print("translated %d designs" % len(rows))


if __name__ == "__main__":
    main()
