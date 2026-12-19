"""Runs every tool once on a scratch design and prints what each returned."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from linart_cad import Cad, TOOLS  # noqa: E402

steps = [
    ("box", {"name": "Plate", "width": 60, "depth": 40, "height": 4}),
    ("fillet", {"body": "Plate", "radius": 5, "edges": "vertical"}),
    ("hole", {"body": "Plate", "u": 6, "v": 6, "screw": "M3", "countersink": True}),
    ("hole", {"body": "Plate", "u": 54, "v": 6, "diameter": 3.2}),
    ("text", {"body": "Plate", "text": "LinArt", "u": 30, "v": 20, "size": 6, "depth": 0.6}),
    ("cylinder", {"name": "Peg", "diameter": 8, "height": 10, "x": 30, "y": 32, "z": 4}),
    ("combine", {"target": "Plate", "tool_body": "Peg", "operation": "join"}),
    ("extrude_shape", {"name": "Slot", "shape": "slot", "width": 20, "length": 4, "cx": 30, "cy": 10, "height": 4,
                       "operation": "cut", "target": "Plate", "through": True}),
    ("chamfer", {"body": "Plate", "distance": 0.5, "edges": "top_outer"}),
    ("move", {"body": "Plate", "dx": 0, "dy": 50, "copy": True, "new_name": "Plate B"}),
    ("mirror", {"body": "Plate B", "plane": "YZ", "at": -5}),
    ("color", {"body": "Plate", "color": "blue"}),
    ("box", {"name": "Cube", "width": 20, "depth": 20, "height": 20, "x": 100, "y": 0}),
    ("shell", {"body": "Cube", "thickness": 2, "open_face": "top"}),
    ("pattern_grid", {"body": "Cube", "count_x": 2, "spacing_x": 25}),
    ("enclosure", {"name": "Hub", "inner_width": 50, "inner_depth": 35, "inner_height": 20, "x": 0, "y": -80}),
    ("text", {"body": "Hub Case", "text": "HUB", "on_face": "front", "u": 0, "v": 11, "size": 6, "depth": 0.5}),
    ("hole", {"body": "Hub Case", "u": -80, "v": 10, "diameter": 6, "from_face": "left", "depth": 3}),
    ("set_parameter", {"name": "Wall", "value": "2"}),
    ("list_bodies", {}),
    ("save", {"path": "smoke_test.sc"}),
    ("export", {"path": "smoke_test", "format": "3mf"}),
    ("box", {"name": "Bad", "width": -1, "depth": 1, "height": 1}),  # must fail with a readable message
    ("fillet", {"body": "Nope", "radius": 1}),
]
cad = Cad()
fails = 0
for name, args in steps:
    r = cad.run_tool(name, args)
    ok = r.get("ok")
    print(("OK  " if ok else "ERR ") + name, "-", r.get("message") or r.get("error"))
    fails += 0 if ok or name in ("box", "fillet") and args.get("name") in ("Bad",) or args.get("body") == "Nope" else 1
cad.close()
print("tools:", len(TOOLS), "unexpected failures:", fails)
