"""Pick the history dumps that a v2 dump would improve and queue them for LinArt_DumpHistory again.

A dump is redone when it was made before v2 and has a step v2 reads more of (move, copy, split,
deleted faces, loft) or a group (v2 opens collapsed groups first). Its old JSON and the
translation made from it move to history\\v1\\ so the dump script and the batch see them as new.

    python prepare_redump.py          # list only
    python prepare_redump.py --apply  # move the old files and write dump_ids.txt
"""
import json
import shutil
import sys
from pathlib import Path

EXPORT = Path.home() / "Documents" / "FusionExport"
HIST = EXPORT / "history"
OLD = HIST / "v1"
V2_TYPES = {"MoveFeature", "CopyPasteBody", "SplitBodyFeature", "DeleteFaceFeature", "LoftFeature", "Group"}

apply = "--apply" in sys.argv
ids, picked = [], []
for f in sorted(HIST.glob("*.json")):
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        continue
    if d.get("dump_version", 1) >= 2:
        continue
    types = {s.get("type") for s in d.get("timeline", [])}
    hit = types & V2_TYPES
    if hit and d.get("id"):
        ids.append(d["id"])
        picked.append((f, sorted(hit)))
for f, hit in picked:
    print("%-60s %s" % (f.stem[:60], ",".join(hit)))
print("%d of %d dumps to redo" % (len(picked), len(list(HIST.glob("*.json")))))
if apply and ids:
    OLD.mkdir(exist_ok=True)
    for f, _ in picked:
        shutil.move(str(f), str(OLD / f.name))
    listed = set((EXPORT / "dump_ids.txt").read_text(encoding="utf-8").split())
    extra = [i for i in ids if i not in listed]  # the full list already holds them: the dump resumes past done ones
    if extra:
        with open(EXPORT / "dump_ids.txt", "a", encoding="utf-8") as f:
            f.write("\n".join(extra) + "\n")
    print("moved", len(picked), "old dumps to", OLD, "; added", len(extra), "ids to dump_ids.txt")
