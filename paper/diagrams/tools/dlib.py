"""Small library for writing uncompressed draw.io diagrams in KubePulse's IEEE print style.

Specs place cells in absolute coordinates (pixels at 100% export). A cell may name a parent
container; the writer converts its geometry to parent-relative coordinates, so moving a
container in draw.io moves its children. Edges always live on the root layer.

Label mini-markup (escaped as HTML, then written with html=1):
  **bold**   ~~italic~~   newline -> line break
Everything else is plain text, so identifiers such as probe_dns_success need no escaping.
"""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

FONT_FAMILY = "Times New Roman"
FONT_SIZE = 8
LINE_H = FONT_SIZE * 1.2  # draw.io HTML labels use a 1.2 line height
BLUE = "#1F5FAD"
FONT = f"fontFamily={FONT_FAMILY};fontSize={FONT_SIZE};fontColor=#000000;html=1;whiteSpace=wrap;"

ROUND = "rounded=1;absoluteArcSize=1;arcSize=6;"
CONTAINER = "container=1;collapsible=0;recursiveResize=0;"

STYLES: dict[str, str] = {
    # cluster or other boundary: dashed rounded rectangle, label top left
    "boundary": "rounded=1;absoluteArcSize=1;arcSize=10;dashed=1;dashPattern=4 2;fillColor=none;"
    "strokeColor=#000000;strokeWidth=0.75;verticalAlign=top;align=left;spacingLeft=4;spacingTop=-2;"
    + CONTAINER,
    # Kubernetes node: plain rectangle, light grey
    "node": "rounded=0;fillColor=#F2F2F2;strokeColor=#000000;strokeWidth=0.75;verticalAlign=top;"
    "align=left;spacingLeft=4;spacingTop=-2;" + CONTAINER,
    # pod or container (not KubePulse): small rounded rectangle
    "pod": ROUND + "fillColor=#FFFFFF;strokeColor=#000000;strokeWidth=0.75;",
    # KubePulse component: blue accent border
    "kp": ROUND + f"fillColor=#FFFFFF;strokeColor={BLUE};strokeWidth=1.25;",
    # KubePulse pod or group holding components
    "kpgroup": ROUND + f"fillColor=#F3F6FA;strokeColor={BLUE};strokeWidth=1.25;verticalAlign=top;"
    "align=left;spacingLeft=4;spacingTop=-2;" + CONTAINER,
    # Kubernetes control-plane or node component (API server, kubelet)
    "k8s": "rounded=0;fillColor=#D9D9D9;strokeColor=#000000;strokeWidth=0.75;",
    # data store
    "store": "shape=cylinder3;boundedLbl=1;backgroundOutline=1;size=4;fillColor=#FFFFFF;"
    "strokeColor=#000000;strokeWidth=0.75;",
    "kpstore": "shape=cylinder3;boundedLbl=1;backgroundOutline=1;size=4;fillColor=#FFFFFF;"
    f"strokeColor={BLUE};strokeWidth=1.25;",
    # external system: cloud with a thin border, or a thin rounded box
    "ext": "ellipse;shape=cloud;fillColor=#FFFFFF;strokeColor=#000000;strokeWidth=0.75;",
    "extbox": ROUND + "fillColor=#FFFFFF;strokeColor=#7F7F7F;strokeWidth=0.75;",
    # process step or plain box
    "step": "rounded=0;fillColor=#FFFFFF;strokeColor=#000000;strokeWidth=0.75;",
    "greystep": "rounded=0;fillColor=#F2F2F2;strokeColor=#000000;strokeWidth=0.75;",
    # boxed note (grey thin border, text top left)
    "notebox": "rounded=0;fillColor=#FFFFFF;strokeColor=#A6A6A6;strokeWidth=0.75;align=left;"
    "verticalAlign=top;spacingLeft=4;spacingTop=-1;",
    # planned, not run: grey and dashed
    "planned": ROUND + "fillColor=#F2F2F2;strokeColor=#808080;strokeWidth=0.75;dashed=1;"
    "dashPattern=3 2;fontColor=#595959;",
    # free text
    "text": "text;strokeColor=none;fillColor=none;align=left;verticalAlign=middle;spacing=0;",
    "ctext": "text;strokeColor=none;fillColor=none;align=center;verticalAlign=middle;spacing=0;",
    "note": "text;strokeColor=none;fillColor=none;align=left;verticalAlign=top;spacing=0;"
    "fontColor=#404040;",
    # small round marker with a letter or digit
    "badge": "ellipse;shape=ellipse;perimeter=ellipsePerimeter;fillColor=#000000;strokeColor=#000000;strokeWidth=0.75;fontColor=#FFFFFF;"
    "fontStyle=1;spacing=0;",
    "obadge": "ellipse;shape=ellipse;perimeter=ellipsePerimeter;fillColor=#FFFFFF;strokeColor=#000000;strokeWidth=0.75;fontStyle=1;spacing=0;",
    # straight line drawn as a vertex (direction=south for vertical)
    "vline": f"line;shape=line;strokeWidth=1.25;direction=south;dashed=1;dashPattern=4 2;strokeColor={BLUE};"
    "fillColor=none;",
    "hline": "line;shape=line;strokeWidth=0.75;strokeColor=#7F7F7F;fillColor=none;",
    "tick": "line;shape=line;strokeWidth=1;direction=south;strokeColor=#000000;fillColor=none;",
    # document (run artifact)
    "doc": "shape=note;size=5;fillColor=#FFFFFF;strokeColor=#000000;strokeWidth=0.75;align=left;"
    "verticalAlign=top;spacingLeft=3;spacingTop=-1;",
}

EDGE = (
    "edgeStyle=orthogonalEdgeStyle;rounded=0;orthogonalLoop=1;html=1;endArrow=block;endFill=1;"
    "endSize=4;startSize=4;strokeColor=#000000;strokeWidth=0.75;"
    f"fontFamily={FONT_FAMILY};fontSize={FONT_SIZE};fontColor=#000000;labelBackgroundColor=#FFFFFF;"
)

CONTAINER_KINDS = {"boundary", "node", "kpgroup"}


# ------------------------------------------------------------------ text
def to_html(label: str) -> str:
    """Mini-markup to the HTML that draw.io stores in `value`."""
    s = html.escape(label, quote=False)
    s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
    s = re.sub(r"~~(.+?)~~", r"<i>\1</i>", s)
    return s.replace("\n", "<br>")


def runs(label: str) -> list[list[tuple[str, bool, bool]]]:
    """Split a label into lines of (text, bold, italic) runs."""
    out = []
    for line in label.split("\n"):
        parts: list[tuple[str, bool, bool]] = []
        bold = ital = False
        for tok in re.split(r"(\*\*|~~)", line):
            if tok == "**":
                bold = not bold
            elif tok == "~~":
                ital = not ital
            elif tok:
                parts.append((tok, bold, ital))
        out.append(parts)
    return out


class Measure:
    """Text widths from the real Times New Roman metrics when Pillow is installed."""

    def __init__(self) -> None:
        self.fonts = {}
        try:
            from PIL import ImageFont  # optional

            base = Path("C:/Windows/Fonts")
            names = {(False, False): "times.ttf", (True, False): "timesbd.ttf",
                     (False, True): "timesi.ttf", (True, True): "timesbi.ttf"}
            for key, name in names.items():
                for cand in (base / name, Path("/usr/share/fonts/truetype/msttcorefonts") / name):
                    if cand.exists():
                        self.fonts[key] = ImageFont.truetype(str(cand), FONT_SIZE * 10)
                        break
        except Exception:  # noqa: BLE001 - measuring is best effort
            self.fonts = {}

    def width(self, text: str, bold: bool = False, ital: bool = False, size: float = FONT_SIZE) -> float:
        f = self.fonts.get((bold, ital))
        if f is None:
            return len(text) * size * (0.5 if bold else 0.46)
        return f.getlength(text) / 10 * size / FONT_SIZE

    def wrap(self, label: str, avail: float, size: float = FONT_SIZE) -> list[list[tuple[str, bool, bool]]]:
        """Greedy word wrap like a browser: breaks at spaces and after hyphens."""
        lines_out = []
        for parts in runs(label):
            words: list[tuple[str, bool, bool]] = []
            for text, b, i in parts:
                for w in re.findall(r"[^ -]*-|[^ -]+-?| ", text):
                    words.append((w, b, i))
            cur: list[tuple[str, bool, bool]] = []
            cur_w = 0.0
            for w, b, i in words:
                ww = self.width(w, b, i, size)
                if w == " " and not cur:
                    continue
                if cur and cur_w + ww > avail and w != " ":
                    while cur and cur[-1][0] == " ":
                        cur_w -= self.width(" ", cur[-1][1], cur[-1][2], size)
                        cur.pop()
                    lines_out.append(cur)
                    cur, cur_w = [], 0.0
                cur.append((w, b, i))
                cur_w += ww
            lines_out.append(cur)
        return lines_out

    def size(self, label: str, avail: float, size: float = FONT_SIZE) -> tuple[float, float]:
        lines = self.wrap(label, avail, size)
        w = max((sum(self.width(t, b, i, size) for t, b, i in ln) for ln in lines), default=0)
        return w, len(lines) * size * 1.2


MEASURE = Measure()


def style_dict(style: str) -> dict[str, str]:
    """Parse a draw.io style string; later keys win, as in draw.io."""
    out: dict[str, str] = {}
    for part in style.split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k] = v
        elif part:
            out[part] = ""
    return out


def inner_width(kind: str, w: float, extra: str = "") -> float:
    """Width that a label of a box of this kind can use."""
    st = style_dict(FONT + STYLES[kind] + extra)
    sp = float(st.get("spacing", "2"))
    return w - 2 * sp - float(st.get("spacingLeft", "0")) - float(st.get("spacingRight", "0"))


# ------------------------------------------------------------------ model
@dataclass
class Cell:
    id: str
    kind: str
    x: float
    y: float
    w: float
    h: float
    label: str = ""
    parent: str | None = None
    extra: str = ""
    align: str | None = None  # left | center | right
    valign: str | None = None  # top | middle | bottom
    size: float = FONT_SIZE

    @property
    def x2(self) -> float:
        return self.x + self.w

    @property
    def y2(self) -> float:
        return self.y + self.h

    @property
    def cx(self) -> float:
        return self.x + self.w / 2

    @property
    def cy(self) -> float:
        return self.y + self.h / 2

    def style(self) -> str:
        s = FONT + STYLES[self.kind]
        if self.size != FONT_SIZE:
            s += f"fontSize={self.size:g};"
        if self.align:
            s += f"align={self.align};"
        if self.valign:
            s += f"verticalAlign={self.valign};"
        return s + self.extra


@dataclass
class Edge:
    id: str
    src: str
    tgt: str
    label: str = ""
    s: str = "b"  # exit side of the source: t b l r
    t: str = "t"  # entry side of the target
    sp: float | None = None  # absolute x (t/b sides) or y (l/r sides) of the exit point
    tp: float | None = None
    pts: tuple[tuple[float, float], ...] = ()
    dashed: bool = False
    arrow: str = "end"  # end | both | none
    lpos: float = 0.0  # label position along the edge, -1 .. 1
    loff: tuple[float, float] = (0.0, 0.0)
    lalign: str = "center"
    extra: str = ""


@dataclass
class Diagram:
    name: str
    width: float
    height: float
    cells: dict[str, Cell] = field(default_factory=dict)
    edges: list[Edge] = field(default_factory=list)

    # -------------------------------------------------- building
    def box(self, id: str, kind: str, x: float, y: float, w: float, h: float, label: str = "",
            parent: str | None = None, **kw) -> Cell:
        if id in self.cells or any(e.id == id for e in self.edges):
            raise ValueError(f"{self.name}: duplicate id {id}")
        if parent is not None and parent not in self.cells:
            raise ValueError(f"{self.name}: {id}: unknown parent {parent}")
        c = Cell(id, kind, x, y, w, h, label, parent, **kw)
        self.cells[id] = c
        return c

    def edge(self, id: str, src: str, tgt: str, label: str = "", **kw) -> Edge:
        if id in self.cells or any(e.id == id for e in self.edges):
            raise ValueError(f"{self.name}: duplicate id {id}")
        for end in (src, tgt):
            if end not in self.cells:
                raise ValueError(f"{self.name}: edge {id}: unknown end {end}")
        e = Edge(id, src, tgt, label, **kw)
        self.edges.append(e)
        return e

    # -------------------------------------------------- geometry
    @staticmethod
    def side_point(c: Cell, side: str, p: float | None) -> tuple[float, float]:
        if side == "t":
            return (c.cx if p is None else p, c.y)
        if side == "b":
            return (c.cx if p is None else p, c.y2)
        if side == "l":
            return (c.x, c.cy if p is None else p)
        if side == "r":
            return (c.x2, c.cy if p is None else p)
        raise ValueError(side)

    @staticmethod
    def frac(c: Cell, side: str, p: float | None) -> tuple[float, float]:
        x, y = Diagram.side_point(c, side, p)
        fx = 0.0 if c.w == 0 else (x - c.x) / c.w
        fy = 0.0 if c.h == 0 else (y - c.y) / c.h
        return round(fx, 4), round(fy, 4)

    def path(self, e: Edge) -> list[tuple[float, float]]:
        """Orthogonal polyline from the exit point through the waypoints to the entry point."""
        s = self.side_point(self.cells[e.src], e.s, e.sp)
        t = self.side_point(self.cells[e.tgt], e.t, e.tp)
        raw = [s, *e.pts, t]
        out = [raw[0]]
        n = len(raw) - 1
        for k, (a, b) in enumerate(zip(raw, raw[1:])):
            if abs(a[0] - b[0]) > 0.5 and abs(a[1] - b[1]) > 0.5:
                first_h = e.s in "lr" if k == 0 else None
                last_h = e.t in "lr" if k == n - 1 else None
                if first_h is not None and last_h is not None and first_h == last_h:
                    if first_h:  # Z shape, vertical leg in the middle
                        mx = (a[0] + b[0]) / 2
                        out += [(mx, a[1]), (mx, b[1])]
                    else:
                        my = (a[1] + b[1]) / 2
                        out += [(a[0], my), (b[0], my)]
                elif first_h is True or last_h is False:
                    out.append((b[0], a[1]))
                else:
                    out.append((a[0], b[1]))
            out.append(b)
        return out

    def label_rect(self, e: Edge) -> tuple[float, float, float, float] | None:
        if not e.label:
            return None
        pts = self.path(e)
        segs = list(zip(pts, pts[1:]))
        lens = [abs(a[0] - b[0]) + abs(a[1] - b[1]) for a, b in segs]
        total = sum(lens) or 1
        target = (e.lpos + 1) / 2 * total
        acc = 0.0
        px, py = pts[0]
        for (a, b), ln in zip(segs, lens):
            if acc + ln >= target and ln > 0:
                f = (target - acc) / ln
                px, py = a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f
                break
            acc += ln
        w, h = MEASURE.size(e.label, 10_000)
        cx, cy = px + e.loff[0], py + e.loff[1]
        if e.lalign == "left":
            return (cx, cy - h / 2, w, h)
        return (cx - w / 2, cy - h / 2, w, h)

    def abs_to_rel(self, c: Cell) -> tuple[float, float]:
        if c.parent is None:
            return c.x, c.y
        p = self.cells[c.parent]
        return c.x - p.x, c.y - p.y

    # -------------------------------------------------- output
    def to_xml(self) -> ET.Element:
        mxfile = ET.Element("mxfile", host="paper-diagrams-build", type="device", compressed="false")
        diagram = ET.SubElement(mxfile, "diagram", id=self.name, name=self.name)
        model = ET.SubElement(diagram, "mxGraphModel", dx="0", dy="0", grid="1", gridSize="2",
                              guides="1", tooltips="1", connect="1", arrows="1", fold="1",
                              page="0", pageScale="1", pageWidth=f"{self.width:g}",
                              pageHeight=f"{self.height:g}", math="0", shadow="0",
                              background="#FFFFFF")
        root = ET.SubElement(model, "root")
        ET.SubElement(root, "mxCell", id="0")
        ET.SubElement(root, "mxCell", id="1", parent="0")
        order = self._parent_first()
        for c in order:
            el = ET.SubElement(root, "mxCell", id=c.id, value=to_html(c.label), style=c.style(),
                               vertex="1", parent=c.parent or "1")
            rx, ry = self.abs_to_rel(c)
            ET.SubElement(el, "mxGeometry", x=f"{rx:g}", y=f"{ry:g}", width=f"{c.w:g}",
                          height=f"{c.h:g}", **{"as": "geometry"})
        for e in self.edges:
            sx, sy = self.frac(self.cells[e.src], e.s, e.sp)
            tx, ty = self.frac(self.cells[e.tgt], e.t, e.tp)
            st = EDGE + (f"exitX={sx:g};exitY={sy:g};exitDx=0;exitDy=0;exitPerimeter=0;"
                         f"entryX={tx:g};entryY={ty:g};entryDx=0;entryDy=0;entryPerimeter=0;")
            if e.dashed:
                st += "dashed=1;dashPattern=3 2;"
            if e.arrow == "both":
                st += "startArrow=block;startFill=1;"
            elif e.arrow == "none":
                st += "endArrow=none;"
            if e.lalign != "center":
                st += f"align={e.lalign};"
            st += e.extra
            el = ET.SubElement(root, "mxCell", id=e.id, value=to_html(e.label), style=st, edge="1",
                               parent="1", source=e.src, target=e.tgt)
            geo = ET.SubElement(el, "mxGeometry", x=f"{e.lpos:g}", relative="1", **{"as": "geometry"})
            if e.loff != (0.0, 0.0):
                ET.SubElement(geo, "mxPoint", x=f"{e.loff[0]:g}", y=f"{e.loff[1]:g}", **{"as": "offset"})
            if e.pts:
                arr = ET.SubElement(geo, "Array", **{"as": "points"})
                for px, py in e.pts:
                    ET.SubElement(arr, "mxPoint", x=f"{px:g}", y=f"{py:g}")
        return mxfile

    def _parent_first(self) -> list[Cell]:
        done: list[Cell] = []
        seen: set[str] = set()

        def visit(c: Cell) -> None:
            if c.id in seen:
                return
            if c.parent:
                visit(self.cells[c.parent])
            seen.add(c.id)
            done.append(c)

        for c in self.cells.values():
            visit(c)
        return done

    def write(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tree = ET.ElementTree(self.to_xml())
        ET.indent(tree, space="  ")
        with open(path, "wb") as fh:
            tree.write(fh, encoding="utf-8", xml_declaration=False)
            fh.write(b"\n")

    # -------------------------------------------------- layout lint
    def lint(self) -> list[str]:
        """Warnings: partial overlaps, text that does not fit, labels on top of boxes, out of page."""
        warn: list[str] = []
        cells = list(self.cells.values())

        def inside(a: Cell, b: Cell) -> bool:  # a within b
            return a.x >= b.x - 0.1 and a.y >= b.y - 0.1 and a.x2 <= b.x2 + 0.1 and a.y2 <= b.y2 + 0.1

        def overlap(r1, r2) -> bool:
            x1, y1, w1, h1 = r1
            x2, y2, w2, h2 = r2
            return x1 < x2 + w2 - 0.5 and x2 < x1 + w1 - 0.5 and y1 < y2 + h2 - 0.5 and y2 < y1 + h1 - 0.5

        for c in cells:
            if c.x < -0.1 or c.y < -0.1 or c.x2 > self.width + 0.1 or c.y2 > self.height + 0.1:
                warn.append(f"{c.id}: outside the page {self.width:g}x{self.height:g}")
        for i, a in enumerate(cells):
            for b in cells[i + 1:]:
                skip = ("vline", "hline", "tick", "badge", "obadge")
                if a.kind in skip or b.kind in skip:
                    continue
                ra, rb = (a.x, a.y, a.w, a.h), (b.x, b.y, b.w, b.h)
                if overlap(ra, rb) and not inside(a, b) and not inside(b, a):
                    warn.append(f"overlap: {a.id} / {b.id}")
        for c in cells:
            if not c.label or c.kind in ("vline", "hline"):
                continue
            st = style_dict(c.style())
            sp = float(st.get("spacing", "2"))
            pad_w = 2 * sp + float(st.get("spacingLeft", "0")) + float(st.get("spacingRight", "0"))
            pad_h = 2 * sp + float(st.get("spacingTop", "0")) + float(st.get("spacingBottom", "0"))
            if c.kind in ("ext",):
                avail_w, avail_h = c.w * 0.7, c.h * 0.7
            elif c.kind in ("store", "kpstore"):
                avail_w, avail_h = c.w - pad_w, c.h - 8
            else:
                avail_w, avail_h = c.w - pad_w, c.h - min(pad_h, 1)
            inner_top = 0.0
            if c.kind in CONTAINER_KINDS:
                kids = [k for k in cells if k.parent == c.id]
                if kids:
                    inner_top = min(k.y for k in kids) - c.y
                    avail_h = inner_top
            tw, th = MEASURE.size(c.label, avail_w * 0.97, c.size)
            if tw > avail_w + 0.5:
                warn.append(f"{c.id}: a word is wider than the box ({tw:.0f} > {avail_w:.0f})")
            if th > avail_h + 0.5:
                warn.append(f"{c.id}: text needs {th:.0f}px height, has {avail_h:.0f} (w {avail_w:.0f})")
        leaves = [c for c in cells if c.kind not in CONTAINER_KINDS
                  and c.kind not in ("vline", "hline", "tick", "badge", "obadge")]
        for e in self.edges:
            r = self.label_rect(e)
            if r is None:
                continue
            if r[0] < 0 or r[1] < 0 or r[0] + r[2] > self.width or r[1] + r[3] > self.height:
                warn.append(f"edge {e.id}: label outside the page")
            for c in leaves:
                if overlap(r, (c.x, c.y, c.w, c.h)):
                    warn.append(f"edge {e.id}: label overlaps {c.id}")
            for c in cells:
                if c.kind in CONTAINER_KINDS:
                    rr = (c.x, c.y, c.w, c.h)
                    inner = r[0] >= c.x and r[1] >= c.y and r[0] + r[2] <= c.x2 and r[1] + r[3] <= c.y2
                    if overlap(r, rr) and not inner:
                        # label crosses the container border
                        warn.append(f"edge {e.id}: label crosses the border of {c.id}")
        return warn


# ------------------------------------------------------------------ validation of written files
FORBIDDEN = [r"[A-Za-z]:\\", r"/Users/", r"/home/", r"github\.com", r"gitlab", r"https?://",
             r"@[a-z0-9-]+\.[a-z]"]


def _identity_patterns() -> list[str]:
    """The local git identity (name parts and email), read at run time so that no name is ever
    written into these sources (double-blind)."""
    import subprocess

    pats: list[str] = []
    for key in ("user.name", "user.email"):
        try:
            out = subprocess.run(["git", "config", "--get", key], capture_output=True, text=True,
                                 timeout=10).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            continue
        for part in re.split(r"[\s@]+", out):
            if len(part) >= 4:
                pats.append(re.escape(part))
    return pats


IDENTITY = _identity_patterns()


def identity_errors(path: Path) -> list[str]:
    """Double-blind check of a rendered file, metadata included: no local path, no git identity."""
    text = path.read_bytes().decode("latin-1")
    pats = [r"[A-Za-z]:[\\/]+Users", r"/Users/", r"/home/", *IDENTITY]
    return [f"{path.name}: contains a local path or part of the git identity (double-blind)"
            for pat in pats if re.search(pat, text, re.IGNORECASE)]


def validate_file(path: Path) -> list[str]:
    errs: list[str] = []
    try:
        tree = ET.parse(path)
    except ET.ParseError as exc:
        return [f"{path.name}: XML parse error: {exc}"]
    root = tree.getroot()
    if root.tag != "mxfile":
        errs.append(f"{path.name}: root is {root.tag}, not mxfile")
    diagrams = root.findall("diagram")
    if not diagrams:
        errs.append(f"{path.name}: no <diagram>")
    for d in diagrams:
        model = d.find("mxGraphModel")
        if model is None or (d.text or "").strip():
            errs.append(f"{path.name}: diagram {d.get('name')} is not a plain mxGraphModel (compressed?)")
            continue
        cells = model.findall("./root/mxCell")
        ids = [c.get("id") for c in cells]
        dup = {i for i in ids if ids.count(i) > 1}
        if dup:
            errs.append(f"{path.name}: duplicate ids {sorted(dup)}")
        idset = set(ids)
        for c in cells:
            if c.get("parent") and c.get("parent") not in idset:
                errs.append(f"{path.name}: {c.get('id')}: parent {c.get('parent')} missing")
            if c.get("edge") == "1":
                for end in ("source", "target"):
                    v = c.get(end)
                    if v is None or v not in idset:
                        errs.append(f"{path.name}: edge {c.get('id')}: {end} {v!r} missing")
            if (c.get("vertex") == "1" or c.get("edge") == "1") and c.find("mxGeometry") is None:
                errs.append(f"{path.name}: {c.get('id')}: no geometry")
    text = path.read_text(encoding="utf-8")
    for pat in FORBIDDEN:
        if re.search(pat, text):
            errs.append(f"{path.name}: forbidden pattern {pat!r} (double-blind or local path)")
    for pat in IDENTITY:
        if re.search(pat, text, re.IGNORECASE):
            errs.append(f"{path.name}: contains part of the git identity (double-blind)")
    return errs
