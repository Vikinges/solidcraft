"""The second round of tools: cutout, port, vents, board_mount, place_on, batch, check_print, inlay text,
and the no-op guard. Saves a picture for a visual check."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from linart_cad import Cad  # noqa: E402

cad = Cad()
steps = [
    ("enclosure", {"name": "Tight", "inner_width": 85, "inner_depth": 55, "inner_height": 20, "x": -150}),
    ("board_mount", {"case": "Tight Case", "board": "raspberry_pi_4", "x": -150, "y": 0}),  # must refuse
    ("enclosure", {"name": "Pi", "board": "raspberry_pi_4", "clearance": 5, "inner_height": 25, "screws": True}),
    ("board_mount", {"case": "Pi Case", "board": "raspberry_pi_4", "x": 0, "y": 0, "standoff_height": 4}),
    ("port", {"body": "Pi Case", "face": "left", "kind": "usb_c", "u": -15, "v": 9}),
    ("port", {"body": "Pi Case", "face": "back", "kind": "rj45", "u": 30, "v": 14}),
    ("vents", {"body": "Pi Case", "face": "right", "u": 0, "v": 14, "count": 6, "length": 14}),
    ("text", {"body": "Pi Lid", "text": "LinArt", "on_face": "top", "u": 0, "v": 0, "size": 8, "style": "inlay"}),
    ("enclosure", {"name": "C6", "inner_width": 40, "inner_depth": 30, "inner_height": 15, "screws": False,
                   "lid": False, "x": 120, "y": 0}),
    ("board_mount", {"case": "C6 Case", "board": "esp32_c6_supermini", "x": 120, "y": 0, "standoff_height": 2}),
    ("box", {"name": "Knob", "width": 10, "depth": 10, "height": 6}),
    ("place_on", {"body": "Knob", "target": "C6 Case", "face": "right"}),
    ("cutout", {"body": "C6 Case", "face": "front", "u": 300, "v": 5, "width": 5, "height": 5}),  # off the body
    ("batch", {"steps": [{"tool": "cylinder", "args": {"name": "Pin", "diameter": 4, "height": 10, "x": 0, "y": -70}},
                         {"tool": "fillet", "args": {"body": "Pin", "radius": 1, "edges": "top"}},
                         {"tool": "color", "args": {"body": "Pin", "color": "orange"}}]}),
    ("box", {"name": "Far", "width": 5, "depth": 5, "height": 5, "x": 500, "operation": "cut", "target": "Pin"}),
    ("check_print", {"body": "Pi Case"}),
    ("screenshot", {"path": "smoke2.png"}),
    ("export", {"path": "smoke2", "format": "bambu"}),
]
for name, args in steps:
    r = cad.run_tool(name, args)
    print(("OK  " if r.get("ok") else "ERR ") + name, "-", (r.get("message") or r.get("error"))[:300])
cad.close()
