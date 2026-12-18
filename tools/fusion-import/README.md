# Fusion 360 → SolidCraft import (LinArt branch)

Moves Autodesk Fusion designs into SolidCraft **with their feature history**, so imported parts
stay editable (sketches with dimensions, extrudes, revolves, fillets, holes…) instead of arriving
as dead STEP bodies.

## How it works

1. **Dump** — `fusion-scripts/LinArt_DumpHistory` runs inside Fusion (Utilities → Scripts and
   Add-Ins). For every design id in `~/Documents/FusionExport/dump_ids.txt` it opens the design
   read-only, walks the timeline and writes `~/Documents/FusionExport/history/<name> [id].json`:
   sketches (curves, points, dimensions with references), features and their inputs, user
   parameters, and every body's volume/position after each step. Nothing is saved back to Fusion.
2. **Translate** — `fusion_history_to_sc.py history.json out.sc` replays the timeline through the
   `solidcraft` Python package one command at a time and writes a `.report.json` next to the
   design: each step ok / failed / unsupported, and the first step where the rebuild's volumes
   or positions drift from Fusion's.
3. **Batch** — `batch_history.py` watches the history folder while Fusion dumps and translates
   designs in parallel into `~/Documents/SolidCraft/history/`, with `summary.md` / `summary.csv`.

Fallbacks: `LinArt_ExportAll` + `fusion_to_solidcraft.py` bring designs over as STEP bodies only;
`mesh_to_solidcraft.py` imports mesh-only designs.

## Supported Fusion steps

Sketch (lines, arcs, circles, splines as polylines, points, dimensions → parameters), Extrude,
Revolve, Fillet (constant radius), Chamfer (equal distance), Shell, Combine, Offset Faces, Hole,
Remove, Base Feature (as STEP), and with dump v2: Move, Copy/Paste Body, Split Body, Delete Face.

Not yet: Loft, Sweep, Mirror/Pattern, components and joints, sketch text, two-distance chamfers.

## Requirements

- SolidCraft with its Python package (`pip install --user solidcraft`)
- Fusion 360 (any licence; the dump only reads)
