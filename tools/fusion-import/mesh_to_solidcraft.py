"""Turn the mesh exports (STL/3MF) listed in manifest.json into SolidCraft designs."""
import json
import subprocess
from pathlib import Path

CLI = r"C:\Program Files\SolidCraft\solidcraft-cli.exe"
SRC = Path.home() / "Documents" / "FusionExport"
DST = Path.home() / "Documents" / "SolidCraft"
m = json.loads((SRC / "manifest.json").read_text(encoding="utf-8"))
for e in m.values():
    if not e.get("mesh"):
        continue
    mesh = Path(e["mesh"])
    sc = DST / mesh.relative_to(SRC).with_suffix(".sc")
    sc.parent.mkdir(parents=True, exist_ok=True)
    params = json.dumps({"path": str(mesh), "name": mesh.stem})
    r = subprocess.run([CLI, "exec", "--save", str(sc), "file.insert_mesh", params],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
    ok = r.returncode == 0 and sc.exists()
    print("OK  " if ok else "FAIL", sc.name, "" if ok else (r.stderr.strip().splitlines() or ["?"])[-1])
