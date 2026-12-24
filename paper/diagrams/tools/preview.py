"""Rough PNG preview of a Diagram (needs Pillow). For checking layout only; draw.io is the
reference renderer. Usage: python build.py --preview DIR"""

from __future__ import annotations

import math
import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

import dlib

S = 3  # pixels per diagram pixel


def _font(bold: bool, ital: bool, size: float):
    name = {(False, False): "times.ttf", (True, False): "timesbd.ttf",
            (False, True): "timesi.ttf", (True, True): "timesbi.ttf"}[(bold, ital)]
    return ImageFont.truetype(str(Path("C:/Windows/Fonts") / name), int(size * S))


def _style(c: dlib.Cell) -> dict[str, str]:
    out = {}
    for part in c.style().split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k] = v
    return out


def _dash_line(d: ImageDraw.ImageDraw, a, b, fill, width, dash=(4, 2)):
    (x1, y1), (x2, y2) = a, b
    length = math.hypot(x2 - x1, y2 - y1)
    if length == 0:
        return
    on, off = dash[0] * S, dash[1] * S
    pos = 0.0
    while pos < length:
        e = min(pos + on, length)
        d.line([(x1 + (x2 - x1) * pos / length, y1 + (y2 - y1) * pos / length),
                (x1 + (x2 - x1) * e / length, y1 + (y2 - y1) * e / length)], fill=fill, width=width)
        pos = e + off


def _rect(d, c: dlib.Cell, st: dict[str, str]):
    x1, y1, x2, y2 = c.x * S, c.y * S, c.x2 * S, c.y2 * S
    fill = None if st.get("fillColor", "none") == "none" else st.get("fillColor")
    stroke = None if st.get("strokeColor", "none") == "none" else st.get("strokeColor")
    width = max(1, round(float(st.get("strokeWidth", "1")) * S))
    r = float(st.get("arcSize", "0")) * S if st.get("rounded") == "1" else 0
    dashed = st.get("dashed") == "1"
    shape = st.get("shape", "")
    if c.kind in ("vline",):
        _dash_line(d, ((c.cx) * S, y1), ((c.cx) * S, y2), stroke, width)
        return
    if c.kind in ("tick",):
        d.line([(c.cx * S, y1), (c.cx * S, y2)], fill=stroke, width=width)
        return
    if shape == "note":
        d.polygon([(x1, y1), (x2 - 5 * S, y1), (x2, y1 + 5 * S), (x2, y2), (x1, y2)], fill=fill,
                  outline=stroke, width=width)
        return
    if c.kind in ("hline",):
        d.line([(x1, c.cy * S), (x2, c.cy * S)], fill=stroke, width=width)
        return
    if shape == "cylinder3":
        ry = 4 * S
        d.rectangle([x1, y1 + ry / 2, x2, y2 - ry / 2], fill=fill)
        d.ellipse([x1, y2 - ry, x2, y2], fill=fill, outline=stroke, width=width)
        d.rectangle([x1 + width, y1 + ry / 2, x2 - width, y2 - ry / 2], fill=fill)
        d.line([(x1, y1 + ry / 2), (x1, y2 - ry / 2)], fill=stroke, width=width)
        d.line([(x2, y1 + ry / 2), (x2, y2 - ry / 2)], fill=stroke, width=width)
        d.ellipse([x1, y1, x2, y1 + ry], fill=fill, outline=stroke, width=width)
        return
    if shape == "cloud" or st.get("ellipse") is not None or c.kind in ("badge", "obadge", "ext"):
        d.ellipse([x1, y1, x2, y2], fill=fill, outline=stroke, width=width)
        return
    if not dashed:
        d.rounded_rectangle([x1, y1, x2, y2], radius=r, fill=fill, outline=stroke, width=width)
        return
    if fill:
        d.rounded_rectangle([x1, y1, x2, y2], radius=r, fill=fill)
    if stroke:
        for a, b in (((x1 + r, y1), (x2 - r, y1)), ((x2, y1 + r), (x2, y2 - r)),
                     ((x2 - r, y2), (x1 + r, y2)), ((x1, y2 - r), (x1, y1 + r))):
            _dash_line(d, a, b, stroke, width)
        if r:
            for bx, by, start in ((x1, y1, 180), (x2 - 2 * r, y1, 270), (x2 - 2 * r, y2 - 2 * r, 0),
                                  (x1, y2 - 2 * r, 90)):
                d.arc([bx, by, bx + 2 * r, by + 2 * r], start, start + 90, fill=stroke, width=width)


def _text(d, label: str, box, st: dict[str, str], size: float, color: str):
    x, y, w, h = box
    lines = dlib.MEASURE.wrap(label, w, size)
    lh = size * 1.2
    total = len(lines) * lh
    valign = st.get("verticalAlign", "middle")
    align = st.get("align", "center")
    ty = y if valign == "top" else (y + h - total if valign == "bottom" else y + (h - total) / 2)
    for ln in lines:
        lw = sum(dlib.MEASURE.width(t, b, i, size) for t, b, i in ln)
        tx = x if align == "left" else (x + w - lw if align == "right" else x + (w - lw) / 2)
        for t, b, i in ln:
            f = _font(b, i, size)
            d.text((tx * S, (ty + lh * 0.1) * S), t, font=f, fill=color)
            tx += dlib.MEASURE.width(t, b, i, size)
        ty += lh


def render(diagram: dlib.Diagram, out: Path) -> None:
    img = Image.new("RGB", (int(diagram.width * S) + 1, int(diagram.height * S) + 1), "white")
    d = ImageDraw.Draw(img)
    for c in diagram._parent_first():
        st = _style(c)
        _rect(d, c, st)
    for e in diagram.edges:
        pts = [(x * S, y * S) for x, y in diagram.path(e)]
        width = max(1, round(0.75 * S))
        for a, b in zip(pts, pts[1:]):
            if e.dashed:
                _dash_line(d, a, b, "black", width, (3, 2))
            else:
                d.line([a, b], fill="black", width=width)
        ends = []
        if e.arrow in ("end", "both"):
            ends.append((pts[-2], pts[-1]))
        if e.arrow == "both":
            ends.append((pts[1], pts[0]))
        for a, b in ends:
            ang = math.atan2(b[1] - a[1], b[0] - a[0])
            ln, wd = 4 * S, 2 * S
            p1 = (b[0] - ln * math.cos(ang) + wd * math.sin(ang), b[1] - ln * math.sin(ang) - wd * math.cos(ang))
            p2 = (b[0] - ln * math.cos(ang) - wd * math.sin(ang), b[1] - ln * math.sin(ang) + wd * math.cos(ang))
            d.polygon([b, p1, p2], fill="black")
    # labels last, so they sit on top
    for c in diagram._parent_first():
        if not c.label or c.kind in ("vline", "hline", "tick"):
            continue
        st = _style(c)
        sp = float(st.get("spacing", "2"))
        sl = float(st.get("spacingLeft", "0"))
        stp = float(st.get("spacingTop", "0"))
        box = (c.x + sp + sl, c.y + sp + stp, c.w - 2 * sp - sl, c.h - 2 * sp - stp)
        if st.get("shape") == "cloud":
            box = (c.x + c.w * 0.15, c.y + c.h * 0.15, c.w * 0.7, c.h * 0.7)
        if st.get("shape") == "cylinder3":
            box = (c.x + 2, c.y + 6, c.w - 4, c.h - 8)
        _text(d, c.label, box, st, c.size, st.get("fontColor", "#000000"))
    for e in diagram.edges:
        r = diagram.label_rect(e)
        if r is None:
            continue
        x, y, w, h = r
        d.rectangle([x * S, y * S, (x + w) * S, (y + h) * S], fill="white")
        _text(d, e.label, (x, y, w + 1, h), {"align": "left" if e.lalign == "left" else "center",
                                              "verticalAlign": "middle"}, dlib.FONT_SIZE, "#000000")
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out)


def strip(s: str) -> str:
    return re.sub(r"<[^>]+>", "", s)
