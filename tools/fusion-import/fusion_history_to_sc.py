"""Rebuild a Fusion design's history in SolidCraft from the JSON that LinArt_DumpHistory writes.

Every timeline step becomes the matching SolidCraft command, run one at a time through the
`solidcraft` Python package, so the bodies each step makes can be named as in Fusion and a step
that cannot be translated is reported and skipped instead of stopping the rebuild.

    python fusion_history_to_sc.py history.json out.sc [report.json]
"""
import json
import math
import sys
from pathlib import Path

import solidcraft as sc

SUPPORTED = {"Sketch", "ExtrudeFeature", "RevolveFeature", "FilletFeature", "ChamferFeature",
             "CombineFeature", "OffsetFacesFeature", "HoleFeature", "RemoveFeature", "ShellFeature",
             "BaseFeature", "MoveFeature", "CopyPasteBody", "SplitBodyFeature", "DeleteFaceFeature"}
NEEDS_V2 = {"MoveFeature", "CopyPasteBody", "SplitBodyFeature", "DeleteFaceFeature"}  # inputs only in dump v2
IGNORED = {"ConstructionPlane", "ConstructionAxis", "ConstructionPoint", "Group", "Occurrence", "JointOrigin",
           "Joint", "AsBuiltJoint", "RigidGroup", "Canvas", "DecalFeature", "SketchText"}


# --------------------------------------------------------------------------- geometry helpers

def inside(pt, poly):
    x, y = pt
    c = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / ((y2 - y1) or 1e-12) + x1:
            c = not c
    return c


def seg_dist(p, a, b):
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    L = dx * dx + dy * dy
    t = 0 if L == 0 else max(0, min(1, ((p[0] - ax) * dx + (p[1] - ay) * dy) / L))
    return math.hypot(p[0] - ax - t * dx, p[1] - ay - t * dy)


def chain(curves, tol=1e-3):
    """Join a loop's curves (each a point list in its own direction) head to tail into one polygon."""
    if not curves:
        return []
    left = [list(c) for c in curves]
    poly = left.pop(0)
    while left:
        end = poly[-1]
        best, bi, rev = None, None, False
        for i, c in enumerate(left):
            for r_, p in ((False, c[0]), (True, c[-1])):
                dd = math.dist(end, p)
                if best is None or dd < best:
                    best, bi, rev = dd, i, r_
        c = left.pop(bi)
        if rev:
            c = c[::-1]
        poly += c[1:]
    if math.dist(poly[0], poly[-1]) < tol:
        poly.pop()
    return poly


def loop_poly(loop):
    return chain(loop["curves"]) if "curves" in loop else loop["pts"]


def interior_point(loops):
    """A point inside the outer loop, outside every inner loop, as far from the edges as a grid finds."""
    outer = [loop_poly(l) for l in loops if l["outer"]]
    inner = [loop_poly(l) for l in loops if not l["outer"]]
    if not outer:
        return None
    o = outer[0]
    xs, ys = [p[0] for p in o], [p[1] for p in o]
    best, bestd = None, -1
    edges = []
    for poly in [o] + inner:
        edges += [(poly[i], poly[(i + 1) % len(poly)]) for i in range(len(poly))]
    for n in (24, 60):
        for i in range(1, n):
            for k in range(1, n):
                p = (min(xs) + (max(xs) - min(xs)) * i / n, min(ys) + (max(ys) - min(ys)) * k / n)
                if not inside(p, o) or any(inside(p, h) for h in inner):
                    continue
                d = min(seg_dist(p, a, b) for a, b in edges)
                if d > bestd:
                    best, bestd = p, d
        if best is not None:
            break
    return [round(best[0], 5), round(best[1], 5)] if best else None


# --------------------------------------------------------------------------- translator

class Translator:
    def __init__(self, d):
        self.d = d
        self.sketch_names = {}      # Fusion sketch name -> latest SolidCraft sketch name
        self.used_names = set()
        self.bodies = {}            # Fusion body name -> SolidCraft body name
        self.report = []

    def call(self, cmd, **params):
        for n in range(2, 50):
            try:
                r = self.d.call(cmd, **params)
                self.last_name = params.get("name")
                return r
            except Exception as e:
                if "another feature is called" in str(e) and params.get("name"):
                    base = params["name"].rsplit("~", 1)[0]
                    params["name"] = "%s~%d" % (base, n)
                    continue
                raise

    def uniq(self, name):
        base, n = name or "Sketch", 1
        out = base
        while out in self.used_names:
            n += 1
            out = "%s_%d" % (base, n)
        self.used_names.add(out)
        return out

    def body(self, fname):
        return self.bodies.get(fname, fname)

    def name_created(self, reply, fusion_names, fusion_after=None, fusion_centers=None):
        created = reply.get("created_bodies") or []
        fusion_names = list(fusion_names or [])
        if fusion_after and len(created) > 1 and fusion_names:
            # several bodies from one step: pair them by volume and position, not by list order
            try:
                meas = {b["name"]: b for b in self.d.measure().get("bodies", [])}
                fc = fusion_centers or {}

                def cost(s, f):
                    b = meas.get(s) or {}
                    v = abs((fusion_after.get(f) or 0) - (b.get("volume_mm3") or 0))
                    bb = b.get("bbox") or {}
                    if f in fc and bb:
                        c = [(bb["min"][i] + bb["max"][i]) / 2 for i in range(3)]
                        v += 10 * math.dist(c, fc[f])
                    return v
                pairs = sorted(((cost(s, f), s, f) for s in created for f in fusion_names))
                used_s, used_f, out = set(), set(), []
                for _, s, f in pairs:
                    if s not in used_s and f not in used_f:
                        used_s.add(s)
                        used_f.add(f)
                        out.append((s, f))
                created, fusion_names = [p[0] for p in out], [p[1] for p in out]
            except Exception:
                pass
        # only remember which SolidCraft body is which Fusion body; bodies are renamed once, at the end
        for sc_name, f_name in zip(created, fusion_names):
            self.bodies[f_name] = sc_name
        return created

    def final_names(self, fusion_bodies):
        """Give the bodies that survive the names they have in Fusion (two passes, so no clash)."""
        existing = {b["name"] for b in self.d.measure().get("bodies", [])}
        plan = [(self.body(f), f) for f in fusion_bodies if self.body(f) in existing and self.body(f) != f]
        mapped = {self.body(f) for f in fusion_bodies}
        targets = {f for _, f in plan}
        for i, n in enumerate(sorted(existing)):  # a leftover body holding a wanted name gives it up
            if n in targets and n not in mapped:
                try:
                    self.d.call("body.rename", body=n, name="%s (extra %d)" % (n, i))
                except Exception:
                    pass
        temp = []
        for i, (cur, f) in enumerate(plan):
            try:
                self.d.call("body.rename", body=cur, name="__rename_%d" % i)
                temp.append(("__rename_%d" % i, f))
            except Exception:
                pass
        for t, f in temp:
            try:
                r = self.d.call("body.rename", body=t, name=f)
                self.bodies[f] = (r.get("name") if isinstance(r, dict) else None) or f
            except Exception:
                self.bodies[f] = t

    # ---- steps
    def Sketch(self, it):
        name = self.uniq(it["name"])
        p = it["plane"]
        r = self.call("sketch.create", plane={"origin": p["origin"], "x_dir": p["x_dir"], "y_dir": p["y_dir"]}, name=name)
        name = self.last_name or name  # the name it got after any clash with an existing feature
        skipped = 0
        cur_ids, pt_ids = {}, {}
        for c in it["curves"]:
            cons = bool(c.get("construction"))
            k = c.get("kind")
            r = None
            try:
                if k == "line":
                    if math.dist(c["a"], c["b"]) < 1e-6:
                        continue
                    r = self.call("sketch.line", points=[c["a"], c["b"]], construction=cons)
                elif k == "circle":
                    r = self.call("sketch.circle.center", center=c["c"], radius=c["r"], construction=cons)
                elif k == "arc":
                    r = self.call("sketch.arc.three_point", start=c["a"], through=c["m"], end=c["b"], construction=cons)
                elif k == "polyline":
                    self.call("sketch.line", points=c["pts"], construction=cons)
                else:
                    skipped += 1
            except Exception:
                skipped += 1
            try:
                if r and k in ("line", "circle", "arc"):
                    cur_ids[c["i"]] = r["created"]["curves"][0]
            except Exception:
                pass
        for i, pt in enumerate(it.get("points") or []):
            try:
                r = self.call("sketch.point", point=pt)
                pt_ids[i] = r["created"]["points"][0]
            except Exception:
                pass
        dims_ok, dims_all = self._dimensions(it.get("dims") or [], cur_ids, pt_ids)
        self.call("sketch.finish")
        self.sketch_names[it["name"]] = name
        return "%d curves%s, %d/%d dimensions" % (len(it["curves"]), ", %d skipped" % skipped if skipped else "",
                                                   dims_ok, dims_all)

    # ---- sketch dimensions and parameters
    UNIT_WORDS = {"mm", "cm", "m", "in", "ft", "deg", "rad", "sin", "cos", "tan", "asin", "acos", "atan",
                  "sqrt", "abs", "floor", "ceil", "round", "pi", "PI", "min", "max"}

    def val(self, p, angle=False):
        """A Fusion parameter as a SolidCraft value: its expression when that names only user
        parameters (so it stays linked), otherwise its number."""
        if not p:
            return None
        import re
        e = (p.get("expr") or "").strip()
        names = set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", e)) - self.UNIT_WORDS
        if e and names and names <= self.user_params:
            return e
        v = p.get("value")
        if angle or p.get("unit") in ("deg", "rad"):
            return "%.6f deg" % math.degrees(v)  # Fusion keeps angle values in radians
        return "%.6f" % v

    def _dimensions(self, dims, cur_ids, pt_ids):
        def pref(ref):
            if not ref:
                return None
            if ref.get("origin"):
                return "origin"
            if "point" in ref:
                return pt_ids.get(ref["point"])
            cid = cur_ids.get(ref.get("curve"))
            if not cid:
                return None
            return "%s.%s" % (cid, ref["role"]) if ref.get("role") else cid

        ok = 0
        for dm in dims:
            k, p = dm.get("kind"), dm.get("param")
            if not p:
                continue
            a, b = pref(dm.get("a")), pref(dm.get("b"))
            params = None
            if k == "SketchDiameterDimension" and a:
                params = {"entities": [a], "type": "diameter", "value": self.val(p)}
            elif k == "SketchRadialDimension" and a:
                params = {"entities": [a], "type": "radius", "value": self.val(p)}
            elif k == "SketchLinearDimension" and a and b:
                params = {"entities": [a, b], "value": self.val(p)}
                if dm.get("orientation") == 1:
                    params["type"] = "horizontal"
                elif dm.get("orientation") == 2:
                    params["type"] = "vertical"
            elif k == "SketchOffsetDimension" and a and b:
                params = {"entities": [a, b], "value": self.val(p)}
            elif k == "SketchAngularDimension" and a and b:
                params = {"entities": [a, b], "type": "angle", "value": self.val(p, angle=True)}
            if not params:
                continue
            try:
                self.d.call("sketch.dimension", **params)
                ok += 1
            except Exception:
                pass
        return ok, len(dims)

    def _profiles(self, it):
        profs = it.get("profiles") or []
        if not profs:
            raise ValueError("no profiles (%s)" % it.get("field_errors", {}).get("profiles", "?"))
        if any("unsupported_profile" in p for p in profs):
            raise ValueError("profile from %s" % ",".join(p.get("unsupported_profile", "Profile") for p in profs))
        sketches = {p["sketch"] for p in profs}
        if len(sketches) > 1:
            raise ValueError("profiles from %d sketches" % len(sketches))
        pts = [interior_point(p["loops"]) for p in profs]
        if any(p is None for p in pts):
            raise ValueError("no point inside a profile")
        sk = self.sketch_names.get(next(iter(sketches)))
        if sk is None:
            raise ValueError("sketch %s not translated" % next(iter(sketches)))
        return sk, [{"point": p} for p in pts]

    def _targets(self, it):
        names = list(it.get("participants") or [])
        keep = (it.get("bodies") or [None])[0]  # the body Fusion keeps goes first, so the join keeps its name
        if keep in names:
            names.remove(keep)
            names.insert(0, keep)
        return [self.body(n) for n in names]

    def keep_name(self, reply, it):
        """After a join or cut, find which SolidCraft body is which Fusion body."""
        keep = (it.get("bodies") or [None])[0]
        if not keep:
            return
        changed = reply.get("changed_bodies") or []
        created = reply.get("created_bodies") or []
        cur = self.body(keep)
        if not created and changed and cur not in changed and len(changed) == 1:
            self.bodies[keep] = changed[0]
        if created:
            self.reconcile(it, changed + created)

    def reconcile(self, it, sc_names):
        """A step that split a body: give each Fusion body its SolidCraft piece, and where SolidCraft
        made several pieces of what Fusion keeps as one body (pieces touching only at an edge or a
        corner), join those pieces into one body, as Fusion has it."""
        boxes = it.get("after_bbox") or {}
        if not boxes:
            return
        meas = {b["name"]: b for b in self.d.measure().get("bodies", [])}
        fvol = it.get("after") or {}
        cand = []  # (cost, piece, fusion body): pieces inside a Fusion body's box, closest volume first
        for s in sc_names:
            b = meas.get(s)
            if not b or not b.get("bbox"):
                continue
            lo_s, hi_s = b["bbox"]["min"], b["bbox"]["max"]
            c = [(lo_s[i] + hi_s[i]) / 2 for i in range(3)]
            for f, (lo, hi) in boxes.items():
                if all(lo[i] - 1e-3 <= c[i] <= hi[i] + 1e-3 for i in range(3)):
                    fit = all(lo[i] - 1e-3 <= lo_s[i] and hi_s[i] <= hi[i] + 1e-3 for i in range(3))
                    rel = abs((fvol.get(f) or 0) - (b.get("volume_mm3") or 0)) / max(fvol.get(f) or 1e-9, 1e-9)
                    cand.append(((0 if fit else 1), rel, s, f))
        cand.sort()
        groups, placed, served = {}, set(), set()
        for fit, rel, s, f in cand:  # first give every Fusion body its best piece
            if s in placed or f in served:
                continue
            groups.setdefault(f, []).append(s)
            placed.add(s)
            served.add(f)
        for fit, rel, s, f in cand:  # then the leftover pieces go to the body that holds them
            if s not in placed and fit == 0:
                groups.setdefault(f, []).append(s)
                placed.add(s)
        for f, pieces in groups.items():
            if len(pieces) > 1:
                try:
                    self.d.call("solid.combine", target=pieces[0], tools=pieces[1:], operation="join",
                                touching="one_body")
                except Exception:
                    pass
            self.bodies[f] = pieces[0]

    def ExtrudeFeature(self, it):
        op = {"new": "new", "join": "join", "cut": "cut", "intersect": "intersect", "new_component": "new"}[it["op"]]
        one = it.get("one") or {}
        profs = it.get("profiles") or []
        if profs and all("face" in p for p in profs):
            params = {"faces": [p["face"] for p in profs], "operation": op, "name": it.get("name")}
            if profs[0].get("face_body"):
                params["face_body"] = self.body(profs[0]["face_body"])
            if len(profs) == 1:
                params["face"] = params.pop("faces")[0]
        else:
            sk, profiles = self._profiles(it)
            params = {"sketch": sk, "profiles": profiles, "exact_regions": True, "operation": op,
                      "name": it.get("name")}
        et = it.get("extent_type", 0)
        if one.get("type") == "distance":
            v = one["distance"]["value"]
            linked = self.val(one["distance"])  # an expression of user parameters where Fusion has one
            dist = linked if (v > 0 and not linked.replace(".", "").replace("-", "").isdigit()) else abs(v)
            if et == 1:  # symmetric
                params.update(direction="symmetric",
                              distance=dist if it.get("symmetric_full") else ("(%s)*2" % dist if isinstance(dist, str) else 2 * abs(v)))
            else:
                params.update(distance=dist, direction="negative" if v < 0 else "positive")
        elif one.get("type") == "through_all":
            params.update(through_all=True, direction="positive" if one.get("positive", True) else "negative")
        else:
            raise ValueError("extent %s" % one.get("type"))
        if et == 2:
            two = it.get("two") or {}
            if two.get("type") != "distance":
                raise ValueError("second side %s" % two.get("type"))
            params["distance2"] = abs(two["distance"]["value"])
        if it.get("taper"):
            params["taper"] = "%.6f deg" % math.degrees(it["taper"])
        if it.get("start_offset"):
            params["start_offset"] = it["start_offset"]["value"]
        if op == "new" and it.get("bodies"):
            params["body_name"] = it["bodies"][0]
        tg = self._targets(it)
        if tg and op != "new":
            params["targets"] = tg
        if op == "join":
            params["touching"] = "one_body"
        r = self.call("solid.extrude", **params)
        if op == "new":
            created = r.get("created_bodies") or []
            if len(created) != len(it.get("bodies") or []) and it.get("after_bbox"):
                self.reconcile(it, created)  # SolidCraft split or merged regions differently
            else:
                self.name_created(r, it.get("bodies"), it.get("after"), it.get("after_center"))
        else:
            self.keep_name(r, it)
        changed = (r.get("changed_bodies") or []) + (r.get("created_bodies") or [])
        if not changed and not (r.get("removed_bodies")):
            return "WARNING: changed no body"
        return "%s %s" % (op, ",".join(changed)[:80])

    def RevolveFeature(self, it):
        sk, profiles = self._profiles(it)
        a, b = it["axis"]
        dirv = [b[i] - a[i] for i in range(3)]
        ext = it.get("extent") or {}
        params = {"sketch": sk, "profiles": profiles, "axis": {"origin": a, "dir": dirv},
                  "operation": {"new": "new", "join": "join", "cut": "cut", "intersect": "intersect"}.get(it["op"], "new"),
                  "name": it.get("name")}
        if ext.get("type") == "angle":
            params["angle"] = "%.6f deg" % math.degrees(ext["angle"])
        if params["operation"] == "new" and it.get("bodies"):
            params["body_name"] = it["bodies"][0]
        r = self.call("solid.revolve", **params)
        if params["operation"] == "new":
            self.name_created(r, it.get("bodies"), it.get("after"), it.get("after_center"))
        return "ok"

    def _edges_feature(self, it, cmd, key, field):
        n = 0
        for s in it.get("sets") or []:
            if "unsupported" in s:
                raise ValueError(s["unsupported"])
            by_body = {}
            for e in s["edges"]:
                if isinstance(e, dict):
                    by_body.setdefault(e.get("body"), []).append(e["point"])
                else:
                    by_body.setdefault(None, []).append(e)
            for body, pts in by_body.items():
                params = {"edges": pts, field: s[key]["value"], "name": it.get("name")}
                if body:
                    params["body"] = self.body(body)
                if cmd == "solid.chamfer":
                    params["tangent_chain"] = False
                self.call(cmd, **params)
                n += len(pts)
        return "%d edges" % n

    def BaseFeature(self, it):
        files = it.get("step_files")
        if not files:
            raise ValueError("imported geometry not exported: %s" % it.get("step_error", "?"))
        import shutil
        before = {b["name"] for b in self.d.measure().get("bodies", [])}
        local_dir = Path.cwd() / "_base"
        local_dir.mkdir(exist_ok=True)
        for f in files:
            local = local_dir / Path(f["step"]).name  # the session reads only from its working folder
            shutil.copyfile(f["step"], local)
            r = self.call("file.insert_step", path=str(local), name=f["body"])
            created = (r or {}).get("created_bodies") or []
            if created:
                self.bodies[f["body"]] = created[0]
        return "%d bodies imported" % len(files)

    def FilletFeature(self, it):
        return self._edges_feature(it, "solid.fillet", "radius", "radius")

    def ChamferFeature(self, it):
        return self._edges_feature(it, "solid.chamfer", "distance", "distance")

    def ShellFeature(self, it):
        t = (it.get("inside") or it.get("outside") or {}).get("value")
        self.call("solid.shell", faces=it["faces"], thickness=t,
                  direction="inside" if it.get("inside") else "outside", name=it.get("name"))
        return "ok"

    def CombineFeature(self, it):
        if "target" not in it:
            raise ValueError(it.get("error", "inputs not read"))
        op = it["op"] if it["op"] in ("join", "cut", "intersect") else "join"
        after, prev = it.get("after") or {}, self.prev_after
        changed = [n for n, v in after.items() if prev.get(n) != v]
        gone = [n for n in prev if n not in after]
        target, tools, result = it["target"], list(it["tools"]), None
        if after and target in after and after.get(target) == prev.get(target) and changed and gone:
            # Fusion's API named a target that the step leaves unchanged: go by what the step did
            # (these bodies went, this one came) instead
            result, target, tools = changed[0], gone[0], gone[1:]
        existing = {b["name"] for b in self.d.measure().get("bodies", [])}
        t_sc = self.body(target)
        if t_sc not in existing:
            raise ValueError("target %s not in the rebuild" % target)
        tools_sc, missing = [], []
        for t in tools:
            s = self.body(t)
            if s in existing and s != t_sc and s not in tools_sc:
                tools_sc.append(s)
            elif s not in existing:
                missing.append(t)
        if tools_sc:
            self.call("solid.combine", target=t_sc, tools=tools_sc, operation=op,
                      keep_tools=bool(it.get("keep")), touching="one_body")
        if result:
            self.bodies[result] = t_sc
        return "target %s, %d tools%s" % (t_sc, len(tools_sc), ", missing %s" % missing[:5] if missing else "")

    def OffsetFacesFeature(self, it):
        d = it["distance"]["value"]
        pts, body = [], None
        for f in it["faces"]:
            if isinstance(f, dict):
                p, n = f["point"], f.get("normal") or [0, 0, 0]
                if it.get("read_other_side"):  # read after the offset: put the point back where the face was
                    p = [p[i] - n[i] * d for i in range(3)]
                pts.append([round(c, 6) for c in p])
                body = body or f.get("body")
            else:
                pts.append(f)
        params = {"faces": pts, "distance": d}
        if body:
            params["body"] = self.body(body)
        self.call("solid.offset_face", **params)
        return "%d faces" % len(pts)

    def HoleFeature(self, it):
        ext = it.get("extent") or {}
        params = {"position": it["position"], "diameter": it["diameter"]["value"], "name": it.get("name")}
        if it.get("direction"):
            params["direction"] = it["direction"]
        if ext.get("type") == "distance":
            params["depth"] = ext["distance"]["value"]
        if it.get("tip_angle"):
            params["tip_angle"] = "%.4f deg" % math.degrees(it["tip_angle"])
        ht = it.get("hole_type", 0)
        if ht == 1 and it.get("cb_diameter"):
            params.update(type="counterbore", cb_diameter=it["cb_diameter"]["value"], cb_depth=it["cb_depth"]["value"])
        elif ht == 2 and it.get("cs_diameter"):
            params.update(type="countersink", cs_diameter=it["cs_diameter"]["value"],
                          cs_angle="%.4f deg" % math.degrees(it.get("cs_angle") or math.radians(90)))
        if it.get("bodies"):
            params["targets"] = [self.body(b) for b in it["bodies"]]
        self.call("solid.hole", **params)
        return "ok"

    def RemoveFeature(self, it):
        b = self.body(it["remove"])
        try:
            self.call("solid.remove", bodies=[b])
        except Exception:
            self.call("solid.remove", body=b)
        return "removed " + b

    def _new_names(self, it):
        after, prev = it.get("after") or {}, self.prev_after
        return [n for n in after if n not in prev]

    def MoveFeature(self, it):
        if "matrix" not in it:
            raise ValueError("move not read: %s" % (it.get("field_errors") or {}).get("matrix", "?"))
        ins = it.get("inputs") or []
        occ = [i for i in ins if i.get("kind") != "BRepBody"]
        if occ:
            raise ValueError("moves %s (only bodies are translated)" % occ[0].get("kind"))
        names = [self.body(i["name"]) for i in ins]
        a = it["matrix"]
        rows = [[round(a[r * 4 + c], 9) for c in range(4)] for r in range(3)]
        self.call("solid.move", bodies=names, matrix=rows, tolerance=1e-4, name=it.get("name"))
        return "%d bodies" % len(names)

    def CopyPasteBody(self, it):
        srcs = [s["name"] for s in it.get("sources") or [] if s.get("kind") == "BRepBody"]
        if not srcs:
            raise ValueError("no source bodies read")
        r = self.call("solid.move", bodies=[self.body(s) for s in srcs], copy=True, translate=[0, 0, 0],
                      name=it.get("name"))
        new = self._new_names(it) or it.get("bodies") or []
        self.name_created(r, new, it.get("after"), it.get("after_center"))
        return "%d copies" % len(r.get("created_bodies") or [])

    def SplitBodyFeature(self, it):
        tool = it.get("tool") or {}
        bodies = it.get("split_bodies") or []
        if not bodies or not tool:
            raise ValueError("split not read: %s" % it.get("field_errors"))
        out = []
        if tool.get("kind") == "BRepBody":  # split by a whole body: the part inside it and the part outside
            if not tool.get("body"):
                raise ValueError("split by a body whose name the dump did not record (export the history again)")
            t_sc = self.body(tool["body"])
            for b in bodies:
                sc_b = self.body(b)
                before = {x["name"] for x in self.d.measure().get("bodies", [])}
                r = self.call("solid.move", bodies=[sc_b], copy=True, translate=[0, 0, 0])
                cp = (r.get("created_bodies") or [None])[0]
                self.call("solid.combine", target=cp, tools=[t_sc], operation="intersect", keep_tools=True)
                self.call("solid.combine", target=sc_b, tools=[t_sc], operation="cut", keep_tools=True)
                pieces = [x["name"] for x in self.d.measure().get("bodies", []) if x["name"] not in before]
                new = [n for n in self._new_names(it) if n.startswith(b.split(" (")[0])] or self._new_names(it)
                self.name_created({"created_bodies": [sc_b] + pieces}, [b] + new, it.get("after"),
                                  it.get("after_center"))
                out += pieces
            return "%d pieces (split by body %s)" % (len(out), t_sc)
        for b in bodies:
            sc_b = self.body(b)
            params = {"body": sc_b, "name": it.get("name")}
            if tool.get("kind") == "ConstructionPlane" or tool.get("planar"):
                params["plane"] = {"origin": tool["origin"], "normal": tool["normal"]}
            elif tool.get("kind") == "BRepFace":
                params["tool"] = {"body": self.body(tool["body"]), "point": tool["origin"]}
            else:
                raise ValueError("split tool %s" % tool.get("kind"))
            r = self.call("solid.split_body", **params)
            out += r.get("created_bodies") or []
            # pair every piece (the one that kept the name too) with Fusion's pieces by size and place
            new = [n for n in self._new_names(it) if n.startswith(b.split(" (")[0])] or self._new_names(it)
            self.name_created({"created_bodies": [sc_b] + list(r.get("created_bodies") or [])}, [b] + new,
                              it.get("after"), it.get("after_center"))
        return "%d new pieces" % len(out)

    def DeleteFaceFeature(self, it):
        faces = it.get("faces") or []
        if not faces:
            raise ValueError("deleted faces not read")
        groups = {}
        for f in faces:
            groups.setdefault(f.get("body"), []).append([round(c, 6) for c in f["point"]])
        for b, pts in groups.items():
            params = {"faces": pts, "heal": True, "name": it.get("name")}
            if b:
                params["body"] = self.body(b)
            self.call("face.delete", **params)
        return "%d faces" % len(faces)

    # ---- step-by-step check against Fusion's volumes
    def compare(self, it, prev_after):
        after = it.get("after")
        if not after:
            return None
        changed = [n for n, v in after.items() if prev_after.get(n) != v]
        changed += [n for n in (it.get("after_center") or {}) if n in after and n not in changed]  # moved (v2)
        if not changed:
            return None
        try:
            allb = {b["name"]: b for b in self.d.measure().get("bodies", [])}
        except Exception:
            return None
        centers = it.get("after_center") or {}
        bad = []
        for n in changed:
            fv = after[n]
            b = allb.get(self.body(n))
            sv = b.get("volume_mm3") if b else None
            if fv is None:
                continue
            if sv is None or abs(sv - fv) > max(0.05, 0.0001 * abs(fv)):
                bad.append("%s fusion %.3f solidcraft %s" % (n, fv, "missing" if sv is None else "%.3f" % sv))
            elif n in centers and b.get("bbox"):
                c = [(b["bbox"]["min"][i] + b["bbox"]["max"][i]) / 2 for i in range(3)]
                dd = math.dist(c, centers[n])
                if dd > 0.05:
                    bad.append("%s in the wrong place: %.3f mm off (fusion %s, solidcraft %s)" % (
                        n, dd, centers[n], [round(v, 3) for v in c]))
        return bad

    # ---- driver
    def run(self, data, check=True):
        prev_after = {}
        self.first_divergence = None
        self.user_params = set()
        for p in data.get("params") or []:  # Fusion user parameters become SolidCraft parameters
            try:
                self.d.call("parameters.add", name=p["name"], expression=p["expr"])
                self.user_params.add(p["name"])
            except Exception as e:
                self.report.append({"index": -1, "type": "Parameter", "name": p["name"], "status": "failed",
                                    "why": str(e).splitlines()[0][:200]})
        for it in data["timeline"]:
            self.prev_after = prev_after
            t = it.get("type", "?")
            rec = {"index": it["index"], "type": t, "name": it.get("name")}
            if t in IGNORED:
                continue
            if it.get("suppressed"):
                rec.update(status="skipped", why="suppressed in Fusion")
            elif t not in SUPPORTED:
                rec.update(status="unsupported", why=t)
            elif t in NEEDS_V2 and not data.get("dump_version"):
                rec.update(status="unsupported", why=t + " (dump before v2: export the history again)")
            elif it.get("error"):
                rec.update(status="failed", why="dump: " + it["error"])
            else:
                try:
                    rec.update(status="ok", note=getattr(self, t)(it))
                except Exception as e:
                    rec.update(status="failed", why=str(e).splitlines()[0][:300])
                    try:
                        self.call("sketch.finish")
                    except Exception:
                        pass
            if check and t != "Sketch":
                bad = self.compare(it, prev_after)
                if bad:
                    rec["mismatch"] = bad[:5]
                    if self.first_divergence is None:
                        self.first_divergence = {"index": it["index"], "name": it.get("name"), "type": t,
                                                 "status": rec["status"], "mismatch": bad[:5]}
            if it.get("after"):
                prev_after = it["after"]
            self.report.append(rec)


def main():
    src, out = Path(sys.argv[1]), Path(sys.argv[2])
    rep_path = Path(sys.argv[3]) if len(sys.argv) > 3 else out.with_suffix(".report.json")
    data = json.loads(src.read_text(encoding="utf-8"))
    with sc.headless() as d:
        tr = Translator(d)
        tr.run(data)
        # Renaming bodies at the end made a saved design recompute with a combine of a body with
        # itself, so names stay as SolidCraft gave them; the report maps them to Fusion's names.
        meas = d.measure()
        tmp = Path.cwd() / out.name  # the session may only write into the working folder
        d.call("file.save", path=str(tmp))
    out.parent.mkdir(parents=True, exist_ok=True)
    if tmp.resolve() != out.resolve():
        tmp.replace(out)
    sc_bodies = {b["name"]: b for b in meas.get("bodies", [])}
    compare = []
    for fb in data["bodies"]:
        b = sc_bodies.get(tr.body(fb["name"]))
        compare.append({"body": fb["name"], "solidcraft_body": tr.body(fb["name"]), "visible": fb["visible"],
                        "fusion_mm3": round(fb["volume_mm3"] or 0, 3),
                        "solidcraft_mm3": round(b["volume_mm3"], 3) if b else None,
                        "match": bool(b) and abs(b["volume_mm3"] - (fb["volume_mm3"] or 0)) <= max(0.05, 0.0001 * (fb["volume_mm3"] or 0))})
    counts = {}
    for r in tr.report:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    rep = {"design": data["name"], "steps": counts, "first_divergence": tr.first_divergence, "bodies": compare,
           "extra_solidcraft_bodies": sorted(set(sc_bodies) - {tr.body(b["name"]) for b in data["bodies"]}),
           "timeline": tr.report}
    rep_path.write_text(json.dumps(rep, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({"steps": counts, "bodies_matched": sum(c["match"] for c in compare), "bodies": len(compare)}))


if __name__ == "__main__":
    main()
