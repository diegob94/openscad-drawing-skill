"""Engineering drawings from OpenSCAD models. Standard library only.

OpenSCAD meshes the model; this module projects it, finds visible and hidden edges, hatches
sections, dimensions in model coordinates and writes SVG (true size in mm), PDF and PNG.
"""

import ast
import json
import math
import operator
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path
from xml.sax.saxutils import escape

SHEETS = {"A4": (297, 210), "A3": (420, 297), "A2": (594, 420), "A1": (841, 594),
          "ANSI_A": (279.4, 215.9), "ANSI_B": (431.8, 279.4)}
SCALES = [10, 5, 2, 1, 0.5, 0.2, 0.1, 0.05, 0.02, 0.01]
# view name: (screen right, screen up, toward the viewer)
VIEWS = {
    "front": ((1, 0, 0), (0, 0, 1), (0, -1, 0)),
    "back": ((-1, 0, 0), (0, 0, 1), (0, 1, 0)),
    "right": ((0, 1, 0), (0, 0, 1), (1, 0, 0)),
    "left": ((0, -1, 0), (0, 0, 1), (-1, 0, 0)),
    "top": ((1, 0, 0), (0, 1, 0), (0, 0, 1)),
    "bottom": ((1, 0, 0), (0, -1, 0), (0, 0, -1)),
}
TEXT = 3.5          # mm
MARGIN = 10         # sheet edge to frame
DIM_FIRST = 9       # view to first dimension line
DIM_STEP = 8        # between stacked dimension lines
TITLE_W, TITLE_H = 150, 40
PARAM_COLOR = "#0050b3"


def dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def fmt(v):
    s = f"{v:.2f}".rstrip("0").rstrip(".")
    return "0" if s == "-0" else s


def text_width(s, size=TEXT):
    return sum(0.3 if c in " .,:;il1|!'()" else 0.75 if c.isupper() or c in "mwØ" else 0.56
               for c in s) * size


# ---------------------------------------------------------------- model

def _openscad(args):
    exe = os.environ.get("OPENSCAD", "openscad")
    p = subprocess.run([exe, "--hardwarnings", *args], capture_output=True, text=True)
    out = p.stdout + p.stderr
    # OpenSCAD exits 0 on a failed assert and most warnings, so read the output.
    bad = [l for l in out.splitlines() if re.match(r"([A-Z]+-)?(WARNING|ERROR)|DEPRECATED", l)]
    if p.returncode or bad:
        raise RuntimeError("OpenSCAD: " + "\n".join(bad or out.splitlines()[-8:]))


def _read_stl(path):
    data = Path(path).read_bytes()
    if data[:5] == b"solid" and b"facet" in data[:1000]:
        v = [tuple(map(float, m.split()[1:4])) for m in data.decode().splitlines()
             if m.lstrip().startswith("vertex")]
    else:
        n = struct.unpack("<I", data[80:84])[0]
        v = []
        for i in range(n):
            f = struct.unpack("<12f", data[84 + i * 50:84 + i * 50 + 48])
            v += [f[3:6], f[6:9], f[9:12]]
    return [tuple(v[i:i + 3]) for i in range(0, len(v), 3)]


def _assignments(source):
    """(name, comment, start, end) of the value in each assignment outside every module and block."""
    # blank out block comments and strings without moving anything
    def blank(m):  # a string keeps its quotes, so that a string value still has an extent
        text = m.group(0)
        return f'"{"_" * (len(text) - 2)}"' if text[0] == '"' else re.sub(r"[^\n]", " ", text)
    masked = re.sub(r'/\*.*?\*/|"(\\.|[^"\\\n])*"', blank, source, flags=re.S)
    depth, parens, offset = 0, 0, 0
    for line, original in zip(masked.splitlines(True), source.splitlines(True)):
        slash = line.find("//")
        code = line if slash < 0 else line[:slash]
        comment = "" if slash < 0 else original[slash + 2:].strip()
        if depth == 0 and parens == 0:
            for m in re.finditer(r"(?:^|;)\s*([A-Za-z_]\w*)\s*=(?!=)\s*([^;]*)", code):
                if "{" not in code[:m.start()]:
                    yield m.group(1), comment, offset + m.start(2), offset + m.end(2)
        depth += code.count("{") - code.count("}")
        parens += code.count("(") - code.count(")")
        offset += len(line)


def _top_level_variables(source):
    return list({name: comment for name, comment, _, _ in _assignments(source)}.items())


_NUMBER = r"[-+]?(\d+(\.\d*)?|\.\d+)([eE][-+]?\d+)?"
_LITERAL = re.compile(rf'true|false|"(\\.|[^"\\])*"|{_NUMBER}|\[\s*{_NUMBER}(\s*,\s*{_NUMBER}){{0,3}}\s*\]')
_WIDGET = re.compile(rf"\[.*\]|{_NUMBER}")


def _input_parameters(source):
    """{name: description} of what the OpenSCAD Customizer would show: literal values assigned
    before the first "{" and outside /* [Hidden] */ sections."""
    blank = lambda m: re.sub(r"[^\n]", " ", m.group(0))
    code = re.sub(r'/\*.*?\*/|//[^\n]*|"(\\.|[^"\\\n])*"', blank, source, flags=re.S)
    limit = code.find("{") if "{" in code else len(source)
    tabs = [(m.start(), m.group(1)) for m in re.finditer(r"^[ \t]*/\*\s*\[(.*?)\]\s*\*/", source, re.M)]
    found = {}
    for name, trailing, start, end in _assignments(source):
        tab = next((t for at, t in reversed(tabs) if at < start), "")
        if start > limit or tab.strip() == "Hidden" or not _LITERAL.fullmatch(source[start:end].strip()):
            continue
        above = source[:source.rfind("\n", 0, start) + 1].splitlines()
        if above and above[-1].startswith("//"):
            found[name] = above[-1][2:].strip()
        else:  # files that do not follow the Customizer layout describe the value after it
            found[name] = "" if _WIDGET.fullmatch(trailing) else trailing
    return found


def _override(source, values):
    for name, _, start, end in reversed(list(_assignments(source))):
        if name in values:
            source = source[:start] + str(values[name]) + source[end:]
    return source


_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.USub: operator.neg, ast.UAdd: operator.pos}


def _input_name(var, inputs):
    """The input parameter that var is, as "name" or "name[i]"; None for anything computed."""
    m = re.fullmatch(r"\s*([A-Za-z_]\w*)\s*(\[\s*\d+\s*\])?\s*", var or "")
    return m.group(1) if m and m.group(1) in inputs else None


def _evaluate(expression, params):
    """Arithmetic on parameter names, such as "length - 2*inset" or "hole_at[0]"."""
    def walk(n):
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return n.value
        if isinstance(n, ast.Name):
            if n.id not in params:
                raise ValueError(f"var={expression!r}: the .scad file has no parameter {n.id!r}")
            return params[n.id]
        if isinstance(n, ast.BinOp) and type(n.op) in _OPS:
            return _OPS[type(n.op)](walk(n.left), walk(n.right))
        if isinstance(n, ast.UnaryOp) and type(n.op) in _OPS:
            return _OPS[type(n.op)](walk(n.operand))
        if isinstance(n, ast.Subscript):
            return walk(n.value)[int(walk(n.slice))]
        raise ValueError(f"var={expression!r}: only names, numbers, + - * / and [index] are allowed")
    return walk(ast.parse(expression, mode="eval").body)


def _command_line_overrides():
    """`python3 drawing.py -D name=value` changes a parameter without editing the .scad file."""
    out = {}
    for flag, pair in zip(sys.argv, sys.argv[1:]):
        if flag == "-D" and "=" in pair:
            name, value = pair.split("=", 1)
            out[name.strip()] = value.strip()
    return out


class Model:
    """Model("part.scad") renders the file's top level.
    Model("part.scad", call="bracket(w=40);") uses the file and renders that call."""

    def __init__(self, scad, call=None, set=None):
        scad = Path(scad).resolve()
        if not scad.is_file():
            raise FileNotFoundError(scad)
        self.tmp = tempfile.TemporaryDirectory()
        self.stl = Path(self.tmp.name) / "model.stl"
        source = scad.read_text()
        self.variables = _top_level_variables(source)
        self.inputs = _input_parameters(source)
        overrides = {**(set or {}), **_command_line_overrides()}
        unknown = [n for n in overrides if n not in dict(self.variables)]
        if unknown:
            raise ValueError(f"{scad.name} has no top-level variable {', '.join(unknown)}")
        copy = None
        if overrides:  # the copy sits beside the file so that includes still resolve
            fd, name = tempfile.mkstemp(suffix=".scad", dir=scad.parent)
            os.close(fd)
            copy = Path(name)
            copy.write_text(_override(source, overrides))
        try:
            use = copy or scad
            src = use
            if call:
                src = Path(self.tmp.name) / "call.scad"
                src.write_text(f"use <{use}>\n{call}\n")
            _openscad(["-o", str(self.stl), str(src)])
            self.params = self._read_params(use)
        finally:
            if copy:
                copy.unlink()
        self.tris = _read_stl(self.stl)
        if not self.tris:
            raise RuntimeError("the model is empty")
        pts = [p for t in self.tris for p in t]
        self.min = tuple(min(p[i] for p in pts) for i in range(3))
        self.max = tuple(max(p[i] for p in pts) for i in range(3))
        self.size = tuple(self.max[i] - self.min[i] for i in range(3))

    def _read_params(self, scad):
        """Values of the file's top-level variables, as OpenSCAD evaluates them."""
        if not self.variables:
            return {}
        probe, out = Path(self.tmp.name) / "probe.scad", Path(self.tmp.name) / "probe.echo"
        probe.write_text(f"include <{scad}>\n" +
                         "".join(f'echo("PARAM", "{n}", {n});\n' for n, _ in self.variables))
        _openscad(["-o", str(out), str(probe)])
        values = {}
        for m in re.finditer(r'ECHO: "PARAM", "(\w+)", (.*)', out.read_text()):
            try:
                value = json.loads(m.group(2))
            except ValueError:
                continue
            values[m.group(1)] = value
        return values

    def cut(self, normal, offset):
        """Triangles of the model with everything where dot(p, normal) > offset removed."""
        big = 4 * max(max(self.size), max(abs(v) for v in self.min + self.max)) + 10
        axis = next(i for i in range(3) if normal[i])
        coord = offset * normal[axis]
        lo = [-big] * 3
        lo[axis] = coord if normal[axis] > 0 else coord - big
        dims = [2 * big] * 3
        dims[axis] = big
        src = Path(self.tmp.name) / "cut.scad"
        out = Path(self.tmp.name) / "cut.stl"
        src.write_text(f'difference() {{ import("{self.stl}", convexity=10);\n'
                       f"  translate({lo}) cube({dims}); }}\n")
        _openscad(["-o", str(out), str(src)])
        return _read_stl(out)


# ---------------------------------------------------------------- projection

def _project(tris, basis, tol):
    """Return (visible segments, hidden segments) in view coordinates, and the projected tris."""
    r, u, n = basis
    proj = [tuple((dot(p, r), dot(p, u), dot(p, n)) for p in t) for t in tris]
    key = lambda p: tuple(round(c / tol) for c in p)
    edges = {}
    for ti, t in enumerate(tris):
        a, b, c = t
        e1 = [b[i] - a[i] for i in range(3)]
        e2 = [c[i] - a[i] for i in range(3)]
        nv = (e1[1] * e2[2] - e1[2] * e2[1], e1[2] * e2[0] - e1[0] * e2[2], e1[0] * e2[1] - e1[1] * e2[0])
        length = math.sqrt(dot(nv, nv))
        if length < tol * tol:
            continue
        nv = tuple(x / length for x in nv)
        for i in range(3):
            k = tuple(sorted((key(t[i]), key(t[(i + 1) % 3]))))
            edges.setdefault(k, []).append((nv, proj[ti][i], proj[ti][(i + 1) % 3]))

    wanted = []
    for faces in edges.values():
        if len(faces) == 2:
            na, nb = faces[0][0], faces[1][0]
            crease = dot(na, nb) < math.cos(math.radians(20))
            fa, fb = dot(na, n), dot(nb, n)
            silhouette = (fa > 1e-6) != (fb > 1e-6) and dot(na, nb) < 0.99999
            if not (crease or silhouette):
                continue
        wanted.append((faces[0][1], faces[0][2]))

    # grid of occluders
    xs = [p[0] for t in proj for p in t]
    ys = [p[1] for t in proj for p in t]
    x0, y0 = min(xs), min(ys)
    span = max(max(xs) - x0, max(ys) - y0) or 1
    cell = span / 60
    grid = {}
    for t in proj:
        (ax, ay, az), (bx, by, bz), (cx, cy, cz) = t
        det = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
        if abs(det) < tol * tol:
            continue
        rec = (t, det)
        for i in range(int((min(ax, bx, cx) - x0) / cell), int((max(ax, bx, cx) - x0) / cell) + 1):
            for j in range(int((min(ay, by, cy) - y0) / cell), int((max(ay, by, cy) - y0) / cell) + 1):
                grid.setdefault((i, j), []).append(rec)

    def hidden(x, y, z):
        for ((ax, ay, az), (bx, by, bz), (cx, cy, cz)), det in grid.get(
                (int((x - x0) / cell), int((y - y0) / cell)), ()):
            l1 = ((by - cy) * (x - cx) + (cx - bx) * (y - cy)) / det
            l2 = ((cy - ay) * (x - cx) + (ax - cx) * (y - cy)) / det
            l3 = 1 - l1 - l2
            if l1 >= -1e-7 and l2 >= -1e-7 and l3 >= -1e-7 and l1 * az + l2 * bz + l3 * cz > z + tol * 20:
                return True
        return False

    vis, hid = [], []
    for a, b in wanted:
        length = math.hypot(b[0] - a[0], b[1] - a[1])
        if length < tol * 10:
            continue
        at = lambda t: tuple(a[i] + (b[i] - a[i]) * t for i in range(3))
        steps = max(2, int(length / (span / 300)) + 1)
        ts = [(k + 0.5) / steps for k in range(steps)]
        states = [hidden(*at(t)) for t in ts]
        start, state = 0.0, states[0]
        for k in range(1, steps):
            if states[k] != state:
                lo, hi = ts[k - 1], ts[k]
                for _ in range(12):
                    mid = (lo + hi) / 2
                    lo, hi = (mid, hi) if hidden(*at(mid)) == state else (lo, mid)
                (hid if state else vis).append((at(start)[:2], at(lo)[:2]))
                start, state = lo, states[k]
        (hid if state else vis).append((at(start)[:2], at(1.0)[:2]))
    vis = _merge(vis, tol * 10)
    return vis, _uncovered(_merge(hid, tol * 10), vis, tol * 10), proj


def _line_key(seg, tol):
    (ax, ay), (bx, by) = seg
    ang = math.atan2(by - ay, bx - ax) % math.pi
    if math.pi - ang < 1e-4:
        ang = 0.0
    d = (math.cos(ang), math.sin(ang))
    off = ay * d[0] - ax * d[1]
    ta, tb = sorted((ax * d[0] + ay * d[1], bx * d[0] + by * d[1]))
    return (round(ang, 3), round(off / (tol * 5))), d, off, ta, tb


def _intervals(segs, tol):
    lines = {}
    for s in segs:
        k, d, off, a, b = _line_key(s, tol)
        lines.setdefault(k, [d, off, []])[2].append((a, b))
    for entry in lines.values():
        merged = []
        for a, b in sorted(entry[2]):
            if merged and a <= merged[-1][1] + tol:
                merged[-1][1] = max(merged[-1][1], b)
            else:
                merged.append([a, b])
        entry[2] = merged
    return lines


def _segment(d, off, a, b):
    p = lambda t: (t * d[0] - off * d[1], t * d[1] + off * d[0])
    return p(a), p(b)


def _merge(segs, tol):
    """Join collinear pieces, so dashes run continuously along an edge."""
    return [_segment(d, off, a, b) for d, off, iv in _intervals(segs, tol).values() for a, b in iv]


def _uncovered(hid, vis, tol):
    """Drop the parts of hidden lines that a visible line already draws over."""
    seen = _intervals(vis, tol)
    out = []
    for k, (d, off, iv) in _intervals(hid, tol).items():
        for a, b in iv:
            for c, e in seen.get(k, (None, None, []))[2]:
                if e <= a or c >= b:
                    continue
                if c - a > tol:
                    out.append(_segment(d, off, a, c))
                a = max(a, e)
            if b - a > tol:
                out.append(_segment(d, off, a, b))
    return out


# ---------------------------------------------------------------- views

class View:
    """One orthographic view. All points passed to its methods are model coordinates in the
    view's own plane: (x, z) for front/back, (y, z) for right/left, (x, y) for top/bottom."""

    def __init__(self, model, name, cut=None, hidden=None, label=None):
        if name not in VIEWS:
            raise ValueError(f"view must be one of {', '.join(VIEWS)}")
        self.name, self.label = name, label
        self.params = model.params
        self.inputs = model.inputs
        r, u, n = VIEWS[name]
        self.su = sum(r)  # sign of screen right against the model axis
        self.sv = sum(u)
        tol = max(model.size) * 1e-5
        tris = model.tris
        self.hatch = []
        if cut is not None:
            axis = next(i for i in range(3) if n[i])
            offset = cut * n[axis]
            tris = model.cut(n, offset)
        self.vis, self.hid, proj = _project(tris, VIEWS[name], tol)
        if cut is not None:
            self.hatch = [[p[:2] for p in t] for t in proj if all(abs(p[2] - offset) < tol * 10 for p in t)]
            if not self.hatch:
                raise ValueError(f"the cut at {cut} does not pass through the part")
        if hidden is None:
            hidden = cut is None
        if not hidden:
            self.hid = []
        pts = [p for t in proj for p in t]
        self.box = (min(p[0] for p in pts), min(p[1] for p in pts),
                    max(p[0] for p in pts), max(p[1] for p in pts))
        self.width = self.box[2] - self.box[0]
        self.height = self.box[3] - self.box[1]
        self.dims, self.leaders, self.marks, self.lines, self.cuts = [], [], [], [], []
        self.pos = None
        self.scale = 1

    # model (u, v) -> view coordinates
    def _uv(self, p):
        return (p[0] * self.su, p[1] * self.sv)

    def _named(self, var, value):
        """Check that var really is this size."""
        actual = _evaluate(var, self.params)
        if not isinstance(actual, (int, float)) or abs(abs(actual) - value) > 1e-3 * max(1, value):
            raise ValueError(f"var={var!r} is {actual}, but the {self.name} view annotation measures {fmt(value)}")

    def dim_h(self, a, b, side="bottom", level=None, text=None, prefix="", suffix="", ref=False, var=None):
        """Horizontal distance between points a and b, dimensioned above or below the view."""
        self._dim("h", a, b, side, level, text, prefix, suffix, ref, var)

    def dim_v(self, a, b, side="left", level=None, text=None, prefix="", suffix="", ref=False, var=None):
        """Vertical distance between a and b, dimensioned left or right of the view."""
        self._dim("v", a, b, side, level, text, prefix, suffix, ref, var)

    def _dim(self, kind, a, b, side, level, text, prefix, suffix, ref, var):
        ok = ("top", "bottom") if kind == "h" else ("left", "right")
        if side not in ok:
            raise ValueError(f"dim_{kind}: side must be {ok[0]} or {ok[1]}")
        a, b = self._uv(a), self._uv(b)
        i = 0 if kind == "h" else 1
        span = abs(b[i] - a[i])
        label = text if text is not None else f"{prefix}{fmt(span)}{suffix}"
        named = label
        if var:
            self._named(var, span)
            named = f"{prefix}{var.replace(' ', '')}{suffix}"
        if ref:
            label, named = f"({label})", f"({named})"
        self.dims.append(dict(kind=kind, a=a, b=b, side=side, user_level=level, level=level, plain=label,
                              named=named, var=var, text=label))

    def diameter(self, center, d, angle=None, count=1, text=None, note="", length=None, var=None):
        """Centre mark and leader on a circle seen face on. Without angle and length the callout
        is placed where it is clear of corners, dimensions and other views."""
        lead = (f"{count}\u00d7 " if count > 1 else "") + "\u00d8"
        tail = f" {note}" if note else ""
        label = text or f"{lead}{fmt(d)}{tail}"
        named = label
        if var:
            self._named(var, d)
            named = f"{lead} {var}{tail}"
        self.leaders.append(dict(c=self._uv(center), r=d / 2, angle=angle, text=label, plain=label,
                                 named=named, var=var, length=length))
        self.center_mark(center, d)

    def radius(self, center, r, angle=None, text=None, length=None, var=None):
        label = text or f"R{fmt(r)}"
        named = label
        if var:
            self._named(var, r)
            named = f"R {var}"
        self.leaders.append(dict(c=self._uv(center), r=r, angle=angle, text=label, plain=label,
                                 named=named, var=var, length=length))

    def center_mark(self, center, d):
        self.marks.append((self._uv(center), d / 2))

    def centerline(self, a, b):
        self.lines.append((self._uv(a), self._uv(b)))

    def cutting_plane(self, at, letter="A", vertical=True):
        """Mark on this view where a section was taken: a vertical or horizontal line at `at`.
        The arrows point the way the section is viewed: toward +u or +v of the screen."""
        self.cuts.append((at * (self.su if vertical else self.sv), letter, vertical))

    def _extent(self, d):
        """Paper interval a dimension and its label occupy along its own direction."""
        i = 0 if d["kind"] == "h" else 1
        lo, hi = sorted(((d["a"][i] - self.box[i]) * self.scale, (d["b"][i] - self.box[i]) * self.scale))
        width = text_width(d["text"])
        if hi - lo < 7:
            lo, hi_end = lo - 5, hi + 5
        else:
            hi_end = hi
        if width + 2 > hi - lo:
            hi_end = hi + 6 + width
        return lo, hi_end

    def _levels(self):
        """Smallest span nearest the view; dimensions whose lines and labels clear share a level."""
        for side in ("top", "bottom", "left", "right"):
            used = {}
            group = [d for d in self.dims if d["side"] == side]
            i = 0 if side in ("top", "bottom") else 1
            for d in sorted(group, key=lambda d: (d["user_level"] is None, abs(d["b"][i] - d["a"][i]))):
                lo, hi = self._extent(d)
                lv = d["user_level"]
                if lv is None:
                    lv = 1
                    while any(lo < h - 0.5 and hi > l + 0.5 for l, h in used.get(lv, [])):
                        lv += 1
                d["level"] = lv
                used.setdefault(lv, []).append((lo, hi))

    def margins(self):
        """Paper mm the annotations need on each side (left, bottom, right, top)."""
        self._levels()
        m = {s: 3 for s in ("left", "bottom", "right", "top")}
        for d in self.dims:
            m[d["side"]] = max(m[d["side"]], DIM_FIRST + (d["level"] - 1) * DIM_STEP + TEXT + 2)
        for d in self.dims:  # labels that run past the end of the view
            lo, hi = self._extent(d)
            if d["kind"] == "h":
                m["right"] = max(m["right"], hi - self.width * self.scale)
            else:
                m["top"] = max(m["top"], hi - self.height * self.scale)
        if self.label:
            m["bottom"] += TEXT * 2.5
        return m["left"], m["bottom"], m["right"], m["top"]


# ---------------------------------------------------------------- sheet

class Sheet:
    def __init__(self, size="A4", scale="auto", projection="third", title="", material="", finish="",
                 drawing_no="", drawn_by="", date="", notes=()):
        if size not in SHEETS:
            raise ValueError(f"size must be one of {', '.join(SHEETS)}")
        if projection not in ("third", "first"):
            raise ValueError("projection must be 'third' or 'first'")
        self.size, (self.w, self.h) = size, SHEETS[size]
        self.scale, self.requested, self.projection = scale, scale, projection
        self.fields = dict(title=title, material=material, finish=finish, drawing_no=drawing_no,
                           drawn_by=drawn_by, date=date)
        self.notes = list(notes)
        self.views = []
        self.table, self.table_w, self._layout = [], 0, None

    def arrange(self, front, top=None, side=None, extra=(), gap=8):
        """Standard layout. `side` is a "right" or "left" view; its place follows the projection
        convention. Views in `extra` (sections, details) go in the row to the right of the front
        view. The scale is chosen to fit unless the sheet was given one."""
        third = self.projection == "third"
        if side is not None and side.name not in ("left", "right"):
            raise ValueError("side must be a left or right view")
        self._layout = (front, top, side, tuple(extra), gap)
        self._arrange()

    def _arrange(self):
        front, top, side, extra, gap = self._layout
        third = self.projection == "third"
        before, after = [], []
        if side is not None:
            (after if (side.name == "right") == third else before).append(side)
        row = before + [front] + after + list(extra)
        col = [v for v in (top,) if v is not None]
        self.views = row + col
        for s in ([self.requested] if self.requested != "auto" else SCALES):
            if self._place(row, front, top, third, s, gap):
                break
        else:
            if self.requested == "auto":
                raise ValueError("the views do not fit at any scale: use a bigger sheet or fewer views")
            self._place(row, front, top, third, self.requested, gap, force=True)
        self.scale = self.views[0].scale

    def _place(self, row, front, top, third, s, gap, force=False):
        size = {}
        for v in self.views:
            v.scale = s
            l, b, r, t = v.margins()
            size[v] = (l, b, r, t, v.width * s, v.height * s)
        # columns share the front view's left edge, rows its bottom edge
        row_b = max(size[v][1] for v in row)
        row_h = max(size[v][1] + size[v][5] + size[v][3] for v in row)
        x, xs = 0, {}
        for v in row:
            l, b, r, t, w, h = size[v]
            if v is front and top is not None:
                l, r = max(l, size[top][0]), max(r, size[top][2] + size[top][4] - w)
            xs[v] = x + l
            x += l + w + r + gap
        total_w = x - gap
        ys = {v: row_b for v in row}
        total_h = row_h
        if top is not None:
            l, b, r, t, w, h = size[top]
            xs[top] = xs[front]
            if third:
                ys[top] = row_h + gap + b
                total_h = row_h + gap + b + h + t
            else:
                shift = b + h + t + gap
                ys = {v: y + shift for v, y in ys.items()}
                ys[top] = b
                total_h = row_h + shift
        inner_w = self.w - 2 * MARGIN - 8 - (self.table_w + 4 if self.table else 0)
        notes_h = TEXT * 1.7 * (len(self.notes) + 1) if self.notes else 0
        bottom = MARGIN + 4
        full_h = self.h - MARGIN - 4 - bottom
        above_title = full_h - TITLE_H
        if total_w > inner_w or total_h > full_h:
            if not force:
                return False
        # prefer the area above the title block; else use the full height if nothing collides
        for avail_h, base in ((above_title, bottom + TITLE_H), (full_h, bottom + (notes_h if notes_h else 0))):
            if total_h > avail_h - (base - bottom if avail_h == full_h else 0):
                continue
            ox = MARGIN + 4 + (inner_w - total_w) / 2
            oy = base + (self.h - MARGIN - 4 - base - total_h) / 2
            for v in self.views:
                v.pos = (ox + xs[v], oy + ys[v])
            if not any(self._hits_reserved(v) for v in self.views):
                return True
        if force:
            for v in self.views:
                v.pos = (MARGIN + 4 + xs[v], bottom + ys[v])
        return force

    def _bounds(self, v):
        l, b, r, t = v.margins()
        x, y = v.pos
        return (x - l, y - b, x + v.width * v.scale + r, y + v.height * v.scale + t)

    def _reserved(self):
        out = {"title block": (self.w - MARGIN - TITLE_W, MARGIN, self.w - MARGIN, MARGIN + TITLE_H)}
        if self.notes:
            wid = max(text_width(n) for n in self.notes) + 10
            out["notes"] = (MARGIN, MARGIN, MARGIN + wid, MARGIN + TEXT * 1.7 * (len(self.notes) + 1) + 2)
        if self.table:
            height = 6 * (len(self.table) + 1)
            out["parameter table"] = (self.w - MARGIN - self.table_w, self.h - MARGIN - height,
                                      self.w - MARGIN, self.h - MARGIN)
        return out

    def _hits_reserved(self, v):
        return any(_overlap(self._bounds(v), box) for box in self._reserved().values())

    # ---------- output

    def _set_mode(self, params):
        for v in self.views:
            for item in v.dims + v.leaders:
                item["text"] = item["named" if params else "plain"]
        self.table = []
        if not params:
            return
        values, comments = {}, {}
        for v in self.views:
            comments.update(v.inputs)
            values.update({n: v.params[n] for n in v.inputs if n in v.params})
        shown = {_input_name(item["var"], v.inputs) for v in self.views for item in v.dims + v.leaders}
        show = lambda x: fmt(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else json.dumps(x)
        self.table = [(n, show(values[n]), comments[n], n in shown) for n in values]
        wide = lambda i, head: max(text_width(t, 2.5) for t in [head] + [str(row[i]) for row in self.table]) + 4
        self.columns = [wide(0, "PARAMETER"), wide(1, "VALUE"), min(70, wide(2, "MEANING"))]
        self.table_w = sum(self.columns)

    def _keep_input_annotations(self):
        """Take off every annotation that is not an input parameter; return what restores them."""
        saved = [(v, v.dims, v.leaders) for v in self.views]
        for v in self.views:
            v.dims = [d for d in v.dims if _input_name(d["var"], v.inputs)]
            v.leaders = [d for d in v.leaders if _input_name(d["var"], v.inputs)]
        return saved

    def _fit_parameter_sheet(self, clean_scale):
        """This sheet is for reading on screen, so use bigger paper before a smaller scale."""
        family = ["ANSI_A", "ANSI_B"] if self.size.startswith("ANSI") else ["A4", "A3", "A2", "A1"]
        requested = self.requested
        self.requested = "auto"
        try:
            for size in family[family.index(self.size):]:
                self.size, (self.w, self.h) = size, SHEETS[size]
                try:
                    self._arrange()
                except ValueError:
                    continue
                if self.scale >= clean_scale:
                    return
            self._arrange()
        finally:
            self.requested = requested

    def _draw_table(self, c):
        x0, y = self.w - MARGIN - self.table_w, self.h - MARGIN
        rows = [("PARAMETER", "VALUE", "MEANING", False)] + self.table
        for row in rows:
            y -= 6
            x = x0
            for i, width in enumerate(self.columns):
                size = min(2.5, 2.5 * (width - 3) / max(text_width(row[i], 2.5), 1e-6))
                c.text(x + 1.5, y + 1.8, row[i], size, "start", label=False,
                       color=PARAM_COLOR if row[3] and i == 0 else "#000")
                x += width
            c.line((x0, y), (self.w - MARGIN, y), 0.18)
        x = x0
        for width in self.columns:
            c.line((x, self.h - MARGIN), (x, y), 0.18)
            x += width

    def save(self, stem, params=False):
        """Write STEM.svg, and STEM.pdf and STEM.png when rsvg-convert is installed.
        params=True keeps only the dimensions whose var= is an input parameter, labels them with its
        name and adds a table of the input parameters. Prints and returns layout problems."""
        if not self.views:
            raise ValueError("call arrange() first")
        original = (self.size, self.w, self.h)
        saved = []
        self._set_mode(False)
        self._arrange()
        if params:
            clean_scale = self.scale
            self._set_mode(True)
            saved = self._keep_input_annotations()
            self._fit_parameter_sheet(clean_scale)
            missing = [row[0] for row in self.table if not row[3]]
            if missing:
                print("parameters not on any dimension:", ", ".join(missing))
        c = _Canvas(self.w, self.h)
        c.rect(MARGIN, MARGIN, self.w - 2 * MARGIN, self.h - 2 * MARGIN, 0.7)
        for v in self.views:
            _draw_view(c, v)
        self._title_block(c)
        if self.table:
            self._draw_table(c)
        if self.notes:
            y = MARGIN + 4 + TEXT * 1.7 * len(self.notes)
            c.text(MARGIN + 4, y, "NOTES", anchor="start")
            for i, n in enumerate(self.notes, 1):
                c.text(MARGIN + 4, y - TEXT * 1.7 * i, n, anchor="start")
        for v in self.views:  # last, so callouts can avoid everything else
            for ld in v.leaders:
                self._draw_leader(c, v, ld)
        problems = self._check(c)
        for v, dims, leaders in saved:
            v.dims, v.leaders = dims, leaders
        used_size = self.size
        svg = Path(f"{stem}.svg")
        svg.write_text(c.svg(), encoding="utf-8")
        written = [str(svg)]
        if shutil.which("rsvg-convert"):
            for ext, args in (("pdf", ["-f", "pdf"]), ("png", ["-w", str(round(self.w * 8)), "-b", "white"])):
                subprocess.run(["rsvg-convert", *args, "-o", f"{stem}.{ext}", str(svg)], check=True)
                written.append(f"{stem}.{ext}")
        else:
            print("rsvg-convert not found: only SVG written")
        print(f"{used_size}, scale {_scale_name(self.scale)}; wrote {', '.join(written)}")
        self.size, self.w, self.h = original
        for p in problems:
            print("LAYOUT:", p)
        return problems

    def _check(self, c):
        problems = [f"callout '{t}' runs through a corner: change or drop its angle and length"
                    for t in c.corner_hits]
        problems += [f"callout '{t}' covers a part edge: shorten the text or set angle and length" for t in c.edge_hits]
        frame = (MARGIN, MARGIN, self.w - MARGIN, self.h - MARGIN)
        for text, box in c.labels:
            if box[0] < frame[0] or box[1] < frame[1] or box[2] > frame[2] or box[3] > frame[3]:
                problems.append(f"'{text}' leaves the frame")
        free = [(t, b) for t, b in c.labels if t]
        for i, (a, ba) in enumerate(free):
            for b, bb in free[i + 1:]:
                if _overlap(ba, bb):
                    problems.append(f"labels '{a}' and '{b}' overlap")
        for owner, text, box in c.callouts:
            if any(_overlap(box, line) for line in c.strokes):
                problems.append(f"callout '{text}' lies across a dimension line: change its angle or length")
            for v, body in c.bodies:
                if v is not owner and _overlap(box, body):
                    problems.append(f"callout '{text}' runs into the {v.name} view")
            for name, reserved in self._reserved().items():
                if _overlap(box, reserved):
                    problems.append(f"callout '{text}' runs into the {name}")
        for v in self.views:
            vb = self._bounds(v)
            if vb[0] < frame[0] or vb[1] < frame[1] or vb[2] > frame[2] or vb[3] > frame[3]:
                problems.append(f"the {v.name} view and its dimensions leave the frame")
            for name, box in self._reserved().items():
                if _overlap(vb, box):
                    problems.append(f"the {v.name} view runs into the {name}")
        return problems

    def _draw_leader(self, c, v, ld):
        s = v.scale
        P = lambda p: (v.pos[0] + (p[0] - v.box[0]) * s, v.pos[1] + (p[1] - v.box[1]) * s)
        cx, cy = P(ld["c"])
        frame = (MARGIN, MARGIN, self.w - MARGIN, self.h - MARGIN)
        angles = [ld["angle"]] if ld["angle"] is not None else \
            [45, 135, -45, -135, 30, 150, -30, -150, 60, 120, -60, -120]
        lengths = [ld["length"]] if ld["length"] is not None else [14, 20, 28, 10, 36]
        tw = text_width(ld["text"])
        best = None
        for length in lengths:
            for angle in angles:
                a = math.radians(angle)
                u = (math.cos(a), math.sin(a))
                tip = (cx + u[0] * ld["r"] * s, cy + u[1] * ld["r"] * s)
                knee = (tip[0] + u[0] * length, tip[1] + u[1] * length)
                sign = 1 if u[0] >= 0 else -1
                end = (knee[0] + sign * 3, knee[1])
                x = knee[0] + sign * 4
                y = knee[1] - TEXT * 0.35
                box = (x if sign > 0 else x - tw, y - TEXT * 0.2, x + tw if sign > 0 else x, y + TEXT * 0.8)
                corner = any(math.dist(q, tip) > 1.5 and min(_distance(q, tip, knee), _distance(q, knee, end)) < 1.2
                             for q in c.corners)
                near = (box[0] - 1, box[1] - 0.5, box[2] + 1, box[3] + 0.5)  # clearance from part edges
                on_edge = any(_crosses(p, q, near) for p, q in c.edges)
                score = 10 * corner + 8 * on_edge
                score += 4 * sum(_overlap(box, b) for b in c.strokes + c.extensions)
                score += 6 * sum(_overlap(box, b) for _, b in c.labels)
                score += 6 * sum(_overlap(box, b) for b in self._reserved().values())
                score += 6 * sum(_overlap(box, b) for w, b in c.bodies if w is not v)
                score += 3 * sum(_overlap(box, b) for w, b in c.bodies if w is v)
                score += 20 * (box[0] < frame[0] or box[1] < frame[1] or box[2] > frame[2] or box[3] > frame[3])
                score += 2 * sum(_crosses(tip, knee, b) for _, b in c.labels)
                if best is None or score < best[0]:
                    best = (score, corner, on_edge, tip, knee, end, x, y, sign, u)
        _, corner, on_edge, tip, knee, end, x, y, sign, u = best
        c.line(tip, knee, 0.18)
        c.line(knee, end, 0.18)
        c.arrow(tip, (-u[0], -u[1]))
        c.text(x, y, ld["text"], anchor="start" if sign > 0 else "end", halo=True,
               color=PARAM_COLOR if self.table and ld["var"] else "#000")
        c.callouts.append((v, ld["text"], c.labels[-1][1]))
        if corner:
            c.corner_hits.append(ld["text"])
        if on_edge:
            c.edge_hits.append(ld["text"])

    def _title_block(self, c):
        x, y = self.w - MARGIN - TITLE_W, MARGIN
        c.rect(x, y, TITLE_W, TITLE_H, 0.5)
        for yy in (y + 10, y + 20, y + 30):
            c.line((x, yy), (x + TITLE_W, yy), 0.25)

        def cell(cx, cy, w, caption, value, size=TEXT):
            c.text(cx + 1.5, cy + 7, caption, 2, "start", label=False)
            size = min(size, size * (w - 3) / max(text_width(value, size), 1e-6))
            c.text(cx + 1.5, cy + 2, value, size, "start", label=False)

        def row(cy, cells):
            cx = x
            for w, caption, value in cells:
                if cx > x:
                    c.line((cx, cy), (cx, cy + 10), 0.25)
                cell(cx, cy, w, caption, value)
                cx += w

        f = self.fields
        c.text(x + 1.5, y + 37, "TITLE", 2, "start", label=False)
        c.text(x + 1.5, y + 31.5, f["title"], min(5, 5 * 145 / max(text_width(f["title"], 5), 1)), "start", label=False)
        row(y + 20, [(75, "MATERIAL", f["material"]), (75, "FINISH", f["finish"])])
        row(y + 10, [(50, "DRAWING No.", f["drawing_no"]), (50, "DRAWN BY", f["drawn_by"]), (50, "DATE", f["date"])])
        row(y, [(30, "SCALE", _scale_name(self.scale)), (30, "SHEET", self.size), (30, "UNITS", "mm"),
                (60, f"{self.projection.upper()} ANGLE", "")])
        # projection symbol: truncated cone and its end view
        cx, cy = x + 120, y + 4
        end, cone = (cx, cx + 14) if self.projection == "third" else (cx + 14, cx)
        for rad in (3, 1.5):
            c.circle((end, cy), rad, 0.25)
        small_first = [(cone - 4, cy - 1.5), (cone + 4, cy - 3), (cone + 4, cy + 3), (cone - 4, cy + 1.5)]
        c.polygon(small_first, "none", 0.25)
        c.line((cx - 5, cy), (cx + 19, cy), 0.13, "4 1 0.5 1")


def _distance(q, a, b):
    """Distance from point q to the segment a-b."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    t = max(0, min(1, ((q[0] - a[0]) * dx + (q[1] - a[1]) * dy) / (dx * dx + dy * dy or 1)))
    return math.hypot(q[0] - a[0] - t * dx, q[1] - a[1] - t * dy)


def _crosses(a, b, box):
    return any(box[0] < a[0] + (b[0] - a[0]) * k / 40 < box[2] and box[1] < a[1] + (b[1] - a[1]) * k / 40 < box[3]
               for k in range(41))


def _corners(segments):
    """Points where drawn edges meet at more than 30 degrees."""
    ends = {}
    for a, b in segments:
        ang = math.atan2(b[1] - a[1], b[0] - a[0]) % math.pi
        for p in (a, b):
            ends.setdefault((round(p[0], 1), round(p[1], 1)), []).append(ang)
    return [p for p, angs in ends.items()
            if any(math.radians(30) < abs(x - y) < math.radians(150) for x in angs for y in angs)]


def _union(items):
    """items: (axis, coordinate, from, to). Overlapping collinear ones become one."""
    lines = {}
    for axis, at, a, b in items:
        lines.setdefault((axis, round(at, 2)), []).append(sorted((a, b)))
    out = []
    for (axis, at), spans in lines.items():
        spans.sort()
        merged = [spans[0]]
        for a, b in spans[1:]:
            if a <= merged[-1][1] + 0.05:
                merged[-1][1] = max(merged[-1][1], b)
            else:
                merged.append([a, b])
        out += [(axis, at, a, b) for a, b in merged]
    return out


def _ends(seg):
    axis, at, a, b = seg
    return ((a, at), (b, at)) if axis == 0 else ((at, a), (at, b))


def _scale_name(s):
    return f"{fmt(s)}:1" if s >= 1 else f"1:{fmt(1 / s)}"


def _overlap(a, b, slack=0.2):
    return a[0] < b[2] - slack and b[0] < a[2] - slack and a[1] < b[3] - slack and b[1] < a[3] - slack


class _Canvas:
    """SVG with the origin at the bottom left and y up, in millimetres."""

    def __init__(self, w, h):
        self.w, self.h, self.out, self.labels = w, h, [], []
        self.strokes, self.callouts, self.bodies = [], [], []  # for the layout check
        self.extensions, self.corners, self.corner_hits = [], [], []
        self.edges, self.edge_hits = [], []

    def _y(self, y):
        return self.h - y

    def chain(self, a, b, width=0.18):
        """Centre line that starts and ends on a long dash, whatever its length."""
        length = math.dist(a, b)
        short, gap = 1.0, 1.2
        n = max(1, round((length - 7) / (7 + short + 2 * gap)))
        long = (length - n * (short + 2 * gap)) / (n + 1)
        if long < 0.6:  # too short to show a dash-dot pattern at all
            self.line(a, b, width)
            return
        at = lambda t: (a[0] + (b[0] - a[0]) * t / length, a[1] + (b[1] - a[1]) * t / length)
        t = 0
        for i in range(n + 1):
            self.line(at(t), at(t + long), width, cap="butt")
            if i < n:
                self.line(at(t + long + gap), at(t + long + gap + short), width, cap="butt")
            t += long + short + 2 * gap

    def line(self, a, b, width, dash=None, color="#000", cap="round"):
        d = f' stroke-dasharray="{dash}"' if dash else ""
        self.out.append(f'<line x1="{a[0]:.3f}" y1="{self._y(a[1]):.3f}" x2="{b[0]:.3f}" y2="{self._y(b[1]):.3f}" '
                        f'stroke="{color}" stroke-width="{width}" stroke-linecap="{cap}"{d}/>')

    def rect(self, x, y, w, h, width):
        self.polygon([(x, y), (x + w, y), (x + w, y + h), (x, y + h)], "none", width)

    def polygon(self, pts, fill, width=0):
        p = " ".join(f"{x:.3f},{self._y(y):.3f}" for x, y in pts)
        stroke = f' stroke="#000" stroke-width="{width}"' if width else ""
        self.out.append(f'<polygon points="{p}" fill="{fill}"{stroke}/>')

    def circle(self, c, r, width):
        self.out.append(f'<circle cx="{c[0]:.3f}" cy="{self._y(c[1]):.3f}" r="{r}" fill="none" stroke="#000" '
                        f'stroke-width="{width}"/>')

    def text(self, x, y, s, size=TEXT, anchor="middle", rotate=False, label=True, halo=False, color="#000"):
        if not s:
            return
        w = text_width(s, size)
        if label:
            off = {"start": 0, "middle": w / 2, "end": w}[anchor]
            box = (x - size * 0.8, y - off, x + size * 0.2, y - off + w) if rotate else \
                  (x - off, y - size * 0.2, x - off + w, y + size * 0.8)
            self.labels.append((s, box))
        r = f' transform="rotate(-90 {x:.3f} {self._y(y):.3f})"' if rotate else ""
        h = ' stroke="#fff" stroke-width="1.2" paint-order="stroke"' if halo else ""
        self.out.append(f'<text x="{x:.3f}" y="{self._y(y):.3f}" font-size="{size:.2f}" text-anchor="{anchor}"'
                        f' fill="{color}"{h}{r}>{escape(s)}</text>')

    def arrow(self, tip, direction):
        dx, dy = direction
        base = (tip[0] - dx * 2.8, tip[1] - dy * 2.8)
        self.polygon([tip, (base[0] - dy * 0.5, base[1] + dx * 0.5), (base[0] + dy * 0.5, base[1] - dx * 0.5)], "#000")

    def svg(self):
        return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{self.w}mm" height="{self.h}mm" '
                f'viewBox="0 0 {self.w} {self.h}" font-family="Liberation Sans, Arial, Helvetica, sans-serif">\n'
                f'<rect width="{self.w}" height="{self.h}" fill="#fff"/>\n' + "\n".join(self.out) + "\n</svg>\n")


def _draw_view(c, v):
    s = v.scale
    x0, y0 = v.pos
    P = lambda p: (x0 + (p[0] - v.box[0]) * s, y0 + (p[1] - v.box[1]) * s)
    right, topy = x0 + v.width * s, y0 + v.height * s

    c.bodies.append((v, (x0, y0, right, topy)))

    # hatching: 45 degree lines clipped to every triangle of the cut face
    for tri in v.hatch:
        pts = [P(p) for p in tri]
        k = [p[1] - p[0] for p in pts]
        n = math.ceil(min(k) / 2.5)
        while n * 2.5 < max(k):
            lv = n * 2.5
            cross = []
            for i in range(3):
                a, b, ka, kb = pts[i], pts[(i + 1) % 3], k[i], k[(i + 1) % 3]
                if (ka - lv) * (kb - lv) <= 0 and ka != kb:
                    t = (lv - ka) / (kb - ka)
                    cross.append((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t))
            if len(cross) >= 2:
                c.line(min(cross), max(cross), 0.18)
            n += 1
    for a, b in v.hid:
        c.line(P(a), P(b), 0.25, "2.5 1.2")
    for a, b in v.vis:
        c.line(P(a), P(b), 0.5)
    edges = [(P(a), P(b)) for a, b in v.vis]
    c.edges += edges
    c.corners += _corners(edges)
    # centre marks and centre lines, as (axis, coordinate, from, to) where they are straight along an axis
    straight = []
    for center, r in v.marks:
        x, y = P(center)
        e = r * s + 2.5
        straight += [(0, y, x - e, x + e), (1, x, y - e, y + e)]
    for a, b in v.lines:
        a, b = P(a), P(b)
        if abs(a[1] - b[1]) < 0.01:
            straight.append((0, a[1], a[0], b[0]))
        elif abs(a[0] - b[0]) < 0.01:
            straight.append((1, a[0], a[1], b[1]))
        else:
            c.chain(a, b)
    straight = _union(straight) if straight else []
    # a cutting plane replaces the centre line it runs along
    planes = [(1, P((at, 0))[0]) if vertical else (0, P((0, at))[1]) for at, _, vertical in v.cuts]
    for seg in straight:
        if not any(seg[0] == axis and abs(seg[1] - at) < 0.05 for axis, at in planes):
            c.chain(*_ends(seg))

    extensions = []
    for d in v.dims:
        h = d["kind"] == "h"
        i, j = (0, 1) if h else (1, 0)
        a, b = sorted((P(d["a"]), P(d["b"])), key=lambda p: p[i])
        off = DIM_FIRST + (d["level"] - 1) * DIM_STEP
        at = {"top": topy + off, "bottom": y0 - off, "left": x0 - off, "right": right + off}[d["side"]]
        xy = lambda along, across: (along, across) if h else (across, along)
        for p in (a, b):
            sign = 1 if at >= p[j] else -1
            start = p[j] + sign * 1
            # where a centre line already runs toward the dimension, continue from its end
            for axis, coord, lo_, hi_ in straight:
                if axis == j and abs(coord - p[i]) < 0.05 and lo_ - 0.05 <= p[j] <= hi_ + 0.05:
                    start = hi_ if sign > 0 else lo_
            stop = at + sign * 1.5
            if (stop - start) * sign > 0:
                extensions.append((j, p[i], start, stop))
        lo, hi = a[i], b[i]
        tw = text_width(d["text"])
        unit = xy(1, 0)
        back = (-unit[0], -unit[1])
        mid, anchor = (lo + hi) / 2, "middle"
        (ax, ay), (bx, by) = xy(lo, at), xy(hi, at)
        c.strokes.append((ax - 0.3, ay - 0.3, bx + 0.3, by + 0.3))
        if hi - lo >= 7:
            c.line(xy(lo, at), xy(hi, at), 0.18)
            c.arrow(xy(lo, at), back)
            c.arrow(xy(hi, at), unit)
        else:
            c.line(xy(lo - 5, at), xy(hi + 5, at), 0.18)
            c.arrow(xy(lo, at), unit)
            c.arrow(xy(hi, at), back)
        if tw + 2 > hi - lo:
            mid, anchor = hi + 5.5, "start"
            c.line(xy(hi, at), xy(hi + 6 + tw, at), 0.18)
        gap = 1.8 if d["text"].startswith("(") else 1.2  # brackets hang low; keep their halo off the line
        tx, ty = xy(mid, at + gap if h else at - gap)
        c.text(tx, ty, d["text"], anchor=anchor, rotate=not h, halo=True,
               color=PARAM_COLOR if d["text"] != d["plain"] else "#000")

    for seg in (_union(extensions) if extensions else []):
        a, b = _ends(seg)
        c.line(a, b, 0.18)
        c.extensions.append((a[0] - 0.1, a[1] - 0.1, b[0] + 0.1, b[1] + 0.1))

    for at, letter, vertical in v.cuts:
        if vertical:
            x = P((at, 0))[0]
            ends = [(x, y0 - 7), (x, topy + 7)]
            c.chain(*ends)
            for e, inward in zip(ends, (1, -1)):
                c.line(e, (e[0], e[1] + inward * 5), 0.7, cap="butt")
                c.line(e, (e[0] + 7, e[1]), 0.35)
                c.arrow((e[0] + 7, e[1]), (1, 0))
                c.text(e[0] + 9, e[1] - 1.5, letter, 5, "start")
        else:
            y = P((0, at))[1]
            ends = [(x0 - 7, y), (right + 7, y)]
            c.chain(*ends)
            for e, inward in zip(ends, (1, -1)):
                c.line(e, (e[0] + inward * 5, e[1]), 0.7, cap="butt")
                c.line(e, (e[0], e[1] + 7), 0.35)
                c.arrow((e[0], e[1] + 7), (0, 1))
                c.text(e[0], e[1] + 9, letter, 5)

    if v.label:
        bottom = y0 - (v.margins()[1] - TEXT * 2.5) - TEXT
        c.text((x0 + right) / 2, bottom, v.label, 4.5)
