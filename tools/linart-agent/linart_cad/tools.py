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

# Openings for connectors, sized for the cable's plug (not the bare socket), width x height in mm
PORTS = {
    "usb_c": ("slot", 12.5, 7.0), "usb_c_tight": ("slot", 9.6, 3.9), "micro_usb": ("slot", 11.0, 7.0),
    "usb_a": ("rounded_rectangle", 15.0, 8.0), "rj45": ("rectangle", 16.5, 14.0),
    "dc_jack": ("circle", 8.0, 8.0), "sd_card": ("rectangle", 13.0, 3.0), "button": ("circle", 4.0, 4.0),
    "led": ("circle", 3.2, 3.2), "cable": ("circle", 6.0, 6.0), "m12": ("circle", 12.2, 12.2),
    "hdmi_micro": ("rounded_rectangle", 11.0, 7.0), "jst_cable": ("rounded_rectangle", 8.0, 5.0),
}
# Boards: size (x, y), mounting holes from the board's lower-left corner (empty = no holes: edge clips)
BOARDS = {
    "custom": None,
    "raspberry_pi_4": (85.0, 56.0, [(3.5, 3.5), (61.5, 3.5), (3.5, 52.5), (61.5, 52.5)], 2.5),
    "raspberry_pi_5": (85.0, 56.0, [(3.5, 3.5), (61.5, 3.5), (3.5, 52.5), (61.5, 52.5)], 2.5),
    "pi_zero": (65.0, 30.0, [(3.5, 3.5), (61.5, 3.5), (3.5, 26.5), (61.5, 26.5)], 2.5),
    "esp32_devkit": (55.5, 28.5, [], 0),
    "esp32_s3_devkitc": (69.0, 26.5, [], 0),
    "esp32_c6_supermini": (23.0, 18.5, [], 0),
}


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
                prop["items"] = {"type": "array", "items": {"type": "number"}} if name == "points" else \
                    {"type": "object", "properties": {"tool": {"type": "string"}, "args": {"type": "object"}},
                     "required": ["tool", "args"]} if name == "steps" else {"type": "string"}
            enums = {"face": FACE_WORDS, "from_face": FACE_WORDS, "on_face": FACE_WORDS,
                     "style": ["engrave", "emboss", "inlay"], "kind": list(PORTS), "board": list(BOARDS),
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
        before = self._vol(target) if op != "new" else None
        r = self._call(cmd, **params)
        what = cmd.split(".")[-1]
        if op == "new":
            made = self._rename_created(r, name)
            return self._ok("made %s %r" % (what, made), body=made)
        self._check_changed(target, before, op)
        return self._ok("%s %s %r" % ("joined" if op == "join" else "cut", what, self._body(target)["name"]))

    def _vol(self, body):
        try:
            return self._body(body).get("volume_mm3")
        except CadError:
            return None

    def _check_changed(self, target, before, op):
        """A join or cut that left the target as it was missed it: undo and say where the target is."""
        after = self._vol(target)
        if before is None or after is None or abs(after - before) > max(1e-6, 1e-9 * abs(before)):
            return
        try:
            self.d.tool("undo")
        except Exception:
            pass
        b = self._body(target)
        raise CadError("nothing was %s: the shape does not touch %r, which spans min %s max %s. "
                       "Move the shape so it overlaps the body." % (
                           "cut" if op == "cut" else "joined", b["name"],
                           [round(v, 2) for v in b["bbox"]["min"]], [round(v, 2) for v in b["bbox"]["max"]]))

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
        before = self._vol(target) if op != "new" else None
        r = self._call("solid.extrude", **params)
        if op == "new":
            made = self._rename_created(r, name)
            return self._ok("extruded %r" % made, body=made)
        self._check_changed(target, before, op)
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
        try:
            self._call("solid.hole", **params)
        except CadError as e:
            if "not on a face" in str(e) or "no face" in str(e):
                raise CadError("there is no material of %r at (%g, %g) on its %s face (is a hole or opening already "
                               "there?). Pick a point on solid material." % (b["name"], u, v, face))
            raise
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
          keep_tool="true: keep the tool body afterwards", result_name="optional new name for the result")
    def combine(self, target: str, tool_body: str, operation: str = "join", keep_tool: bool = False,
                result_name: str = "") -> dict:
        op = (operation or "join").lower()
        if op not in ("join", "cut", "intersect"):
            raise CadError("operation must be join, cut or intersect")
        t, k = self._body(target)["name"], self._body(tool_body)["name"]
        if t == k:
            raise CadError("target and tool_body must be different bodies")
        before = self._vol(t)
        self._call("solid.combine", target=t, tools=[k], operation=op, keep_tools=_bool(keep_tool), touching="one_body")
        if op == "cut":
            self._check_changed(t, before, "cut")
        if result_name and result_name != t:
            t = (self._call("body.rename", body=t, name=result_name) or {}).get("name") or result_name
        return self._ok("%s -> %r (with %r)" % (op, t, k), body=t)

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
        if new_name and new_name != b["name"]:  # models use move(new_name) to rename: do what they mean
            nn = (self._call("body.rename", body=b["name"], name=new_name) or {}).get("name") or new_name
            return self._ok("moved %r and renamed it %r" % (b["name"], nn))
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

    def _frame(self, body: str, face: str, out: float = 0.0):
        """Sketch plane on a body's outer face, so that sketch (x, y) = (us * u, v) in the face's coordinates.
        Returns (plane dict, us, outward normal, the face plane's coordinate). out moves the plane outwards."""
        face = (face or "top").lower()
        if face not in FACES:
            raise CadError("face must be one of %s" % ", ".join(FACE_WORDS))
        p = self._face_point(body, face)
        axis, sign = FACES[face]
        frames = {"top": ([1, 0, 0], [0, 1, 0], 1), "bottom": ([-1, 0, 0], [0, 1, 0], -1),
                  "front": ([1, 0, 0], [0, 0, 1], 1), "back": ([-1, 0, 0], [0, 0, 1], -1),
                  "right": ([0, 1, 0], [0, 0, 1], 1), "left": ([0, -1, 0], [0, 0, 1], -1)}
        xd, yd, us = frames[face]
        n = [0.0, 0.0, 0.0]
        n[axis] = float(sign)
        origin = [0.0, 0.0, 0.0]
        origin[axis] = p[axis] + sign * out
        return {"origin": origin, "x_dir": xd, "y_dir": yd}, us, n, p[axis]

    def _world(self, face: str, u: float, v: float, level: float):
        axis, _ = FACES[face]
        others = [i for i in range(3) if i != axis]
        w = [0.0, 0.0, 0.0]
        w[others[0]], w[others[1]], w[axis] = u, v, level
        return w

    def _depth_through(self, body: str, start: list, inward: list, maxd: float = 80.0) -> float:
        """How far from `start` (on the face) along `inward` the material goes before the first gap."""
        def classify(ds):
            pts = [[start[i] + inward[i] * d for i in range(3)] for d in ds]
            r = self._call("inspect.classify_points", body=body, points=pts)
            res = r.get("results") if isinstance(r, dict) else r
            return [x.get("class") if isinstance(x, dict) else x for x in (res or [])]
        step = 0.25
        ds = [0.05 + step * k for k in range(int(maxd / step))][:256]
        cls = classify(ds)
        seen_inside = False
        for i, c in enumerate(cls):
            if c == "inside":
                seen_inside = True
            elif seen_inside and c == "outside":
                lo = ds[i - 1]
                fine = [lo + 0.01 * k for k in range(1, 26)]
                fc = classify(fine)
                for d, c2 in zip(fine, fc):
                    if c2 == "outside":
                        return d
                return ds[i]
        if not seen_inside:
            raise CadError("there is no material of %r behind that point on the face" % body)
        return ds[min(len(ds), len(cls)) - 1]

    def _draw(self, shape, cx, cy, width, height, radius=1.0):
        shape = (shape or "rectangle").lower()
        w, h = _num(width, "width"), _num(height, "height")
        if shape == "circle":
            self._call("sketch.circle.center", center=[cx, cy], radius=w / 2)
        elif shape == "rectangle":
            self._call("sketch.rectangle.center", center=[cx, cy], corner=[cx + w / 2, cy + h / 2])
        elif shape == "rounded_rectangle":
            r = min(_num(radius), min(w, h) / 2 - 0.05)
            self._call("sketch.rectangle.rounded", p0=[cx - w / 2, cy - h / 2], p1=[cx + w / 2, cy + h / 2],
                       radius=max(0.05, r))
        elif shape == "slot":
            if w >= h:
                half = (w - h) / 2
                self._call("sketch.slot.center_to_center", p0=[cx - half, cy], p1=[cx + half, cy], width=h)
            else:
                half = (h - w) / 2
                self._call("sketch.slot.center_to_center", p0=[cx, cy - half], p1=[cx, cy + half], width=w)
        else:
            raise CadError("shape must be rectangle, rounded_rectangle, circle or slot")

    @tool("Cut an opening into a face of a body, through that wall only (auto depth), or to a given depth. "
          "u, v are coordinates on the face: top/bottom: u = X, v = Y; front/back: u = X, v = Z; "
          "left/right: u = Y, v = Z. Use it for port holes, windows, display openings and pockets.",
          body="body to cut", face="face to cut into", u="centre, first face coordinate",
          v="centre, second face coordinate", shape="rectangle, rounded_rectangle, circle or slot",
          width="size along u (circle: diameter)", height="size along v", radius="rounded_rectangle corner radius",
          depth="0 = through this wall only; otherwise depth in mm",
          allow_edge="true: the opening may run past the edge of the face (a notch)", label="optional name for it")
    def cutout(self, body: str, face: str, u: float, v: float, shape: str = "rectangle", width: float = 10,
               height: float = 5, radius: float = 1.0, depth: float = 0, allow_edge: bool = False,
               label: str = "") -> dict:
        b = self._body(body)
        face = (face or "front").lower()
        plane, us, n, level = self._frame(b["name"], face, out=0.5)
        u, v = _num(u, "u"), _num(v, "v")
        w, h = _num(width, "width"), (_num(width) if (shape or "") == "circle" else _num(height, "height"))
        axis, _ = FACES[face]
        others = [i for i in range(3) if i != axis]
        lo, hi = b["bbox"]["min"], b["bbox"]["max"]
        ulo, uhi, vlo, vhi = lo[others[0]], hi[others[0]], lo[others[1]], hi[others[1]]
        if not _bool(allow_edge) and (u - w / 2 < ulo or u + w / 2 > uhi or v - h / 2 < vlo or v + h / 2 > vhi):
            raise CadError("a %gx%g opening at (%g, %g) runs past the edge of the %s face, which spans %s %.2f..%.2f "
                           "and %s %.2f..%.2f. Move it inwards or make it smaller (allow_edge=true for a notch)." % (
                               w, h, u, v, face, "XYZ"[others[0]], ulo, uhi, "XYZ"[others[1]], vlo, vhi))
        key = (b["name"], face)
        if not hasattr(self, "_openings"):
            self._openings = {}
        for (ou, ov, ow, oh, olabel) in self._openings.get(key, []):
            if abs(u - ou) < (w + ow) / 2 + 1.0 and abs(v - ov) < (h + oh) / 2 + 1.0:
                if abs(u - ou) < 0.01 and abs(v - ov) < 0.01 and abs(w - ow) < 0.01 and abs(h - oh) < 0.01:
                    return self._ok("the %s opening at (%g, %g) on the %s of %r is already cut: nothing to do" % (
                        olabel, u, v, face, b["name"]))
                raise CadError("this opening would overlap the %s opening at (%g, %g) (%gx%g) on the %s of %r. "
                               "Move it so they are at least 1 mm apart." % (olabel, ou, ov, ow, oh, face, b["name"]))
        inward = [-c for c in n]
        if depth:
            dep = _num(depth, "depth")
        else:
            start = self._world(face, u, v, level)
            dep = self._depth_through(b["name"], start, inward) + 0.05
        sname = self._next_sketch("cut")
        self._call("sketch.create", plane=plane, name=sname)
        try:
            self._draw(shape, us * u, v, width, height, radius)
            self._call("sketch.finish")
        except Exception:
            try:
                self._call("sketch.cancel")
            except Exception:
                pass
            raise
        before = self._vol(b["name"])
        self._call("solid.extrude", sketch=sname, distance=0.5 + dep, direction="negative", operation="cut",
                   targets=[b["name"]])
        self._check_changed(b["name"], before, "cut")
        self._openings.setdefault(key, []).append((u, v, w, h, label or shape))
        return self._ok("cut a %s %gx%g opening %.2f mm deep into the %s of %r at (%g, %g)" % (
            shape, _num(width), _num(height), dep, face, b["name"], u, v))

    @tool("Cut a connector opening of a standard size into a wall: usb_c (plug size), usb_c_tight, micro_usb, "
          "usb_a, rj45, dc_jack, sd_card, button, led, cable, m12, hdmi_micro, jst_cable. "
          "u, v as in cutout (front/back: u = X, v = Z; left/right: u = Y, v = Z).",
          body="body (usually the case)", face="wall", kind="connector type", u="centre, first face coordinate",
          v="centre height or second face coordinate", rotate="true: turn the opening 90 degrees")
    def port(self, body: str, face: str, kind: str, u: float, v: float, rotate: bool = False) -> dict:
        k = (kind or "").lower()
        if k not in PORTS:
            raise CadError("kind must be one of %s" % ", ".join(PORTS))
        shape, w, h = PORTS[k]
        if _bool(rotate):
            w, h = h, w
        r = self.cutout(body, face, u, v, shape=shape, width=w, height=h, radius=1.0, label=k)
        r["message"] = "%s port: %s" % (k, r["message"])
        return r

    @tool("Cut a row of ventilation slots into a face.",
          body="body", face="face for the vents", u="centre of the vent group, first face coordinate",
          v="centre of the vent group, second face coordinate", count="number of slots", length="slot length",
          width="slot width", spacing="centre-to-centre distance between slots",
          vertical="true: slots run along v (upright on a wall); false: along u")
    def vents(self, body: str, face: str, u: float, v: float, count: int = 5, length: float = 20,
              width: float = 2, spacing: float = 4, vertical: bool = True) -> dict:
        n = max(1, int(count))
        made = 0
        for i in range(n):
            off = (i - (n - 1) / 2) * _num(spacing)
            if _bool(vertical):
                self.cutout(body, face, _num(u) + off, v, shape="slot", width=width, height=length, label="vent")
            else:
                self.cutout(body, face, u, _num(v) + off, shape="slot", width=length, height=width, label="vent")
            made += 1
        return self._ok("cut %d vent slots into the %s of %r" % (made, face, self._body(body)["name"]))

    @tool("Add mounts for a circuit board inside a case: standoffs with screw pilot holes at the board's "
          "mounting holes, or corner clips for boards without holes. The board sits standoff_height above the "
          "inside floor. Presets: raspberry_pi_4, raspberry_pi_5, pi_zero, esp32_devkit, esp32_s3_devkitc, "
          "esp32_c6_supermini, or custom with your own sizes.",
          case="the case body", board="preset name or custom", x="X of the board centre", y="Y of the board centre",
          board_width="custom: board size along X", board_depth="custom: board size along Y",
          hole_inset="custom: hole distance from the board edges (0 = no holes: clips)",
          screw="custom: screw size of the holes, e.g. 2.5 for M2.5, 3 for M3",
          standoff_height="gap between floor and board underside", rotate="true: turn the board 90 degrees",
          board_thickness="PCB thickness (clips only)")
    def board_mount(self, case: str, board: str = "custom", x: float = 0, y: float = 0, board_width: float = 0,
                    board_depth: float = 0, hole_inset: float = 0, screw: float = 3.0, standoff_height: float = 5,
                    rotate: bool = False, board_thickness: float = 1.6) -> dict:
        c = self._body(case)["name"]
        key = (board or "custom").lower()
        if key not in BOARDS:
            raise CadError("board must be one of %s" % ", ".join(BOARDS))
        if BOARDS[key]:
            bw, bd, holes, sc_d = BOARDS[key]
        else:
            bw, bd = _num(board_width, "board_width"), _num(board_depth, "board_depth")
            if bw <= 0 or bd <= 0:
                raise CadError("custom board needs board_width and board_depth")
            ins = _num(hole_inset)
            holes = [(ins, ins), (bw - ins, ins), (ins, bd - ins), (bw - ins, bd - ins)] if ins > 0 else []
            sc_d = _num(screw)
        if _bool(rotate):
            bw, bd = bd, bw
            holes = [(hy, hx) for hx, hy in holes]
        x, y, sh = _num(x), _num(y), _num(standoff_height)
        floor = self._floor_top(c, x, y)
        x0, y0 = x - bw / 2, y - bd / 2
        # the board itself must fit: no wall or corner post where its edge will be
        zb = floor + sh + _num(board_thickness) / 2
        probe = [(x0 + 0.2, y0 + 0.2), (x0 + bw - 0.2, y0 + 0.2), (x0 + 0.2, y0 + bd - 0.2),
                 (x0 + bw - 0.2, y0 + bd - 0.2), (x, y0 + 0.2), (x, y0 + bd - 0.2), (x0 + 0.2, y), (x0 + bw - 0.2, y)]
        r = self._call("inspect.classify_points", body=c, points=[[px, py, zb] for px, py in probe])
        res = r.get("results") if isinstance(r, dict) else r
        hits = [p for p, k in zip(probe, res or []) if (k.get("class") if isinstance(k, dict) else k) != "outside"]
        if hits:
            raise CadError("the %gx%g mm board at (%g, %g) hits the case (a wall or corner post) at %s. Make the case "
                           "bigger (enclosure with board=%s and a larger clearance), or move the board." % (
                               bw, bd, x, y, [[round(a, 1), round(b_, 1)] for a, b_ in hits[:3]], key))
        if holes:
            od = sc_d + 3.5
            pilot = round(sc_d * 0.85, 2)  # self-tapping into plastic
            for hx, hy in holes:
                px, py = x0 + hx, y0 + hy
                self._feature("solid.cylinder", "standoff", "join", c, diameter=od, height=sh + 0.01,
                              base=[px, py, floor - 0.01], axis="Z")
                self._call("solid.hole", position=[px, py, floor + sh + 1], direction=[0, 0, -1], diameter=pilot,
                           depth=sh, targets=[c])
            what = "%d standoffs (%.1f mm, pilot %.2f mm for M%g)" % (len(holes), od, pilot, sc_d)
        else:
            t, g = 1.6, 0.3
            hgt = sh + _num(board_thickness) + 1.5
            for sx in (-1, 1):
                for sy in (-1, 1):
                    cx, cy = x + sx * bw / 2, y + sy * bd / 2
                    # a pad under the corner and an L of two walls round it
                    self._feature("solid.box", "pad", "join", c, length=4, width=4, height=sh + 0.01,
                                  corner=[cx - (4 if sx > 0 else 0), cy - (4 if sy > 0 else 0), floor - 0.01])
                    self._feature("solid.box", "clip", "join", c, length=6, width=t, height=hgt + 0.01,
                                  corner=[cx - (6 if sx > 0 else 0) + sx * 0, cy + sy * g + (0 if sy > 0 else -t),
                                          floor - 0.01])
                    self._feature("solid.box", "clip", "join", c, length=t, width=6, height=hgt + 0.01,
                                  corner=[cx + sx * g + (0 if sx > 0 else -t), cy - (6 if sy > 0 else 0),
                                          floor - 0.01])
            what = "4 corner pads and clips"
        return self._ok("board mount for %s %.1fx%.1f mm in %r: %s; board underside at z=%.2f, top at z=%.2f" % (
            key, bw, bd, c, what, floor + sh, floor + sh + _num(board_thickness)),
            board_bottom_z=round(floor + sh, 3), board_top_z=round(floor + sh + _num(board_thickness), 3))

    def _floor_top(self, body, x, y):
        """Z of the first material met going down from above the body at (x, y): the inside floor of a case."""
        b = self._body(body)
        top, bot = b["bbox"]["max"][2] + 0.5, b["bbox"]["min"][2] - 0.5
        n = min(256, max(8, int((top - bot) / 0.1)))
        pts = [[x, y, top - (top - bot) * k / (n - 1)] for k in range(n)]
        r = self._call("inspect.classify_points", body=body, points=pts)
        res = r.get("results") if isinstance(r, dict) else r
        step = (top - bot) / (n - 1)
        for p, c in zip(pts, res or []):
            if (c.get("class") if isinstance(c, dict) else c) in ("inside", "on"):
                hi = p[2] + step  # refine between the last point above and this one
                fine = [[x, y, hi - step * k / 50] for k in range(51)]
                rr = self._call("inspect.classify_points", body=body, points=fine)
                rres = rr.get("results") if isinstance(rr, dict) else rr
                for q, c2 in zip(fine, rres or []):
                    if (c2.get("class") if isinstance(c2, dict) else c2) in ("inside", "on"):
                        return round(q[2], 3)
                return p[2]
        raise CadError("no floor under (%g, %g) in %r" % (x, y, body))

    @tool("Put a body on a face of another body, centred on it (or touching it at the side). "
          "Saves computing coordinates.", body="body to move", target="body to put it on",
          face="face of the target to put it against (top = stack on top)", gap="gap in mm (negative = sink in)")
    def place_on(self, body: str, target: str, face: str = "top", gap: float = 0) -> dict:
        b, t = self._body(body), self._body(target)
        face = (face or "top").lower()
        if face not in FACES:
            raise CadError("face must be one of %s" % ", ".join(FACE_WORDS))
        axis, sign = FACES[face]
        bl, bh, tl, th = b["bbox"]["min"], b["bbox"]["max"], t["bbox"]["min"], t["bbox"]["max"]
        d = [0.0, 0.0, 0.0]
        for i in range(3):
            if i == axis:
                d[i] = (th[i] + _num(gap) - bl[i]) if sign > 0 else (tl[i] - _num(gap) - bh[i])
            else:
                d[i] = (tl[i] + th[i]) / 2 - (bl[i] + bh[i]) / 2
        self._call("solid.move", bodies=[b["name"]], translate=d)
        return self._ok("put %r on the %s of %r" % (b["name"], face, t["name"]))

    @tool("Run several tool calls in one go (faster). Stops at the first error and reports it.",
          steps="list of {tool: name, args: {...}} in order, at most 30")
    def batch(self, steps: list) -> dict:
        done = []
        for i, s in enumerate((steps or [])[:30]):
            if not isinstance(s, dict) or "tool" not in s:
                raise CadError("step %d must be {tool, args}" % (i + 1))
            if s["tool"] == "batch":
                raise CadError("batch cannot contain batch")
            r = self.run_tool(s["tool"], s.get("args") or {})
            if not r.get("ok"):
                return {"ok": False, "error": "step %d (%s) failed: %s" % (i + 1, s["tool"], r.get("error")),
                        "done": done, "bodies": self._summary()}
            done.append("%d. %s" % (i + 1, r.get("message")))
        return self._ok("ran %d steps: %s" % (len(done), " | ".join(done)))

    @tool("Check a body for 3D printing standing as modelled on the bed: overhangs steeper than 45 degrees "
          "(need supports) and walls thinner than min_wall.", body="body name", min_wall="thinnest wall wanted, mm")
    def check_print(self, body: str, min_wall: float = 1.2) -> dict:
        b = self._body(body)["name"]
        notes = []
        try:
            o = self._call("inspect.overhang.report", body=b, angle=45)
            tot = o.get("totals") or o.get("total") or {}
            area = tot.get("area_mm2", tot.get("area"))
            if area is None and isinstance(o.get("faces"), list):
                area = sum(f.get("area_mm2", f.get("area", 0)) or 0 for f in o["faces"])
            notes.append("overhang area beyond 45 deg: %s mm2" % (round(area, 1) if isinstance(area, (int, float)) else "?"))
        except CadError as e:
            notes.append("overhang check failed: %s" % e)
        try:
            th = self._call("inspect.thickness", min="%g mm" % _num(min_wall))
            mine = next((x for x in th.get("bodies") or [] if x.get("body") == b), th)
            thin = mine.get("thinnest") or {}
            if isinstance(thin, dict) and "thickness" in thin:
                notes.append("thinnest wall %.2f mm at %s" % (thin["thickness"],
                                                             [round(v, 1) for v in thin.get("point", [])]))
            bm = mine.get("below_min")
            if bm is not None:
                notes.append("%s points below %g mm" % (bm, _num(min_wall)))
            self._call("inspect.thickness", clear=True)
        except CadError as e:
            notes.append("thickness check failed: %s" % e)
        return self._ok("%s: %s" % (b, "; ".join(notes)))

    @tool("Write text on a flat face of a body: engrave (cut in), emboss (raised) or inlay (a separate flush "
          "body in its own colour, for multi-colour printing, e.g. black text on a clear part).",
          body="body name", text="the text", on_face="face to write on",
          u="text position, first face coordinate (top/bottom: X, front/back: X, left/right: Y)",
          v="text position, second face coordinate (top/bottom: Y, sides: Z)",
          size="capital letter height in mm (3 or more for a 0.4 mm nozzle)", depth="depth or height in mm",
          style="engrave, emboss or inlay", color="inlay: colour of the text body (default black)",
          center="true: u, v is the middle of the text")
    def text(self, body: str, text: str, u: float, v: float, on_face: str = "top", size: float = 5,
             depth: float = 0.6, style: str = "engrave", color: str = "black", center: bool = True) -> dict:
        b = self._body(body)
        face = (on_face or "top").lower()
        style = (style or "engrave").lower()
        if style not in ("engrave", "emboss", "inlay"):
            raise CadError("style must be engrave, emboss or inlay")
        plane, us, _, _ = self._frame(b["name"], face)
        sname = self._next_sketch("text")
        self._call("sketch.create", plane=plane, name=sname)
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
        if style == "inlay":  # letters as their own body, sunk flush into the face, cut out of the part
            r = self._call("solid.extrude", sketch=sname, distance=dep, direction="negative", operation="new",
                           body_name=self._free_name("%s text" % b["name"]))
            made = (r or {}).get("created_bodies") or []
            if not made:
                raise CadError("the text made no body")
            if len(made) > 1:
                self._call("solid.combine", target=made[0], tools=made[1:], operation="join", touching="one_body")
            name = self._rename_created({"created_bodies": [made[0]]}, "%s text" % b["name"])
            self._call("solid.combine", target=b["name"], tools=[name], operation="cut", keep_tools=True)
            self.color(name, color or "black")
            return self._ok("inlaid %r on the %s of %r as body %r (%s)" % (text, face, b["name"], name, color),
                            body=name)
        before = self._vol(b["name"])
        # the sketch normal points out of the face: emboss goes along it, engrave against it
        self._call("solid.extrude", sketch=sname, distance=dep, operation="join" if style == "emboss" else "cut",
                   targets=[b["name"]], **({} if style == "emboss" else {"direction": "negative"}))
        self._check_changed(b["name"], before, "cut" if style != "emboss" else "join")
        return self._ok("%s %r on the %s of %r" % ("embossed" if style == "emboss" else "engraved", text, face,
                                                   b["name"]))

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
          x="X of the case centre", y="Y of the case centre",
          board="optional board preset (raspberry_pi_4, pi_zero, esp32_devkit, ...): the inside is sized for it",
          clearance="with board: free space between the board edge and the inside wall")
    def enclosure(self, name: str, inner_height: float, inner_width: float = 0, inner_depth: float = 0,
                  wall: float = 2.0, corner_radius: float = 4.0, lid: bool = True, screws: bool = True,
                  x: float = 0, y: float = 0, board: str = "", clearance: float = 3.0) -> dict:
        iw, idp, ih, w = _num(inner_width), _num(inner_depth), _num(inner_height), _num(wall)
        note = ""
        if board:
            key = str(board).lower()
            if not BOARDS.get(key):
                raise CadError("board must be one of %s" % ", ".join(k for k in BOARDS if BOARDS[k]))
            bw, bd = BOARDS[key][0], BOARDS[key][1]
            c = _num(clearance, "clearance")
            if _bool(screws) and c < 7.5:  # the corner screw posts (7 mm) would sit under the board's corners
                note = " Clearance raised from %g to 7.5 mm so the corner screw posts clear the board." % c
                c = 7.5
            iw, idp = bw + 2 * c, bd + 2 * c
            note = " Inside sized for %s (%gx%g mm) with %g mm clearance.%s" % (key, bw, bd, c, note)
        if min(iw, idp, ih) <= 0 or w <= 0:
            raise CadError("give inner_width, inner_depth (or a board) and inner_height, all > 0, and wall > 0")
        x, y = _num(x), _num(y)
        ow, od = iw + 2 * w, idp + 2 * w
        lip, gap, lip_h, post = 1.2, 0.25, 3.0, 7.0
        # the lid's lip needs room inside the corner radius; small radii are raised to fit it
        r = max(w + gap + lip + 0.4, min(_num(corner_radius), min(ow, od) / 2 - 0.5))
        if _bool(screws) and min(iw, idp) < 2 * post + 4:
            raise CadError("inside too small for screw posts: make it at least %.0f mm or set screws=false" % (2 * post + 4))
        # Every size is a parameter, so the whole case follows set_parameter later (resize without rebuilding)
        pre = "".join(c if c.isalnum() else "_" for c in name).strip("_") or "Box"
        if pre[0].isdigit():
            pre = "E_" + pre
        k = 1
        while True:
            P = {kk: "%s%s_%s" % (pre, "" if k == 1 else str(k), kk) for kk in ("inner_w", "inner_d", "inner_h", "wall", "radius")}
            try:
                for kk, val in zip(("inner_w", "inner_d", "inner_h", "wall", "radius"), (iw, idp, ih, w, r)):
                    self._call("parameters.add", name=P[kk], expression="%g mm" % val)
                break
            except CadError as e:
                if "exist" not in str(e) and "already" not in str(e) or k > 9:
                    raise
                k += 1
        IW, ID, IH, W, R = (P[kk] for kk in ("inner_w", "inner_d", "inner_h", "wall", "radius"))
        OW, OD = "(%s + 2*%s)" % (IW, W), "(%s + 2*%s)" % (ID, W)
        case = self._rr_extrude(name + " Case", x, y, OW, OD, R, 0, "%s + %s" % (IH, W), "new", "")
        self._rr_extrude("cavity", x, y, IW, ID, "%s - %s" % (R, W), W, "%s + 1" % IH, "cut", case)
        made = [case]
        signs = [(sx, sy) for sx in (-1, 1) for sy in (-1, 1)]

        def corner(sx, sy):
            return ["%g + %d*(%s/2 - %g)" % (x, sx, IW, post / 2), "%g + %d*(%s/2 - %g)" % (y, sy, ID, post / 2)]
        if _bool(screws):
            for sx, sy in signs:
                px, py = corner(sx, sy)
                self._feature("solid.cylinder", "post", "join", case, diameter=post, height="%s + 0.01" % IH,
                              base=[px, py, "%s - 0.01" % W], axis="Z")
                self._call("solid.hole", position=[px, py, "%s + %s + 1" % (IH, W)], direction=[0, 0, -1],
                           diameter=2.5, depth=min(ih - 1, 10), targets=[case])
        if _bool(lid):
            Z0 = "(%s + %s + 5)" % (IH, W)
            lid_body = self._rr_extrude(name + " Lid", x, y, OW, OD, R, Z0, W, "new", "")
            self._rr_extrude("lip", x, y, "%s - %g" % (IW, 2 * gap), "%s - %g" % (ID, 2 * gap),
                             "%s - %s - %g" % (R, W, gap), Z0, "%g" % lip_h, "join", lid_body, negative=True)
            self._rr_extrude("lip inside", x, y, "%s - %g" % (IW, 2 * gap + 2 * lip), "%s - %g" % (ID, 2 * gap + 2 * lip),
                             "%s - %s - %g" % (R, W, gap + lip), Z0, "%g" % (lip_h + 0.01), "cut", lid_body,
                             negative=True)
            if _bool(screws):
                for sx, sy in signs:  # the lip clears the posts; countersunk M3 holes
                    px, py = corner(sx, sy)
                    self._feature("solid.cylinder", "post clearance", "cut", lid_body, diameter=post + 1.0,
                                  height=lip_h + 0.02, base=[px, py, "%s - %g" % (Z0, lip_h + 0.01)], axis="Z")
                    self._call("solid.hole", position=[px, py, "%s + %s + 1" % (Z0, W)], direction=[0, 0, -1],
                               clearance="M3", head="ISO 10642", depth="%s + 1" % W, targets=[lid_body])
            made.append(lid_body)
        return self._ok("made enclosure %s: outside %.1f x %.1f x %.1f mm, inside %.1f x %.1f x %.1f.%s Resize it any "
                        "time with set_parameter: %s, %s, %s, %s, %s" % (
                            ", ".join(made), ow, od, ih + w, iw, idp, ih, note, IW, ID, IH, W, R),
                        parts=made, parameters=[IW, ID, IH, W, R])

    def _rr_extrude(self, name, x, y, wexpr, dexpr, rexpr, offset, height, op, target, negative=False):
        """A rounded rectangle centred on (x, y) on a horizontal plane, extruded; every size an expression."""
        sname = self._next_sketch(name)
        self._call("sketch.create", plane="XY", offset=offset if isinstance(offset, str) else float(offset), name=sname)
        try:
            self._call("sketch.rectangle.rounded", p0=["%g - (%s)/2" % (x, wexpr), "%g - (%s)/2" % (y, dexpr)],
                       p1=["%g + (%s)/2" % (x, wexpr), "%g + (%s)/2" % (y, dexpr)], radius=rexpr)
            self._call("sketch.finish")
        except Exception:
            try:
                self._call("sketch.cancel")
            except Exception:
                pass
            raise
        params: dict[str, Any] = {"sketch": sname, "distance": height, "operation": op}
        if negative:
            params["direction"] = "negative"
        if op == "new":
            params["body_name"] = self._free_name(name)
            r = self._call("solid.extrude", **params)
            return self._rename_created(r, name)
        params["targets"] = [target]
        before = self._vol(target)
        self._call("solid.extrude", **params)
        self._check_changed(target, before, op)
        return target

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


# A smaller set for models with an 8k context: the tool list alone is ~7k tokens in full
CORE = ["new_design", "save", "export", "undo", "list_bodies", "box", "cylinder", "extrude_shape", "hole",
        "fillet", "shell", "combine", "move", "pattern_grid", "cutout", "port", "vents", "text", "color",
        "enclosure", "board_mount", "place_on", "rename", "delete"]


def _selected(toolset: str | None):
    ts = (toolset or os.environ.get("LINART_CAD_TOOLSET") or "full").lower()
    names = CORE if ts == "core" else list(TOOLS)
    return [TOOLS[n] for n in names if n in TOOLS]


def _compact(schema: dict) -> dict:
    """The same schema with defaults dropped and argument help cut to its first clause."""
    props = {}
    for k, p in schema["properties"].items():
        q = {kk: vv for kk, vv in p.items() if kk != "default"}
        if q.get("description"):
            q["description"] = q["description"].split(";")[0].split(" (")[0][:70]
        props[k] = q
    return {"type": "object", "properties": props, "required": schema["required"]}


def tool_specs(toolset: str | None = None, compact: bool = False) -> list[dict]:
    """MCP tool list."""
    return [{"name": t["name"], "description": t["description"],
             "inputSchema": _compact(t["schema"]) if compact else t["schema"]} for t in _selected(toolset)]


def openai_tools(toolset: str | None = None, compact: bool = False) -> list[dict]:
    """OpenAI / LM Studio / Ollama function-calling tool list."""
    return [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                              "parameters": _compact(t["schema"]) if compact else t["schema"]}}
            for t in _selected(toolset)]


SYSTEM_PROMPT = """You are a CAD operator. You build 3D-printable parts by calling tools, one step at a time.
Rules: units are millimetres, angles degrees, Z is up and z = 0 is the floor. A box's x, y, z is its lower
front-left corner unless centered=true. Faces are named top, bottom, front (-Y), back (+Y), left (-X), right (+X).
Name every body you create and use exactly those names later. After each call read the result: it lists every
body with its size and its min and max corners; use those numbers to place the next feature. If a call fails,
read the error, fix the arguments and call again. Do not repeat a call that already succeeded.
Recipes:
- Case for electronics: enclosure (inside sizes = board + clearance) -> board_mount -> port for each connector
  (v = board_top_z from board_mount + half the connector height) -> vents -> text -> save -> export bambu.
- Plate or bracket: box or extrude_shape -> combine pieces (result_name to name the result) -> hole -> fillet.
- Openings in walls: cutout or port with u, v on that face; never compute sketch planes yourself.
To rename a body use rename. When the part is finished, save it with save."""
