# LinArt CAD agent tools: plan

Goal: any agent, down to a ~20-30B local model, turns a plain request ("a case for an ESP32 with a
USB-C port and vents") into a correct, printable, editable part without coordinate maths.

## Brainstorm (what makes small models fail, and what LinArt parts need)

Small-model failure modes seen or expected:
1. Plane maths: which way a sketch plane faces, offsets, signs. -> tools that work on a body's
   *face* with face coordinates (u, v), never on raw planes.
2. Cuts that miss the body and silently do nothing. -> detect "nothing changed", undo, explain.
3. Many slow turns (27B dense on an iGPU: ~30 s per turn). -> `batch`: several steps in one call.
4. Placing one part on another (stacking, centring). -> `place_on`.
5. Remembering real component sizes (USB-C, RJ45, Pi hole pattern). -> presets: `port`, `board_mount`.
6. Not checking printability. -> `check_print` (overhangs, thin walls).

LinArt-specific parts (enclosures for ESP32 / Pi / CYD boards, DIN relay boxes, multi-colour prints):
7. Board standoffs or edge clips at the right height on the case floor.
8. Port openings by type on any wall.
9. Vent slots.
10. Multi-colour text as a separate flush inlay body (black text on clear parts), for Bambu AMS.
11. Bambu project export with one filament per colour (done: `export format=bambu`).

Later:
12. Parametric enclosure (parameters drive sizes, so `set_parameter` resizes the whole case).
13. Snap-fit lid, DIN-rail clip, wall-mount ears, cable gland.
14. Editing imported Fusion designs: list timeline, change a feature's value.
15. Run the agent in the open SolidCraft window (`--control`) for live demos.

## Plan, in order

| # | Step | Status |
|---|------|--------|
| 1 | 26 core tools, MCP server, local runner, bench | done |
| 2 | LM Studio MCP registration | done |
| 3 | No-op detection for join/cut | this round |
| 4 | `cutout` on a face (rectangle, rounded, circle, slot), auto depth through the wall | this round |
| 5 | `port` presets (usb_c, micro_usb, usb_a, rj45, dc_jack, sd_card, button, led, cable) | this round |
| 6 | `board_mount` (standoffs by hole pattern, Pi/Zero presets, edge clips for boards without holes) | this round |
| 7 | `vents` | this round |
| 8 | `text` mode inlay (separate coloured body) | this round |
| 9 | `place_on`, `batch`, `check_print` | this round |
| 10 | Bench: 10 tasks x 3 local models (qwen3.8-27b, qwen4-35b-a3b, gpt-oss-20b) | this round |
| 11 | Parametric enclosure (done: sizes are parameters, set_parameter resizes); snap-fit lid, DIN clip | partly done |
| 12 | Timeline editing for imported Fusion designs | next |
