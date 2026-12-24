"""Scenario diagrams: one per scenario (scenario_data.py) and the overview figure."""

from __future__ import annotations

from dlib import Diagram
from scenario_data import OVERVIEW, PLANNED, RUN
from system import fit, right_of

GREY = "strokeColor=#808080;fontColor=#595959;"
GREY_DASHED = "dashed=1;dashPattern=3 2;" + GREY


def _cluster(d: Diagram, cid: str, cl: dict, x0: float, y0: float, w: float, counters: dict,
             planned: bool) -> float:
    """Draw one cluster; return its bottom y."""
    inner_x, inner_w = x0 + 6, w - 12
    y = y0 + 14
    per_row = 2 if inner_w >= 200 else 1
    rows: list[list[tuple[str, str]]] = []
    for kind, lab in cl["objects"]:  # notes take a whole row; boxes pair up on wide clusters
        if kind == "note" or not rows or rows[-1][0][0] == "note" or len(rows[-1]) >= per_row:
            rows.append([(kind, lab)])
        else:
            rows[-1].append((kind, lab))
    pending = []
    for row in rows:
        ow = (inner_w - 6 * (len(row) - 1)) / len(row)
        rh = max(fit(lab, ow, 4) for _, lab in row)
        for j, (kind, lab) in enumerate(row):
            oid = f"o{counters['o']}"
            counters["o"] += 1
            k = "note" if kind == "note" else ("planned" if planned else kind)
            pending.append((oid, k, inner_x + j * (ow + 6), y, ow, rh, lab))
        y += rh + 5
    nodes = cl["nodes"]
    n = len(nodes)
    nw = (inner_w - 6 * (n - 1)) / n
    ny = y + 1
    node_cells = []
    nh_max = 0.0
    for j, (name, note, pods) in enumerate(nodes):
        head = f"**{name}**" + (f"\n{note}" if note else "")
        hh = fit(head, nw, 2, kind="node")
        ph = [fit(lab, nw - 8, 4) for _, lab in pods]
        nh = hh + sum(p + 4 for p in ph) + 2
        nh_max = max(nh_max, nh)
        node_cells.append((name, head, hh, pods, ph, inner_x + j * (nw + 6)))
    bottom = ny + nh_max + 6
    style = GREY_DASHED if planned else ""
    d.box(cid, "boundary", x0, y0, w, bottom - y0, f"**{cl['label']}**", extra=style)
    for oid, k, x, yy, ww, hh, lab in pending:
        d.box(oid, k, x, yy, ww, hh, lab, parent=cid)
    for name, head, hh, pods, ph, x in node_cells:
        nid = f"n{counters['n']}"
        counters["n"] += 1
        d.box(nid, "node", x, ny, nw, nh_max, head, parent=cid, extra=style)
        py = ny + hh
        for k, ((kind, lab), h) in enumerate(zip(pods, ph)):
            d.box(f"{nid}p{k}", "planned" if planned else kind, x + 4, py, nw - 8, h, lab, parent=nid)
            py += h + 4
    return bottom


def _badge(d: Diagram, id: str, target: str, letter: str, left: bool = False, shift: float = 0) -> None:
    c = d.cells[target]
    x = c.x - 5 if left else c.x2 - 7 - shift
    d.box(id, "badge" if letter == "F" else "obadge", x, c.y - 4, 10, 10, letter)


def scenario(sd: dict, planned: bool = False) -> Diagram:
    d = Diagram(sd["file"], 516, 10)
    d.box("title", "text", 0, 0, 516, 11, f"**{sd['title']}**")
    hm = fit(sd["meta"], 516, 0, kind="note")
    d.box("meta", "note", 0, 12, 516, hm, sd["meta"])
    y0 = 12 + hm + 6
    counters = {"o": 0, "n": 0}
    clusters = sd["clusters"]
    lw = 300
    cw = (lw - 8 * (len(clusters) - 1)) / len(clusters)
    left_bottom = y0
    for i, cl in enumerate(clusters):
        bottom = _cluster(d, f"c{i}", cl, i * (cw + 8), y0, cw, counters, planned)
        left_bottom = max(left_bottom, bottom)
    if sd.get("external"):  # a system outside the cluster, below it
        lab, edge_label = sd["external"]
        hx = fit(lab, 200, 4, kind="extbox")
        ey = left_bottom + 16
        d.box("ext", "extbox", 0, ey, 200, hx, lab)
        d.edge("e_ext", "c0", "ext", edge_label, s="b", t="t", sp=100, tp=100, dashed=True,
               loff=right_of(edge_label))
        left_bottom = ey + hx
    # chain on the right
    x, w = 312, 204
    y = y0
    chain = [("fault", "greystep"), ("impact", "step"), ("catch", "kp"), ("expected", "notebox")]
    prev = None
    for key, kind in chain:
        h = fit(sd[key], w, extra="spacingLeft=6;")
        k = "planned" if planned else kind
        d.box(f"ch_{key}", k, x, y, w, h, sd[key], align="left", valign="top",
              extra="spacingLeft=6;")
        if prev == "fault":  # only the causal step gets an arrow
            d.edge(f"e_{prev}_{key}", f"ch_{prev}", f"ch_{key}", s="b", t="t")
        prev = key
        y += h + 10
    right_bottom = y - 10
    yb = max(left_bottom, right_bottom) + 8
    if planned:
        h = fit(sd["reason"], 516)
        d.box("reason", "planned", 0, yb, 516, h, f"**{sd['reason']}**")
        d.height = yb + h + 1
        return d
    _badge(d, "b_fault_t", sd["fault_on"], "F")
    _badge(d, "b_fault", "ch_fault", "F", left=True)
    _badge(d, "b_imp_t", sd["impact_on"], "I", shift=13 if sd["impact_on"] == sd["fault_on"] else 0)
    _badge(d, "b_imp", "ch_impact", "I", left=True)
    h = max(fit(sd["equiv"], 254, kind="notebox"), fit(sd["control"], 254, kind="notebox"))
    d.box("equiv", "notebox", 0, yb, 254, h, sd["equiv"])
    d.box("control", "notebox", 262, yb, 254, h, sd["control"])
    d.box("legend", "note", 0, yb + h + 4, 516, 10,
          "F marks where the fault (or control action) is applied; I marks where the impact is "
          "measured. KubePulse components have blue borders.")
    d.height = yb + h + 15
    return d


CELL = "align=left;spacingLeft=3;strokeColor=#BFBFBF;strokeWidth=0.5;"
PLANNED_CELL = "align=left;spacingLeft=3;fillColor=#F2F2F2;strokeColor=#808080;strokeWidth=0.5;" + \
    "dashed=1;dashPattern=3 2;fontColor=#595959;"


def overview() -> Diagram:
    """The paper's scenario figure: a compact table, one row per scenario, grouped by what is
    expected to catch the fault."""
    d = Diagram("scenario-overview", 516, 10)
    cols = [("band", 62), ("id", 20), ("name", 86), ("fault", 222), ("catch", 126)]
    xs, x = {}, 0.0
    for key, w in cols:
        xs[key] = (x, w)
        x += w
    rh = 12.0
    heads = {"band": "**Caught by**", "id": "**ID**", "name": "**Scenario**",
             "fault": "**Fault (injected change)**", "catch": "**Expected to catch it**"}
    for key, (cx, w) in xs.items():
        d.box(f"h_{key}", "step", cx, 0, w, rh, heads[key], align="left",
              extra=CELL + "fillColor=#D9D9D9;")
    y = rh
    for bi, (band, items) in enumerate(OVERVIEW):
        heights = [rh] * len(items)
        if len(items) == 1:  # room for a two-line band name
            heights[0] = 22.0
        bh = sum(heights)
        bx, bw = xs["band"]
        d.box(f"band{bi}", "greystep", bx, y, bw, bh, f"**{band}**", align="left",
              extra=CELL + "strokeColor=#808080;")
        yy = y
        for (sid, name, fault, catch, planned), h in zip(items, heights):
            extra = PLANNED_CELL if planned else CELL
            vals = {"id": f"**{sid}**", "name": name, "fault": fault, "catch": f"~~{catch}~~"}
            for key in ("id", "name", "fault", "catch"):
                cx, w = xs[key]
                kind = "kp" if key == "catch" and not planned else "step"
                ex = extra
                if kind == "kp":
                    ex = CELL + "strokeColor=#1F5FAD;strokeWidth=0.75;rounded=0;"
                d.box(f"{sid}_{key}", kind, cx, yy, w, h, vals[key], align="left", extra=ex)
            yy += h
        y += bh
    d.box("legend", "note", 0, y + 4, 516, 20,
          "The last column is each scenario's ground truth: a check kind (pre-change), a detection "
          "mode (runtime) or an incident type. Grey dashed rows are planned and have not run. S1, S3 "
          "and S6 also expect runtime evidence in Phase 2 (step mode, rollout monitor).")
    d.height = y + 25
    return d


def build() -> list[Diagram]:
    out = [scenario(sd) for sd in RUN]
    out += [scenario(sd, planned=True) for sd in PLANNED]
    out.append(overview())
    return out
