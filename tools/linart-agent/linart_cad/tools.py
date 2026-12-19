"""LinArt CAD agent tools: a small, forgiving modelling vocabulary on top of SolidCraft.

Made for local models (even ~20-30B): about 25 tools, flat arguments (numbers, strings,
booleans, short lists), millimetres everywhere, Z up, bodies addressed by name, faces and
edges by words ("top", "vertical") instead of coordinates. Every call returns one short line
saying what happened plus the bodies that now exist, and a failure says what to do instead
rather than raising.

Conventions the descriptions repeat for the model:
  - units mm, angles degrees, Z is up, the floor is z = 0
  - a box's x, y, z is its lower front-left corner unless centered=true (then x, y is the
    centre of its footprint and z still its bottom)
  - faces: top, bottom, front (-Y), back (+Y), left (-X), right (+X)
"""
from __future__ import annotations

import inspect
import math
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

import solidcraft as sc

FACES = {
    "top": (2, 1), "bottom": (2, -1),
    "right": (0, 1), "left": (0, -1),
    "back": (1, 1), "front": (1, -1),
}
FACE_WORDS = list(FACES)
EDGE_WORDS = ["all", "vertical", "top", "bottom", "top_outer", "bottom_outer", "horizontal"]
TOOLS: dict[str, dict] = {}


class CadError(Exception):
    """A mistake the model can fix: the message says how."""


def tool(desc: str, **params: str):
    """Register a method as an agent tool. `params` holds one line of help per argument."""
    def wrap(fn: Callable):
        sig = inspect.signature(fn)
        props, required = {}, []
        for name, p in sig.parameters.items():
            if name == "self":
                continue
            ann = p.annotation if isinstance(p.annotation, str) else getattr(p.annotation, "__name__", "str")
            typ = {"float": "number", "int": "integer", "bool": "boolean", "str": "string",
                   "list": "array"}.get(ann.split("|")[0].strip(), "string")
            prop: dict[str, Any] = {"type": typ, "description": params.get(name, "")}
            if typ == "array":
                prop["items"] = {"type": "array", "items": {"type": "number"}} if name == "points" else {"type": "string"}
            enums = {"face": FACE_WORDS, "from_face": FACE_WORDS, "on_face": FACE_WORDS,
                     "open_face": FACE_WORDS + ["none"], "edges": EDGE_WORDS, "plane": ["XY", "XZ", "YZ"],
                     "axis": ["x", "y", "z"],
                     "shape": ["rectangle", "rounded_rectangle", "circle", "polygon", "slot", "points"]}
            if name in enums:
                prop["enum"] = enums[name]
            if name == "operation":
                prop["enum"] = ["join", "cut", "intersect"] if fn.__name__ == "combine" else ["new", "join", "cut"]
            if name == "format":
                prop["enum"] = ["stl", "3mf", "bambu"]
            if p.default is inspect.Parameter.empty:
                required.append(name)
            elif p.default is not None:
                prop["default"] = p.default
            props[name] = prop
        TOOLS[fn.__name__] = {"name": fn.__name__, "description": desc, "fn": fn,
                              "schema": {"type": "object", "properties": props, "required": required}}
        return fn
    return wrap


def _num(v, name="value"):
    try:
        return float(v)
    except (TypeError, ValueError):
        raise CadError("%s must be a number in mm, got %r" % (name, v))


def _hull(pts):
    """2D convex hull (monotone chain), counter-clockwise."""
    pts = sorted(set((round(x, 6), round(y, 6)) for x, y in pts))
    if len(pts) <= 2:
        return pts

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
    lower, upper = [], []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return lower[:-1] + upper[:-1]


def _dist_to_hull(p, hull):
    if len(hull) < 2:
        return 0.0
    best = math.inf
    for i in range(len(hull)):
        a, b = hull[i], hull[(i + 1) % len(hull)]
        dx, dy = b[0] - a[0], b[1] - a[1]
        L = dx * dx + dy * dy
        t = 0.0 if L == 0 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L))
        best = min(best, math.hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy))
    return best


def _bool(v):
    if isinstance(v, str):
        return v.strip().lower() in ("true", "yes", "1", "y")
    return bool(v)


class Cad:
    """One design. Headless by default; LINART_CAD_CONNECT=127.0.0.1:7878 drives the open app
    (start it with `solidcraft --control 7878`) so a person can watch the model being built."""

    def __init__(self, design: str | None = None, connect: str | None = None, workdir: str | None = None):
        self.workdir = Path(workdir or os.environ.get("LINART_CAD_DIR") or Path.home() / "Documents" / "LinArtCAD")
        self.workdir.mkdir(parents=True, exist_ok=True)
        self.connect_to = connect or os.environ.get("LINART_CAD_CONNECT")
        self.d = None
        self._sk = 0
        self._open(design)

    # ------------------------------------------------------------------ session plumbing
    def _open(self, design: str | None):
        if self.d is not None:
            try:
                self.d.close()
            except Exception:
                pass
        if self.connect_to:
            self.d = sc.connect(self.connect_to)
            if design:
                self.d.tool("open", path=str(design))
        else:
            os.chdir(self.workdir)  # a headless session reads and writes its working folder
            self.d = sc.headless(design=str(design) if design else None,
                                 allow_paths=[str(self.workdir), str(Path.home())])

    def close(self):
        try:
            self.d.close()
        except Exception:
            pass

    def _call(self, cmd: str, **params):
        try:
            return self.d.call(cmd, **params)
        except Exception as e:  # turn engine errors into one readable line
            msg = str(e).replace("execute: ", "").splitlines()[0]
            raise CadError(msg[:400])

    def _bodies(self) -> dict[str, dict]:
        try:
            return {b["name"]: b for b in self.d.measure().get("bodies", [])}
        except Exception:
            return {}

    def _body(self, name: str) -> dict:
        bodies = self._bodies()
        if name in bodies:
            return bodies[name]
        low = {k.lower(): k for k in bodies}
        if name and str(name).lower() in low:
            return bodies[low[str(name).lower()]]
        raise CadError("there is no body called %r. Bodies now: %s" % (name, ", ".join(bodies) or "none"))

    def _free_name(self, want: str) -> str:
        bodies = self._bodies()
        if want not in bodies:
            return want
        n = 2
        while "%s %d" % (want, n) in bodies:
            n += 1
        return "%s %d" % (want, n)

    def _summary(self, limit=15) -> list[dict]:
        out = []
        for b in list(self._bodies().values())[:limit]:
            lo, hi = b["bbox"]["min"], b["bbox"]["max"]
            out.append({"name": b["name"],
                        "size": [round(hi[i] - lo[i], 2) for i in range(3)],
                        "min": [round(v, 2) for v in lo], "max": [round(v, 2) for v in hi],
                        "volume_mm3": round(b.get("volume_mm3") or 0, 1)})
        return out

    def _rename_created(self, reply: dict, name: str | None) -> str | None:
        created = (reply or {}).get("created_bodies") or []
        if not created:
            return None
        if name and created[0] != name:
            want = self._free_name(name)
            try:
                r = self._call("body.rename", body=created[0], name=want)
                return (r or {}).get("name") or want
            except CadError:
                return created[0]
        return created[0]

    def _face_point(self, body: str, face: str) -> list[float]:
        """A point on the named outer face: the planar face facing that way that lies furthest out."""
        if face not in FACES:
            raise CadError("face must be one of %s" % ", ".join(FACE_WORDS))
        axis, sign = FACES[face]
        b = self._body(body)
        faces = self._call("model.faces", body=b["name"]).get("faces", [])
        best, best_v = None, -math.inf
        for f in faces:
            n = f.get("plane_normal")
            if not n or abs(n[axis] - sign) > 1e-6:
                continue
            v = sign * f["centroid"][axis]
            if v > best_v + 1e-9 or (abs(v - best_v) <= 1e-9 and f.get("area", 0) > (best or {}).get("area", 0)):
                best, best_v = f, v
        if not best:
            raise CadError("body %r has no flat %s face" % (body, face))
        return best["point"]

    def _edges(self, body: str, which: str) -> list[dict]:
        b = self._body(body)
        lo, hi = b["bbox"]["min"], b["bbox"]["max"]
        size = max(hi[i] - lo[i] for i in range(3)) or 1.0
        tol = 1e-4 * size + 1e-6
        edges = self._call("model.edges", body=b["name"]).get("edges", [])
        hull = _hull([(p[0], p[1]) for e in edges for p in (e["start"], e["end"], e["mid"])])
        htol = max(0.02, 1e-4 * size)

        def outer(e):  # the edge runs along the body's outline seen from above
            return all(_dist_to_hull((p[0], p[1]), hull) <= htol for p in (e["start"], e["end"], e["mid"]))
        outer_z = [e["mid"][2] for e in edges
                   if max(e["start"][2], e["end"][2], e["mid"][2]) - min(e["start"][2], e["end"][2], e["mid"][2]) <= tol
                   and outer(e)]
        out = []
        for e in edges:
            s, t, m = e["start"], e["end"], e["mid"]
            zs = (s[2], t[2], m[2])
            flat = max(zs) - min(zs) <= tol
            straight_z = abs(s[0] - t[0]) <= tol and abs(s[1] - t[1]) <= tol and abs(m[0] - s[0]) <= tol \
                and abs(m[1] - s[1]) <= tol and abs(s[2] - t[2]) > tol
            at_top, at_bottom = flat and abs(m[2] - hi[2]) <= tol, flat and abs(m[2] - lo[2]) <= tol
            if which in ("top_outer", "bottom_outer"):
                level = (max(outer_z) if which == "top_outer" else min(outer_z)) if outer_z else None
                ok = flat and level is not None and abs(m[2] - level) <= tol and outer(e)
            else:
                ok = {"all": True, "vertical": straight_z, "horizontal": flat,
                      "top": at_top, "bottom": at_bottom}.get(which)
            if ok is None:
                raise CadError("edges must be one of %s" % ", ".join(EDGE_WORDS))
            if ok:
                out.append({"body": b["name"], "index": e["index"]})
        if not out:
            raise CadError("no %s edges on %r" % (which, body))
        return out

    def _ok(self, msg: str, **extra) -> dict:
        r = {"ok": True, "message": msg, "bodies": self._summary()}
        r.update(extra)
        return r

    def _next_sketch(self, name):
        self._sk += 1
        return "Sk_%s_%d" % ("".join(c if c.isalnum() else "_" for c in (name or "s"))[:20], self._sk)

    # ------------------------------------------------------------------ tools: design
    @tool("Start a new empty design (everything not saved is lost).")
    def new_design(self) -> dict:
        self._open(None)
        return self._ok("new empty design")

    @tool("Open a saved design (.sc file, or a STEP file to import).",
          path="full path to a .sc, .step or .stp file")
    def open_design(self, path: str) -> dict:
        p = Path(path)
        if not p.exists():
            raise CadError("file not found: %s" % path)
        if p.suffix.lower() in (".step", ".stp"):
            self._open(None)
            self._call("file.insert_step", path=str(p))
        else:
            self._open(str(p))
        return self._ok("opened %s" % p.name)

    @tool("Save the design as a .sc file.", path="file name or full path; .sc is added if missing")
    def save(self, path: str) -> dict:
        p = Path(path)
        if p.suffix.lower() != ".sc":
            p = p.with_suffix(".sc")
        if not p.is_absolute():
            p = self.workdir / p
        p.parent.mkdir(parents=True, exist_ok=True)
        self._call("file.save", path=str(p))
        return self._ok("saved %s" % p, path=str(p))

    @tool("Export bodies for 3D printing: STL, 3MF, or a Bambu Studio project (one filament slot per body colour).",
          path="file name or full path", format="stl, 3mf or bambu", bodies="body names to export; empty = all")
    def export(self, path: str, format: str = "3mf", bodies: list = None) -> dict:
        fmt = (format or "3mf").lower()
        p = Path(path)
        if not p.is_absolute():
            p = self.workdir / p
        p.parent.mkdir(parents=True, exist_ok=True)
        args = {"bodies": [self._body(b)["name"] for b in bodies]} if bodies else {}
        if fmt == "stl":
            p = p.with_suffix(".stl")
            self._call("file.export_stl", path=str(p), **args)
        elif fmt in ("3mf", "bambu"):
            raw = p.with_suffix(".3mf") if fmt == "3mf" else p.with_name(p.stem + ".raw.3mf")
            self._call("file.export_3mf", path=str(raw), **args)
            if fmt == "bambu":
                out = p.with_name(p.stem + ".bambu.3mf")
                conv = os.environ.get("SC2BAMBU") or str(Path.home() / "Code" / "solidcraft-bambu" / "sc2bambu.py")
                r = subprocess.run([sys.executable, conv, str(raw), "-o", str(out)], capture_output=True, text=True)
                if r.returncode != 0:
                    raise CadError("Bambu conversion failed: %s" % (r.stderr or r.stdout)[-300:])
                p = out
            else:
                p = raw
        else:
            raise CadError("format must be stl, 3mf or bambu")
        return self._ok("exported %s" % p, path=str(p))

    @tool("Take a picture of the design to check it visually (for models that can see images).",
          view="isometric, top, front, back, left, right or bottom", path="optional PNG file name")
    def screenshot(self, view: str = "isometric", path: str = "") -> dict:
        p = Path(path or "view_%s.png" % (view or "isometric"))
        if p.suffix.lower() != ".png":
            p = p.with_suffix(".png")
        if not p.is_absolute():
            p = self.workdir / p
        try:
            self.d.screenshot(path=str(p), view=(view or "isometric").lower())
        except Exception:
            self.d.screenshot(path=str(p))
        return self._ok("picture saved to %s" % p, path=str(p), image_path=str(p))

    @tool("Undo the last change.")
    def undo(self) -> dict:
        try:
            self.d.tool("undo")
        except Exception as e:
            raise CadError("nothing to undo (%s)" % str(e).splitlines()[0][:120])
        return self._ok("undone")

    @tool("List every body with its size, position (min and max corner) and volume.")
    def list_bodies(self) -> dict:
        return self._ok("%d bodies" % len(self._bodies()))

    @tool("Describe one body: size, bounding box, volume, number of faces and edges.", body="body name")
    def describe(self, body: str) -> dict:
        b = self._body(body)
        lo, hi = b["bbox"]["min"], b["bbox"]["max"]
        return self._ok("%s: %s mm, volume %.1f mm3, %s faces, %s edges" % (
            b["name"], " x ".join("%.2f" % (hi[i] - lo[i]) for i in range(3)), b.get("volume_mm3") or 0,
            b.get("faces"), b.get("edges")))

    # ------------------------------------------------------------------ tools: primitives
    @tool("Make a box (cuboid), or cut a box-shaped pocket/opening from a body.",
          name="name for the new body", width="size along X in mm", depth="size along Y in mm",
          height="size along Z in mm", x="X of the lower front-left corner (or centre if centered)",
          y="Y of the lower front-left corner (or centre if centered)", z="Z of the bottom",
          centered="true: x, y is the centre of the footprint", operation="new body, join to target, or cut from target",
          target="body to join to or cut from (for join/cut)")
    def box(self, name: str, width: float, depth: float, height: float, x: float = 0, y: float = 0, z: float = 0,
            centered: bool = False, operation: str = "new", target: str = "") -> dict:
        w, dp, h = _num(width, "width"), _num(depth, "depth"), _num(height, "height")
        if min(w, dp, h) <= 0:
            raise CadError("width, depth and height must be greater than 0")
        x, y, z = _num(x, "x"), _num(y, "y"), _num(z, "z")
        corner = [x - w / 2, y - dp / 2, z] if _bool(centered) else [x, y, z]
        return self._feature("solid.box", name, operation, target, length=w, width=dp, height=h, corner=corner)

    @tool("Make a cylinder (standing, or lying along X or Y), or cut a round hole/pocket with operation=cut.",
          name="name for the new body", diameter="diameter in mm", height="length along the axis in mm",
          x="X of the base centre", y="Y of the base centre", z="Z of the base centre",
          axis="direction of the cylinder: z (standing, default), x or y",
          operation="new body, join to target, or cut from target", target="body to join to or cut from")
    def cylinder(self, name: str, diameter: float, height: float, x: float = 0, y: float = 0, z: float = 0,
                 axis: str = "z", operation: str = "new", target: str = "") -> dict:
        d, h = _num(diameter, "diameter"), _num(height, "height")
        if d <= 0 or h <= 0:
            raise CadError("diameter and height must be greater than 0")
        return self._feature("solid.cylinder", name, operation, target, diameter=d, height=h,
                             base=[_num(x), _num(y), _num(z)], axis=(axis or "z").upper())

    @tool("Make a sphere.", name="name for the new body", diameter="diameter in mm",
          x="X of the centre", y="Y of the centre", z="Z of the centre",
          operation="new, join or cut", target="body to join to or cut from")
    def sphere(self, name: str, diameter: float, x: float = 0, y: float = 0, z: float = 0,
               operation: str = "new", target: str = "") -> dict:
        return self._feature("solid.sphere", name, operation, target, diameter=_num(diameter, "diameter"),
                             center=[_num(x), _num(y), _num(z)])

    def _feature(self, cmd: str, name: str, operation: str, target: str, **params) -> dict:
        op = (operation or "new").lower()
        if op not in ("new", "join", "cut"):
            raise CadError("operation must be new, join or cut")
        if op != "new":
            if not target:
                raise CadError("operation %s needs target: the body to %s" % (op, "join to" if op == "join" else "cut from"))
            params["targets"] = [self._body(target)["name"]]
        params["operation"] = op
        if op == "new":
            params["body_name"] = self._free_name(name or "Body")
        r = self._call(cmd, **params)
        what = cmd.split(".")[-1]
        if op == "new":
            made = self._rename_created(r, name)
            return self._ok("made %s %r" % (what, made), body=made)
        return self._ok("%s %s %r" % ("joined" if op == "join" else "cut", what, self._body(target)["name"]))

    # ------------------------------------------------------------------ tools: sketch + extrude
    @tool("Draw one 2D shape on a plane and extrude it: a new body, or join/cut it into a body. "
          "Use it for plates, rounded plates, slots, polygons, custom outlines and cut-outs.",
          name="name for the new body", shape="rectangle, rounded_rectangle, circle, polygon, slot or points",
          plane="XY = horizontal (extrudes up +Z), XZ = vertical front plane (extrudes toward -Y), "
                "YZ = vertical side plane (extrudes toward +X)",
          offset="where the plane sits along its normal: XY -> the Z to start at; XZ -> -Y position; YZ -> the X",
          cx="shape centre on the plane's first axis (XY: X, XZ: X, YZ: Y)",
          cy="shape centre on the plane's second axis (XY: Y, XZ: Z, YZ: Z)",
          width="rectangle/rounded_rectangle: size on the first axis; slot: overall length; polygon: across corners",
          length="rectangle/rounded_rectangle: size on the second axis; slot: slot width",
          diameter="circle diameter", radius="rounded_rectangle corner radius", sides="polygon: number of sides",
          points="shape=points: list of [a, b] corners in plane coordinates, in order",
          height="extrude distance in mm; negative goes the other way",
          operation="new body, join to target, or cut from target", target="body to join to or cut from",
          through="true: cut through everything (height then only sets the direction)")
    def extrude_shape(self, name: str, shape: str, height: float, plane: str = "XY", offset: float = 0,
                      cx: float = 0, cy: float = 0, width: float = 0, length: float = 0, diameter: float = 0,
                      radius: float = 0, sides: int = 6, points: list = None, operation: str = "new",
                      target: str = "", through: bool = False) -> dict:
        shape = (shape or "").lower()
        pl = (plane or "XY").upper()
        if pl not in ("XY", "XZ", "YZ"):
            raise CadError("plane must be XY, XZ or YZ")
        cx, cy, off = _num(cx, "cx"), _num(cy, "cy"), _num(offset, "offset")
        sname = self._next_sketch(name)
        # XZ's sketch normal is -Y in SolidCraft: an offset moves the plane along it
        self._call("sketch.create", plane=pl, offset=off, name=sname)
        try:
            if shape == "rectangle":
                w, l = _num(width, "width"), _num(length, "length")
                if w <= 0 or l <= 0:
                    raise CadError("rectangle needs width and length > 0")
                self._call("sketch.rectangle.center", center=[cx, cy], corner=[cx + w / 2, cy + l / 2])
            elif shape == "rounded_rectangle":
                w, l, r = _num(width, "width"), _num(length, "length"), _num(radius, "radius")
                if w <= 0 or l <= 0:
                    raise CadError("rounded_rectangle needs width and length > 0")
                if r <= 0 or r * 2 >= min(w, l):
                    raise CadError("radius must be > 0 and less than half of the shorter side (%.2f)" % (min(w, l) / 2))
                self._call("sketch.rectangle.rounded", p0=[cx - w / 2, cy - l / 2], p1=[cx + w / 2, cy + l / 2], radius=r)
            elif shape == "circle":
                d = _num(diameter, "diameter")
                if d <= 0:
                    raise CadError("circle needs diameter > 0")
                self._call("sketch.circle.center", center=[cx, cy], radius=d / 2)
            elif shape == "polygon":
                w = _num(width, "width")
                if w <= 0 or int(sides) < 3:
                    raise CadError("polygon needs width (across corners) > 0 and sides >= 3")
                self._call("sketch.polygon.inscribed", center=[cx, cy], radius=w / 2, sides=int(sides))
            elif shape == "slot":
                w, l = _num(width, "width"), _num(length, "length")
                if l <= 0 or w <= l:
                    raise CadError("slot needs length (slot width) > 0 and width (overall length) > length")
                half = (w - l) / 2
                self._call("sketch.slot.center_to_center", p0=[cx - half, cy], p1=[cx + half, cy], width=l)
            elif shape == "points":
                pts = [[_num(p[0]), _num(p[1])] for p in (points or [])]
                if len(pts) < 3:
                    raise CadError("points needs at least 3 [a, b] pairs")
                if pts[0] != pts[-1]:
                    pts.append(pts[0])
                self._call("sketch.line", points=pts)
            else:
                raise CadError("shape must be rectangle, rounded_rectangle, circle, polygon, slot or points")
            self._call("sketch.finish")
        except Exception:
            try:
                self._call("sketch.cancel")
            except Exception:
                pass
            raise
        return self._extrude(sname, name, height, operation, target, _bool(through))

    def _extrude(self, sketch, name, height, operation, target, through=False):
        op = (operation or "new").lower()
        params: dict[str, Any] = {"sketch": sketch, "operation": op}
        h = _num(height, "height")
        if through:
            params["through_all"] = True
            if h < 0:
                params["direction"] = "negative"
        else:
            if h == 0:
                raise CadError("height must not be 0")
            params["distance"] = abs(h)
            if h < 0:
                params["direction"] = "negative"
        if op in ("join", "cut"):
            if not target:
                raise CadError("operation %s needs target" % op)
            params["targets"] = [self._body(target)["name"]]
        elif op == "new":
            params["body_name"] = self._free_name(name or "Body")
        else:
            raise CadError("operation must be new, join or cut")
        r = self._call("solid.extrude", **params)
        if op == "new":
            made = self._rename_created(r, name)
            return self._ok("extruded %r" % made, body=made)
        return self._ok("%s %r" % ("joined to" if op == "join" else "cut from", self._body(target)["name"]))

    # ------------------------------------------------------------------ tools: features
    @tool("Drill a hole into a body from one of its faces. u, v are coordinates on that face: "
          "top/bottom: u = X, v = Y; front/back: u = X, v = Z; left/right: u = Y, v = Z.",
          body="body to drill", u="first coordinate on the face (see above)", v="second coordinate on the face",
          diameter="hole diameter in mm (not needed if screw is given)",
          depth="depth in mm; 0 = through the whole body", from_face="face the hole starts on",
          screw="optional screw size for a clearance hole, e.g. M3 (sets the diameter)",
          countersink="true: countersunk for a flat-head screw (needs screw)",
          counterbore="true: counterbore for a socket-head screw (needs screw)")
    def hole(self, body: str, u: float, v: float, diameter: float = 3.0, depth: float = 0, from_face: str = "top",
             screw: str = "", countersink: bool = False, counterbore: bool = False) -> dict:
        b = self._body(body)
        lo, hi = b["bbox"]["min"], b["bbox"]["max"]
        face = (from_face or "top").lower()
        if face not in FACES:
            raise CadError("from_face must be one of %s" % ", ".join(FACE_WORDS))
        axis, sign = FACES[face]
        u, v = _num(u, "u"), _num(v, "v")
        others = [i for i in range(3) if i != axis]
        if not (lo[others[0]] - 1e-6 <= u <= hi[others[0]] + 1e-6 and lo[others[1]] - 1e-6 <= v <= hi[others[1]] + 1e-6):
            raise CadError("(%g, %g) is outside the %s face of %r, which spans %s %.2f..%.2f and %s %.2f..%.2f" % (
                u, v, face, b["name"], "XYZ"[others[0]], lo[others[0]], hi[others[0]],
                "XYZ"[others[1]], lo[others[1]], hi[others[1]]))
        pos = [0.0, 0.0, 0.0]
        pos[others[0]], pos[others[1]] = u, v
        pos[axis] = (hi[axis] if sign > 0 else lo[axis]) + sign * 1.0  # just outside, drilled inwards
        direction = [0.0, 0.0, 0.0]
        direction[axis] = -float(sign)
        full = hi[axis] - lo[axis]
        dep = _num(depth, "depth") if depth else full + 0.01
        params: dict[str, Any] = {"position": pos, "direction": direction, "targets": [b["name"]], "depth": dep}
        if screw:
            params["clearance"] = str(screw).upper().replace(" ", "")
            if _bool(countersink):
                params["head"] = "ISO 10642"
            elif _bool(counterbore):
                params["head"] = "ISO 4762"
        else:
            dd = _num(diameter, "diameter")
            if dd <= 0:
                raise CadError("diameter must be > 0")
            params["diameter"] = dd
        self._call("solid.hole", **params)
        return self._ok("drilled %s hole in %r at (%g, %g) from %s" % (
            screw or "%g mm" % params.get("diameter", 0), b["name"], u, v, face))

    @tool("Round edges of a body. A radius too big for the part is reduced to the largest that fits.",
          body="body name", radius="fillet radius in mm",
          edges="which edges: all, vertical (corners of a box), top, bottom, top_outer, bottom_outer, horizontal")
    def fillet(self, body: str, radius: float, edges: str = "all") -> dict:
        r = _num(radius, "radius")
        sel = self._edges(body, (edges or "all").lower())
        try:
            rep = self._call("solid.fillet", edges=sel, radius=r, body=sel[0]["body"])
        except CadError:
            rep = self._call("solid.fillet", edges=sel, radius=r, body=sel[0]["body"], fit="reduce")
        applied = (rep or {}).get("radius_applied")
        note = " (reduced to %.2f mm to fit)" % applied if applied and applied < r - 1e-9 else ""
        return self._ok("rounded %d %s edges of %r with r=%g%s" % (len(sel), edges, sel[0]["body"], r, note))

    @tool("Bevel (chamfer) edges of a body.", body="body name", distance="chamfer size in mm",
          edges="which edges: all, vertical, top, bottom, top_outer, bottom_outer, horizontal")
    def chamfer(self, body: str, distance: float, edges: str = "all") -> dict:
        sel = self._edges(body, (edges or "all").lower())
        self._call("solid.chamfer", edges=sel, distance=_num(distance, "distance"), body=sel[0]["body"])
        return self._ok("chamfered %d %s edges of %r" % (len(sel), edges, sel[0]["body"]))

    @tool("Hollow a body out, leaving walls of the given thickness, optionally open on one face.",
          body="body name", thickness="wall thickness in mm", open_face="face to leave open, or none for closed")
    def shell(self, body: str, thickness: float, open_face: str = "top") -> dict:
        b = self._body(body)
        t = _num(thickness, "thickness")
        of = (open_face or "none").lower()
        faces = [] if of == "none" else [self._face_point(b["name"], of)]
        self._call("solid.shell", faces=faces, thickness=t, body=b["name"])
        return self._ok("hollowed %r, walls %g mm, open %s" % (b["name"], t, of))

    @tool("Combine two bodies: join (union), cut (subtract tool_body from target) or intersect.",
          target="body that keeps the result", tool_body="the other body", operation="join, cut or intersect",
          keep_tool="true: keep the tool body afterwards")
    def combine(self, target: str, tool_body: str, operation: str = "join", keep_tool: bool = False) -> dict:
        op = (operation or "join").lower()
        if op not in ("join", "cut", "intersect"):
            raise CadError("operation must be join, cut or intersect")
        t, k = self._body(target)["name"], self._body(tool_body)["name"]
        if t == k:
            raise CadError("target and tool_body must be different bodies")
        self._call("solid.combine", target=t, tools=[k], operation=op, keep_tools=_bool(keep_tool), touching="one_body")
        return self._ok("%s %r with %r" % (op, t, k))

    @tool("Move and/or rotate a body (or a copy of it).",
          body="body name", dx="move along X mm", dy="move along Y mm", dz="move along Z mm",
          rotate="rotation in degrees about the body's own centre", axis="rotation axis x, y or z",
          copy="true: move a copy and keep the original", new_name="name for the copy")
    def move(self, body: str, dx: float = 0, dy: float = 0, dz: float = 0, rotate: float = 0, axis: str = "z",
             copy: bool = False, new_name: str = "") -> dict:
        b = self._body(body)
        lo, hi = b["bbox"]["min"], b["bbox"]["max"]
        params: dict[str, Any] = {"bodies": [b["name"]], "translate": [_num(dx), _num(dy), _num(dz)]}
        if _num(rotate):
            params.update(angle="%g deg" % _num(rotate, "rotate"),
                          axis={"x": [1, 0, 0], "y": [0, 1, 0], "z": [0, 0, 1]}.get((axis or "z").lower(), [0, 0, 1]),
                          origin=[(lo[i] + hi[i]) / 2 for i in range(3)])
        if _bool(copy):
            params["copy"] = True
        r = self._call("solid.move", **params)
        if _bool(copy):
            made = self._rename_created(r, new_name or b["name"] + " copy")
            return self._ok("copied %r to %r" % (b["name"], made), body=made)
        return self._ok("moved %r" % b["name"])

    @tool("Mirror a body across a plane: makes a mirrored copy, or joins the mirror image to the body.",
          body="body name", plane="YZ mirrors along X (left-right), XZ along Y (front-back), XY along Z (up-down)",
          at="position of the mirror plane along its normal (YZ: X, XZ: Y, XY: Z)",
          join="true: join the mirror image to the original", new_name="name for the mirrored copy")
    def mirror(self, body: str, plane: str = "YZ", at: float = 0, join: bool = False, new_name: str = "") -> dict:
        b = self._body(body)
        n = {"YZ": [1, 0, 0], "XZ": [0, 1, 0], "XY": [0, 0, 1]}.get((plane or "YZ").upper())
        if not n:
            raise CadError("plane must be YZ, XZ or XY")
        a = _num(at, "at")
        r = self._call("solid.mirror", bodies=[b["name"]],
                       plane={"origin": [n[0] * a, n[1] * a, n[2] * a], "normal": n}, combine=_bool(join))
        if _bool(join):
            return self._ok("mirrored %r into itself" % b["name"])
        made = self._rename_created(r, new_name or b["name"] + " mirrored")
        return self._ok("mirrored %r to %r" % (b["name"], made), body=made)

    @tool("Repeat a body in a row or grid of copies along X (and Y).",
          body="body name", count_x="number along X including the original", spacing_x="distance between copies on X",
          count_y="number along Y including the original", spacing_y="distance between copies on Y",
          join="true: join all copies with the original into one body")
    def pattern_grid(self, body: str, count_x: int = 2, spacing_x: float = 10, count_y: int = 1,
                     spacing_y: float = 10, join: bool = False) -> dict:
        b = self._body(body)
        params: dict[str, Any] = {"bodies": [b["name"]], "dir1": [1, 0, 0], "count1": max(1, int(count_x)),
                                  "spacing1": _num(spacing_x), "join": _bool(join)}
        if int(count_y) > 1:
            params.update(dir2=[0, 1, 0], count2=int(count_y), spacing2=_num(spacing_y))
        self._call("solid.pattern.rectangular", **params)
        return self._ok("patterned %r %dx%d" % (b["name"], int(count_x), int(count_y)))

    @tool("Repeat a body around a vertical axis (circular pattern).",
          body="body name", count="number of copies including the original", cx="X of the axis", cy="Y of the axis",
          angle="total angle in degrees (360 = full circle)", join="true: join copies with the original")
    def pattern_circle(self, body: str, count: int, cx: float = 0, cy: float = 0, angle: float = 360,
                       join: bool = False) -> dict:
        b = self._body(body)
        self._call("solid.pattern.circular", bodies=[b["name"]],
                   axis={"origin": [_num(cx), _num(cy), 0], "dir": [0, 0, 1]},
                   count=int(count), angle="%g deg" % _num(angle), join=_bool(join))
        return self._ok("patterned %r %d times around (%g, %g)" % (b["name"], int(count), _num(cx), _num(cy)))

    @tool("Write text on a flat face of a body: engraved (cut in) or embossed (raised). For labels and logos.",
          body="body name", text="the text", on_face="face to write on",
          u="text position, first face coordinate (top/bottom: X, front/back: X, left/right: Y)",
          v="text position, second face coordinate (top/bottom: Y, sides: Z)",
          size="capital letter height in mm (3 or more for a 0.4 mm nozzle)", depth="engrave/emboss depth in mm",
          raised="true: embossed (raised); false: engraved", center="true: u, v is the middle of the text")
    def text(self, body: str, text: str, u: float, v: float, on_face: str = "top", size: float = 5,
             depth: float = 0.6, raised: bool = False, center: bool = True) -> dict:
        b = self._body(body)
        face = (on_face or "top").lower()
        p = self._face_point(b["name"], face)
        frames = {  # sketch origin and axes so that u, v read like the face's own coordinates from outside
            "top": ([0, 0, p[2]], [1, 0, 0], [0, 1, 0], 1), "bottom": ([0, 0, p[2]], [-1, 0, 0], [0, 1, 0], -1),
            "front": ([0, p[1], 0], [1, 0, 0], [0, 0, 1], 1), "back": ([0, p[1], 0], [-1, 0, 0], [0, 0, 1], -1),
            "right": ([p[0], 0, 0], [0, 1, 0], [0, 0, 1], 1), "left": ([p[0], 0, 0], [0, -1, 0], [0, 0, 1], -1),
        }
        origin, xd, yd, us = frames[face]
        sname = self._next_sketch("text")
        self._call("sketch.create", plane={"origin": origin, "x_dir": xd, "y_dir": yd}, name=sname)
        try:
            self._call("sketch.text", text=str(text), at=[us * _num(u), _num(v)], height=_num(size, "size"),
                       align="center" if _bool(center) else "left",
                       vertical_align="middle" if _bool(center) else "baseline")
            self._call("sketch.finish")
        except Exception:
            try:
                self._call("sketch.cancel")
            except Exception:
                pass
            raise
        dep = _num(depth, "depth")
        # the sketch normal points out of the face: raised goes along it, engraved against it
        self._call("solid.extrude", sketch=sname, distance=dep, operation="join" if _bool(raised) else "cut",
                   targets=[b["name"]], **({} if _bool(raised) else {"direction": "negative"}))
        return self._ok("%s %r on the %s of %r" % ("embossed" if _bool(raised) else "engraved", text, face, b["name"]))

    @tool("Give a body a colour (for multi-colour printing and the Bambu export).",
          body="body name", color="#rrggbb or: white, black, red, green, blue, yellow, orange, grey, clear")
    def color(self, body: str, color: str) -> dict:
        words = {"white": "#FFFFFF", "black": "#111111", "red": "#D32F2F", "green": "#2E7D32", "blue": "#1565C0",
                 "yellow": "#F9D71C", "orange": "#F57C00", "grey": "#9E9E9E", "gray": "#9E9E9E", "clear": "#E0F7FA"}
        c = words.get(str(color or "").lower(), color)
        if not (isinstance(c, str) and c.startswith("#") and len(c) == 7):
            raise CadError("color must be #rrggbb or one of %s" % ", ".join(words))
        b = self._body(body)
        extra = {"opacity": 0.5} if str(color).lower() == "clear" else {}
        self._call("appearance.assign", bodies=[b["name"]], color=c, **extra)
        return self._ok("coloured %r %s" % (b["name"], c))

    @tool("Rename a body.", body="current name", new_name="new name")
    def rename(self, body: str, new_name: str) -> dict:
        b = self._body(body)
        r = self._call("body.rename", body=b["name"], name=new_name)
        return self._ok("renamed %r to %r" % (b["name"], (r or {}).get("name") or new_name))

    @tool("Delete a body.", body="body name")
    def delete(self, body: str) -> dict:
        b = self._body(body)
        self._call("solid.remove", bodies=[b["name"]])
        return self._ok("deleted %r" % b["name"])

    @tool("Create or change a named parameter (an editable dimension).",
          name="parameter name, letters and _ only", value="value in mm, or an expression like 'Width / 2'")
    def set_parameter(self, name: str, value: str) -> dict:
        expr = str(value)
        try:
            self._call("parameters.change", name=name, expression=expr)
        except CadError:
            self._call("parameters.add", name=name, expression=expr if any(c.isalpha() for c in expr) else expr + " mm")
        return self._ok("parameter %s = %s" % (name, expr))

    # ------------------------------------------------------------------ tools: ready-made parts
    @tool("Make a ready-to-print enclosure: a rounded box open at the top, plus an optional lid with a "
          "locating lip and M3 screw posts in the corners. Sizes are the INSIDE space for the electronics.",
          name="base name: the bodies are called '<name> Case' and '<name> Lid'",
          inner_width="inside size along X", inner_depth="inside size along Y", inner_height="inside height",
          wall="wall and floor thickness (2 is a good FDM default)", corner_radius="outside corner radius",
          lid="true: also make a lid (shown above the case; print it upside down)",
          screws="true: corner posts with M3 screw holes, countersunk holes in the lid",
          x="X of the case centre", y="Y of the case centre")
    def enclosure(self, name: str, inner_width: float, inner_depth: float, inner_height: float, wall: float = 2.0,
                  corner_radius: float = 4.0, lid: bool = True, screws: bool = True, x: float = 0,
                  y: float = 0) -> dict:
        iw, idp, ih, w = _num(inner_width), _num(inner_depth), _num(inner_height), _num(wall)
        if min(iw, idp, ih) <= 0 or w <= 0:
            raise CadError("inner sizes and wall must be > 0")
        x, y = _num(x), _num(y)
        ow, od = iw + 2 * w, idp + 2 * w
        r = max(0.6, min(_num(corner_radius), min(ow, od) / 2 - 0.5))
        ri = max(0.3, r - w)
        post = 7.0 if screws else 0
        if _bool(screws) and min(iw, idp) < 2 * post + 4:
            raise CadError("inside too small for screw posts: make it at least %.0f mm or set screws=false" % (2 * post + 4))
        case = self.extrude_shape(name + " Case", "rounded_rectangle", ih + w, cx=x, cy=y, width=ow, length=od,
                                  radius=r)["body"]
        self.extrude_shape("cavity", "rounded_rectangle", ih + 1, offset=w, cx=x, cy=y, width=iw, length=idp,
                           radius=ri, operation="cut", target=case)
        made = [case]
        corners = [(x + sx * (iw / 2 - post / 2), y + sy * (idp / 2 - post / 2)) for sx in (-1, 1) for sy in (-1, 1)]
        if _bool(screws):
            for px, py in corners:
                self.cylinder("post", post, ih, px, py, w - 0.01, operation="join", target=case)
                self._call("solid.hole", position=[px, py, ih + w + 1], direction=[0, 0, -1], diameter=2.5,
                           depth=min(ih - 1, 10), targets=[case])
        if _bool(lid):
            z0 = ih + w + 5
            lid_body = self.extrude_shape(name + " Lid", "rounded_rectangle", w, offset=z0, cx=x, cy=y, width=ow,
                                          length=od, radius=r)["body"]
            lip, gap, lip_h = 1.2, 0.25, 3.0
            self.extrude_shape("lip", "rounded_rectangle", -lip_h, offset=z0, cx=x, cy=y, width=iw - 2 * gap,
                               length=idp - 2 * gap, radius=max(0.3, ri - gap), operation="join", target=lid_body)
            self.extrude_shape("lip inside", "rounded_rectangle", -lip_h - 0.01, offset=z0, cx=x, cy=y,
                               width=iw - 2 * gap - 2 * lip, length=idp - 2 * gap - 2 * lip,
                               radius=max(0.3, ri - gap - lip), operation="cut", target=lid_body)
            if _bool(screws):
                for px, py in corners:  # the lip clears the posts
                    self.cylinder("post clearance", post + 1.0, lip_h + 0.02, px, py, z0 - lip_h - 0.01,
                                  operation="cut", target=lid_body)
                    self._call("solid.hole", position=[px, py, z0 + w + 1], direction=[0, 0, -1], clearance="M3",
                               head="ISO 10642", depth=w + 1, targets=[lid_body])
            made.append(lid_body)
        return self._ok("made enclosure %s: outside %.1f x %.1f x %.1f mm" % (", ".join(made), ow, od, ih + w),
                        parts=made)

    # ------------------------------------------------------------------ dispatch
    def run_tool(self, name: str, args: dict | None) -> dict:
        spec = TOOLS.get(name)
        if not spec:
            return {"ok": False, "error": "unknown tool %r" % name, "hint": "tools: " + ", ".join(TOOLS)}
        args = dict(args or {})
        allowed = spec["schema"]["properties"]
        extra = [k for k in args if k not in allowed]
        for k in extra:  # small models invent arguments: drop them and say so instead of failing
            args.pop(k)
        missing = [k for k in spec["schema"]["required"] if k not in args]
        if missing:
            return {"ok": False, "error": "missing arguments: %s" % ", ".join(missing),
                    "hint": "%s needs %s" % (name, ", ".join(spec["schema"]["required"]))}
        try:
            out = spec["fn"](self, **args)
        except CadError as e:
            out = {"ok": False, "error": str(e), "bodies": self._summary()}
        except TypeError as e:
            out = {"ok": False, "error": "bad arguments: %s" % e}
        except Exception as e:  # never crash the agent loop
            out = {"ok": False, "error": "%s: %s" % (type(e).__name__, str(e).splitlines()[0][:300]),
                   "bodies": self._summary()}
        if extra:
            out["ignored_arguments"] = extra
        return out


def tool_specs() -> list[dict]:
    """MCP tool list."""
    return [{"name": t["name"], "description": t["description"], "inputSchema": t["schema"]} for t in TOOLS.values()]


def openai_tools() -> list[dict]:
    """OpenAI / LM Studio / Ollama function-calling tool list."""
    return [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                              "parameters": t["schema"]}} for t in TOOLS.values()]


SYSTEM_PROMPT = """You are a CAD operator. You build 3D-printable parts by calling tools, one step at a time.
Rules: units are millimetres, angles degrees, Z is up and z = 0 is the floor. A box's x, y, z is its lower
front-left corner unless centered=true. Faces are named top, bottom, front (-Y), back (+Y), left (-X), right (+X).
Name every body you create and use exactly those names later. After each call read the result: it lists every
body with its size and its min and max corners; use those numbers to place the next feature. If a call fails,
read the error, fix the arguments and call again. For a case or box for electronics use the enclosure tool.
When the part is finished, save it with save."""
