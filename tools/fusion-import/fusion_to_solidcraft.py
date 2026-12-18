"""Convert a Fusion STEP export tree into SolidCraft designs (.sc), mirroring the folders.

Reads manifest.json written by the LinArt_ExportAll Fusion script, so only finished
exports are converted. Resumable: a design whose .sc is newer than its STEP is skipped.
Converts WORKERS designs at a time.

    python fusion_to_solidcraft.py [EXPORT_DIR] [OUT_DIR]
"""
import json
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

CLI = r"C:\Program Files\SolidCraft\solidcraft-cli.exe"
SRC = Path(sys.argv[1] if len(sys.argv) > 1 else str(Path.home().joinpath("Documents", "FusionExport")))
DST = Path(sys.argv[2] if len(sys.argv) > 2 else str(Path.home().joinpath("Documents", "SolidCraft")))
TIMEOUT = 1800  # seconds per design
WORKERS = 3
lock = threading.Lock()


def load_manifest():
    for _ in range(10):  # Fusion may be rewriting it right now
        try:
            return json.loads((SRC / "manifest.json").read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            time.sleep(2)
    raise SystemExit("manifest.json unreadable")


def main() -> int:
    DST.mkdir(parents=True, exist_ok=True)
    report_path = DST / "conversion_report.json"
    report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.exists() else {}
    log = DST / "conversion_log.txt"
    steps = [Path(e["step"]) for e in load_manifest().values() if e.get("status") == "ok" and e.get("step")]
    steps.sort(key=lambda p: p.stat().st_size)  # small designs first
    running = subprocess.run(["powershell", "-NoProfile", "-Command",
                              "(Get-CimInstance Win32_Process -Filter \"Name='solidcraft.exe'\").CommandLine"],
                             capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
    todo = []
    for step in steps:
        rel = step.relative_to(SRC)
        sc = DST / rel.with_suffix(".sc")
        if sc.exists() and sc.stat().st_mtime > step.stat().st_mtime:
            continue
        if str(step) in running:
            continue  # another run is converting it right now
        if str(rel) in report and not report[str(rel)]["ok"]:
            continue  # failed before; retry by deleting its entry in conversion_report.json
        todo.append((step, rel, sc))
    stats = {"ok": 0, "fail": 0}

    def convert(job):
        step, rel, sc = job
        sc.parent.mkdir(parents=True, exist_ok=True)
        t0 = time.time()
        try:
            r = subprocess.run([CLI, "run", "--in", str(step), "--save", str(sc), "--quiet", "--allow-errors"],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=TIMEOUT)
            good = r.returncode == 0 and sc.exists()
            err = "" if good else (r.stderr.strip().splitlines() or ["exit %d" % r.returncode])[-1]
        except subprocess.TimeoutExpired:
            good, err = False, "timeout after %ds" % TIMEOUT
        dt = time.time() - t0
        with lock:
            report[str(rel)] = {"sc": str(sc) if good else None, "ok": good, "error": err, "seconds": round(dt, 1)}
            stats["ok" if good else "fail"] += 1
            with log.open("a", encoding="utf-8") as f:
                f.write("%s %s %s (%.0fs) %s\n" % (time.strftime("%H:%M:%S"), "OK  " if good else "FAIL", rel, dt, err))
            report_path.write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")

    with ThreadPoolExecutor(WORKERS) as pool:
        list(pool.map(convert, todo))
    if todo:
        with log.open("a", encoding="utf-8") as f:
            f.write("=== pass done: converted %d, failed %d ===\n" % (stats["ok"], stats["fail"]))
    print("converted %d, failed %d" % (stats["ok"], stats["fail"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
