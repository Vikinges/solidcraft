"""The enclosure follows its parameters: build it, resize it with set_parameter, check the new size."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from linart_cad import Cad  # noqa: E402

cad = Cad()
r = cad.run_tool("enclosure", {"name": "Hub", "inner_width": 50, "inner_depth": 35, "inner_height": 20})
print(r.get("message") or r.get("error"))
for b in r.get("bodies", []):
    print(" ", b["name"], b["size"], round(b["volume_mm3"]))
for p, v in (("Hub_inner_w", "70"), ("Hub_inner_h", "30"), ("Hub_wall", "2.4")):
    r = cad.run_tool("set_parameter", {"name": p, "value": v})
    print(r.get("message") or r.get("error"))
for b in cad.run_tool("list_bodies", {})["bodies"]:
    print(" ", b["name"], b["size"], round(b["volume_mm3"]))
cad.run_tool("enclosure", {"name": "Hub", "inner_width": 30, "inner_depth": 30, "inner_height": 10, "x": 120})
print(cad.run_tool("screenshot", {"path": "param_enclosure.png"})["message"])
cad.close()
