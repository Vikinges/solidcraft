# LinArt CAD agent tools

A small modelling vocabulary on top of SolidCraft, built so that **any agent — including local
models of ~20–30B parameters — can model printable parts reliably**.

SolidCraft itself exposes ~1,200 engine commands with rich parameters. That is great for strong
models and terrible for small ones. This layer gives them 26 tools with:

- **flat arguments** — numbers, strings, booleans; millimetres everywhere, Z up, floor at z = 0
- **names, not geometry** — bodies by name; faces as `top/bottom/front/back/left/right`;
  edges as `all/vertical/top/bottom/top_outer/bottom_outer/horizontal`
- **forgiving behaviour** — invented arguments are dropped (and reported), a fillet that is too
  big is reduced to the largest that fits, case-insensitive body names
- **short, readable results** — `OK:`/`ERROR:` line, then every body with size and min/max
  corners, so the model can place the next feature from real numbers
- **errors that say what to do** — e.g. *"(0, 10) is outside the left face of 'Hub Case', which
  spans Y -99.50..-60.50 and Z 0.00..22.00"*
- **ready-made parts** — `enclosure` builds a rounded case with lid, locating lip and M3 posts

## Tools

Design: `new_design`, `open_design`, `save`, `export` (stl / 3mf / **bambu** project), `undo`,
`list_bodies`, `describe`, `rename`, `delete`, `set_parameter`, `color`

Shapes: `box`, `cylinder`, `sphere`, `extrude_shape` (rectangle, rounded rectangle, circle,
polygon, slot, free outline — new / join / cut, through-all)

Features: `hole` (diameter or screw clearance, countersink/counterbore, from any face), `fillet`,
`chamfer`, `shell`, `combine`, `move` (with copy and rotate), `mirror`, `pattern_grid`,
`pattern_circle`, `text` (engrave/emboss on any face)

Faces of a part (u, v on the face, depth found automatically through the wall): `cutout`,
`port` (usb_c, micro_usb, usb_a, rj45, dc_jack, sd_card, button, led, cable, m12 …), `vents`

Parts: `enclosure`, `board_mount` (standoffs for Raspberry Pi 4/5, Pi Zero, custom hole patterns;
corner clips for ESP32 DevKit, S3 DevKitC, C6 SuperMini and other boards without holes)

Workflow: `place_on` (stack or butt one body against another), `batch` (many steps in one call:
fewer turns for slow local models), `check_print` (overhangs > 45°, thinnest wall), `screenshot`,
`text` style `inlay` (separate flush body in its own colour for multi-colour printing)

Safety net: a join or cut that misses its target is undone and reported with the target's extent.

## Use it

**MCP** (Claude Desktop, LM Studio, Cursor, Open WebUI via mcpo …):

```json
{"mcpServers": {"linart-cad": {
  "command": "python", "args": ["-m", "linart_cad.mcp_server"],
  "env": {"PYTHONPATH": "C:/Users/video/Code/solidcraft-linart/tools/linart-agent"}}}}
```

Set `LINART_CAD_CONNECT=127.0.0.1:7878` and start SolidCraft with `--control 7878` to watch the
agent build in the open window instead of a headless design.

**Local model loop** (LM Studio / Ollama / llama.cpp, OpenAI-compatible):

```
python agent_local.py --model qwen3.8-27b "a 60x40 mm plate, 4 mm thick, M3 holes in the corners"
python agent_local.py --bench --model openai/gpt-oss-20b
```

**Python**:

```python
from linart_cad import Cad
cad = Cad()
cad.run_tool("enclosure", {"name": "Hub", "inner_width": 50, "inner_depth": 35, "inner_height": 20})
cad.run_tool("export", {"path": "hub", "format": "bambu"})
```

Designs and exports go to `~/Documents/LinArtCAD` (override with `LINART_CAD_DIR`).

## Tests

- `tests/smoke.py` — every tool once on a scratch design
- `bench_tasks.json` + `agent_local.py --bench` — real tasks for a model, checked by sizes/volumes
