"""Render a Diagram as SVG, and through a headless Chrome or Edge as a vector PDF for the paper.

The .drawio files stay the editable sources; this renderer draws the same model, so the paper's
figure needs no manual export. Text is laid out with the real Times New Roman metrics (Pillow).

- svg(d, embed=True): the SVG carries the draw.io XML in its `content` attribute, so the README
  image opens and edits in draw.io.
- pdf(d, path): one page of the diagram's size, 1 px = 1 pt, fonts embedded.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from html import escape
from pathlib import Path

import dlib

BROWSERS = ("C:/Program Files/Google/Chrome/Application/chrome.exe",
            "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")


def _n(v: float) -> str:
    return f"{v:.2f}".rstrip("0").rstrip(".")


def _paint(st: dict[str, str]) -> str:
    fill, stroke = st.get("fillColor", "none"), st.get("strokeColor", "none")
    out = f'fill="{fill}" stroke="{stroke}"'
    if stroke != "none":
        out += f' stroke-width="{st.get("strokeWidth", "1")}"'
    if st.get("dashed") == "1":
        out += f' stroke-dasharray="{st.get("dashPattern", "3 3")}"'
    return out


def _shape(c: dlib.Cell, st: dict[str, str]) -> str:
    x, y, w, h, paint = c.x, c.y, c.w, c.h, _paint(st)
    shape = st.get("shape", "")
    if "text" in st:
        return ""
    if c.kind in ("vline", "tick"):
        return f'<path d="M{_n(c.cx)} {_n(y)}V{_n(c.y2)}" {paint}/>'
    if c.kind == "hline":
        return f'<path d="M{_n(x)} {_n(c.cy)}H{_n(c.x2)}" {paint}/>'
    if shape == "note":
        return (f'<path d="M{_n(x)} {_n(y)}H{_n(c.x2 - 5)}L{_n(c.x2)} {_n(y + 5)}V{_n(c.y2)}H{_n(x)}Z" '
                f'{paint}/>')
    if shape == "cylinder3":
        r, rx = float(st.get("size", "4")), w / 2
        side = (f"M{_n(x)} {_n(y + r)}A{_n(rx)} {_n(r)} 0 0 1 {_n(c.x2)} {_n(y + r)}V{_n(c.y2 - r)}"
                f"A{_n(rx)} {_n(r)} 0 0 1 {_n(x)} {_n(c.y2 - r)}Z")
        rim = f"M{_n(x)} {_n(y + r)}A{_n(rx)} {_n(r)} 0 0 0 {_n(c.x2)} {_n(y + r)}"
        return f'<path d="{side}" {paint}/><path d="{rim}" {_paint({**st, "fillColor": "none"})}/>'
    if shape in ("ellipse", "cloud"):
        return (f'<ellipse cx="{_n(c.cx)}" cy="{_n(c.cy)}" rx="{_n(w / 2)}" ry="{_n(h / 2)}" {paint}/>')
    r = min(float(st.get("arcSize", "0")) / 2, w / 2, h / 2) if st.get("rounded") == "1" else 0
    return (f'<rect x="{_n(x)}" y="{_n(y)}" width="{_n(w)}" height="{_n(h)}" rx="{_n(r)}" {paint}/>')


def _text(label: str, box: tuple[float, float, float, float], align: str, valign: str, size: float,
          color: str) -> str:
    x, y, w, h = box
    lines = dlib.MEASURE.wrap(label, w + 0.5, size)
    lh = size * 1.2
    total = len(lines) * lh
    ty = {"top": y, "bottom": y + h - total}.get(valign, y + (h - total) / 2)
    out = []
    for ln in lines:
        lw = sum(dlib.MEASURE.width(t, b, i, size) for t, b, i in ln)
        tx = {"left": x, "right": x + w - lw}.get(align, x + (w - lw) / 2)
        spans = ""
        for bold, ital, text in _merge(ln):
            attr = (' font-weight="bold"' if bold else "") + (' font-style="italic"' if ital else "")
            spans += f"<tspan{attr}>{escape(text, quote=False)}</tspan>"
        out.append(f'<text x="{_n(tx)}" y="{_n(ty + lh * 0.5 + size * 0.33)}" font-size="{size:g}" '
                   f'fill="{color}" xml:space="preserve">{spans}</text>')
        ty += lh
    return "".join(out)


def _merge(line: list[tuple[str, bool, bool]]) -> list[tuple[bool, bool, str]]:
    out: list[tuple[bool, bool, str]] = []
    for text, bold, ital in line:
        if out and out[-1][:2] == (bold, ital):
            out[-1] = (bold, ital, out[-1][2] + text)
        else:
            out.append((bold, ital, text))
    return out


def _label_box(c: dlib.Cell, st: dict[str, str]) -> tuple[float, float, float, float]:
    sp = float(st.get("spacing", "2"))
    left, right = float(st.get("spacingLeft", "0")), float(st.get("spacingRight", "0"))
    top = float(st.get("spacingTop", "0"))
    if st.get("shape") == "cloud":
        return c.x + c.w * 0.15, c.y + c.h * 0.15, c.w * 0.7, c.h * 0.7
    if st.get("shape") == "cylinder3":
        cap = 2 * float(st.get("size", "4"))
        return c.x + sp, c.y + cap, c.w - 2 * sp, c.h - cap - 2
    return c.x + sp + left, c.y + sp + top, c.w - 2 * sp - left - right, c.h - 2 * sp - top


def _arrow(a: tuple[float, float], b: tuple[float, float]) -> str:
    """Filled block arrowhead at b, pointing from a to b (segments are horizontal or vertical)."""
    ux = (b[0] > a[0]) - (b[0] < a[0])
    uy = (b[1] > a[1]) - (b[1] < a[1])
    if ux and uy:
        ux, uy = (ux, 0) if abs(b[0] - a[0]) > abs(b[1] - a[1]) else (0, uy)
    ln, wd = 4.5, 2.1
    p, q = (b[0] - ln * ux - wd * uy, b[1] - ln * uy - wd * ux), (
        b[0] - ln * ux + wd * uy, b[1] - ln * uy + wd * ux)
    return (f'<path d="M{_n(b[0])} {_n(b[1])}L{_n(p[0])} {_n(p[1])}L{_n(q[0])} {_n(q[1])}Z" '
            'fill="#000000"/>')


def svg(d: dlib.Diagram, scale: float = 1, embed: bool = False, unit: str = "",
        pad: float = 0) -> str:
    """`pad` is a white margin on every side, so that borders at the edge are not cut in half."""
    w, h = d.width + 2 * pad, d.height + 2 * pad
    attrs = (f'xmlns="http://www.w3.org/2000/svg" width="{_n(w * scale)}{unit}" '
             f'height="{_n(h * scale)}{unit}" viewBox="{_n(-pad)} {_n(-pad)} {_n(w)} {_n(h)}" '
             'font-family="Times New Roman, Liberation Serif, Times, serif"')
    if embed:
        xml = ET.tostring(d.to_xml(), encoding="unicode")
        attrs += f' content="{escape(xml, quote=True)}"'
    parts = [f"<svg {attrs}>", f"<title>{escape(d.name)}</title>",
             f'<rect x="{_n(-pad)}" y="{_n(-pad)}" width="{_n(w)}" height="{_n(h)}" fill="#FFFFFF"/>']
    late = [c for c in d._parent_first() if c.kind in ("badge", "obadge")]
    cells = [c for c in d._parent_first() if c.kind not in ("badge", "obadge")]
    for c in cells:
        parts.append(_shape(c, dlib.style_dict(c.style())))
    for e in d.edges:
        pts = d.path(e)
        path = "M" + "L".join(f"{_n(x)} {_n(y)}" for x, y in pts)
        dash = ' stroke-dasharray="3 2"' if e.dashed else ""
        parts.append(f'<path d="{path}" fill="none" stroke="#000000" stroke-width="0.75"{dash}/>')
        if e.arrow in ("end", "both"):
            parts.append(_arrow(pts[-2], pts[-1]))
        if e.arrow == "both":
            parts.append(_arrow(pts[1], pts[0]))
    parts += [_shape(c, dlib.style_dict(c.style())) for c in late]
    for c in d.cells.values():
        if c.label and c.kind not in ("vline", "hline", "tick"):
            st = dlib.style_dict(c.style())
            parts.append(_text(c.label, _label_box(c, st), st.get("align", "center"),
                               st.get("verticalAlign", "middle"), c.size, st["fontColor"]))
    for e in d.edges:
        rect = d.label_rect(e)
        if rect:
            x, y, w, h = rect
            parts.append(f'<rect x="{_n(x)}" y="{_n(y)}" width="{_n(w)}" height="{_n(h)}" '
                         'fill="#FFFFFF"/>')
            parts.append(_text(e.label, rect, "left" if e.lalign == "left" else "center", "middle",
                               dlib.FONT_SIZE, "#000000"))
    parts.append("</svg>")
    return "\n".join(p for p in parts if p) + "\n"


def browser() -> str:
    named = os.environ.get("KUBEPULSE_BROWSER")
    for cand in ([named] if named else []) + list(BROWSERS):
        if Path(cand).exists():
            return cand
    for name in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge"):
        found = shutil.which(name)
        if found:
            return found
    raise SystemExit("no Chrome or Edge found: set KUBEPULSE_BROWSER, or export from draw.io")


def pdf(d: dlib.Diagram, path: Path) -> None:
    """Print the SVG to a one-page PDF. The only metadata is the diagram's name (double-blind)."""
    pad = 0.75
    size = f"{_n(d.width + 2 * pad)}pt {_n(d.height + 2 * pad)}pt"
    page = (f"<!DOCTYPE html><html><head><meta charset='utf-8'><title>{escape(d.name)}</title><style>"
            f"@page{{size:{size};margin:0}}html,body{{margin:0;padding:0}}svg{{display:block}}</style>"
            f"</head><body>{svg(d, unit='pt', pad=pad)}</body></html>")
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        src, out = Path(tmp) / "figure.html", Path(tmp) / "figure.pdf"
        src.write_text(page, encoding="utf-8")
        subprocess.run([browser(), "--headless=new", "--disable-gpu", "--no-first-run",
                        f"--user-data-dir={Path(tmp) / 'profile'}", "--no-pdf-header-footer",
                        f"--print-to-pdf={out}", src.as_uri()],
                       check=True, capture_output=True, timeout=60)
        data = out.read_bytes()
    if data.count(b"/Type /Page\n") + data.count(b"/Type /Page\r") > 1:
        raise SystemExit(f"{path.name}: the figure spilled onto a second page")
    path.write_bytes(data)
