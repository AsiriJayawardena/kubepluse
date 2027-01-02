"""System diagrams: architecture, pre-change analyzer, runtime detection, incidents, remediation,
scenario runner. Coordinates are pixels at 100% export (IEEE: 252 single, 516 double column)."""

from __future__ import annotations

from dlib import MEASURE, Diagram, inner_width


def _w(label: str) -> float:
    return MEASURE.size(label, 10_000)[0]


def right_of(label: str, gap: float = 4) -> tuple[float, float]:
    """Label offset that puts the label just right of a vertical edge."""
    return (_w(label) / 2 + gap, 0)


def left_of(label: str, gap: float = 4) -> tuple[float, float]:
    return (-(_w(label) / 2 + gap), 0)


def above(dy: float = 6) -> tuple[float, float]:
    return (0, -dy)


def fit(label: str, w: float, pad: float = 6, kind: str = "step", extra: str = "") -> float:
    """Height a box of this kind and width w needs for its label (rounded up to an even pixel)."""
    h = MEASURE.size(label, inner_width(kind, w, extra) * 0.97)[1] + pad
    return float(int(h + 1.999) // 2 * 2)


# ====================================================================== architecture
def architecture() -> Diagram:
    """Top to bottom: collect (nodes, API server, metrics store), analyse (one column per question),
    decide and fix (the operator, the fixer). The language model is inside the cluster boundary,
    because running it there is a main point of the paper. Every arrow follows the data. Plain words
    on purpose: the paper's table of abbreviations explains what is left."""
    d = Diagram("architecture", 516, 319)
    b, e = d.box, d.edge
    b("cluster", "boundary", 0, 0, 516, 292, "**Kubernetes cluster**")

    # ---- collect: nodes
    b("node1", "node", 6, 13, 298, 59, "**Every node**", parent="cluster")
    b("agentpod", "kpgroup", 11, 24, 209, 38, "**Agent pod** (host network)", parent="node1")
    b("collector", "pod", 15, 35, 99, 23, "**Metrics collector**\nOpenTelemetry, disk queue",
      parent="agentpod")
    b("agent", "kp", 127, 35, 89, 23, "**Agent**\nheartbeat, node facts", parent="agentpod")
    b("canary", "kp", 234, 35, 64, 23, "**Canary**\n(pod network)", parent="node1")
    b("node2", "node", 412, 13, 98, 59, "**Other nodes**", parent="cluster")
    b("canary2", "kp", 430, 35, 64, 23, "**Canary**\n(pod network)", parent="node2")

    # ---- collect: API server and metrics store; the fixer beside the API server, all it talks to
    b("ksm", "pod", 6, 92, 66, 28, "**Object metrics**\nkube-state-metrics", parent="cluster")
    b("store", "store", 82, 92, 114, 28, "**Metrics store**\nVictoriaMetrics or Prometheus",
      parent="cluster")
    b("api", "k8s", 204, 92, 184, 28,
      "**Kubernetes API server**\nobjects, events, node reports, fixes", parent="cluster")
    b("fixer", "kp", 412, 91, 98, 30, "**Fixer** (off by default)\nmakes one approved fix,\nor undoes it",
      parent="cluster", extra="spacing=0;")

    # ---- analyse: core
    b("core", "kpgroup", 6, 134, 428, 154, "**KubePulse core** (one active replica; cannot change "
      "workloads)", parent="cluster")
    b("live", "kp", 11, 145, 418, 14,
      "**Live view:** objects (never Secrets); change journal (what, when, which tool); metrics in "
      "60 s windows", parent="core")
    columns = [
        ("before", 11, "**Before:** what will break?", [
            ("graph", "**Context graph**\nobjects and their links"),
            ("kb", "**Knowledge base (KB)**\nchanges tried on a copy"),
            ("findings", "**Findings**\nobjects that would break")]),
        ("during", 115, "**During:** is it failing?", [
            ("rollout", "**Rollout state**\nupgraded, pending nodes"),
            ("detectors", "**Detectors**\nbaseline, step, cohort"),
            ("rec", "**Recommendation**\ncontinue, investigate, pause")]),
        ("after", 219, "**After:** what happened?", [
            ("signals", "**Signals**\npods, events, detections"),
            ("rules", "**Fixed rules**\ntype, cause, likely trigger"),
            ("incident", "**Incident**\none for each failure")]),
        ("fix", 333, "**Fix:** what could help?", [
            ("options", "**Possible fixes**\ncomputed by code"),
            ("pack", "**Evidence pack**\nnumbered and redacted"),
            ("answer", "**Suggested fix**\nanswer checked by code")]),
    ]
    cw, top, bh, gap = 96, 168, 22, 8
    for gid, x, title, boxes in columns:
        b(gid, "kpgroup", x, top, cw, 97, title, parent="core", extra="fillColor=#FFFFFF;spacingLeft=1;")
        for k, (cid, label) in enumerate(boxes):
            fill = "fillColor=#DCE8F7;" if k == 2 else ""
            b(cid, "kp", x + 1.5, top + 12 + k * (bh + gap), cw - 3, bh, label, parent=gid,
              extra="spacing=0;strokeWidth=0.75;" + fill)
    b("results", "kp", 11, 272, 418, 13,
      "**Results store and API:** findings, recommendations, incidents, fixes. "
      "Nothing changes without approval", parent="core")
    b("llm", "pod", 446, 196, 64, 72, "**Language model**\npicks a fix, or says that none fits\n"
      "(llama.cpp on CPUs; or hosted)", parent="cluster", extra="spacing=1;")

    # ---- decide: outside the cluster, below core
    b("ui", "extbox", 219, 297, 96, 21, "**Operator** (dashboard)\napproves or declines")
    b("git", "extbox", 333, 297, 96, 21, "**Git host**\nor a pull request")

    # ---- key, in the free corner below the cluster
    for cid, kind, x, y, text, extra in (
        ("k1", "kp", 1, 298, "KubePulse", ""),
        ("k2", "kp", 58, 298, "its results", "strokeWidth=0.75;fillColor=#DCE8F7;"),
        ("k3", "k8s", 114, 298, "Kubernetes", ""),
        ("k4", "pod", 1, 309, "reused tool", ""),
        ("k5", "extbox", 58, 309, "external", ""),
    ):
        b(cid, kind, x, y, 12, 8, "", extra=extra)
        b(cid + "t", "text", x + 15, y - 1, _w(text) + 2, 10, text)
    b("k6t", "text", 114, 308, 90, 10, "Arrows: data flow")

    # ---- edges: collect
    e("e_canary_agent", "canary", "agent", s="l", t="r", sp=46, tp=46)
    e("e_agent_coll", "agent", "collector", s="l", t="r", sp=46, tp=46)
    e("e_probe_pod", "canary", "canary2", "test calls over the pod network", s="r", t="l", sp=46, tp=46,
      arrow="both", lpos=-0.09)
    e("e_probe_host", "agent", "canary2", "test calls over node routes", s="b", t="b", sp=213, tp=462,
      pts=((213, 67), (462, 67)), lpos=0.12)
    lab = "metrics (data channel)"
    e("e_metrics", "collector", "store", lab, s="b", t="t", sp=96, tp=96, lpos=0.42, loff=right_of(lab))
    lab = "heartbeat, facts, probe results (control channel)"
    e("e_control", "agent", "api", lab, s="b", t="t", sp=208, tp=208, lpos=0.42, loff=right_of(lab))
    e("e_ksm", "ksm", "store", s="r", t="l", sp=108, tp=108)
    e("e_fixer", "fixer", "api", s="l", t="r", sp=106, tp=106, arrow="both")
    lab = "queries"
    e("e_query", "store", "core", lab, s="b", t="t", sp=137, tp=137, loff=right_of(lab))
    lab = "live updates; status and planned fixes written back"
    e("e_watch", "api", "core", lab, s="b", t="t", sp=230, tp=230, arrow="both", loff=right_of(lab))
    # ---- edges: analyse
    for gid, x in (("before", 59), ("during", 163), ("after", 267), ("fix", 381)):
        e(f"e_live_{gid}", "live", gid, s="b", t="t", sp=x, tp=x)
    for x, ids in ((59, ("graph", "kb", "findings")), (163, ("rollout", "detectors", "rec")),
                   (267, ("signals", "rules", "incident")), (381, ("options", "pack"))):
        for one, two in zip(ids, ids[1:]):
            e(f"e_{one}_{two}", one, two, s="b", t="t", sp=x, tp=x)
    e("e_det_sig", "detectors", "signals", s="r", t="l", sp=221, tp=191)
    for cid, x in (("before", 59), ("during", 163), ("after", 267), ("fix", 381)):
        e(f"e_{cid}_results", cid, "results", s="b", t="t", sp=x, tp=x)
    e("e_results_options", "results", "options", s="t", t="l", sp=324, tp=191, pts=((324, 191),))
    e("e_pack_llm", "pack", "llm", s="r", t="l", sp=221, tp=221)
    e("e_llm_answer", "llm", "answer", s="l", t="r", sp=251, tp=251)
    # ---- edges: decide
    e("e_results_ui", "results", "ui", s="b", t="t", sp=267, tp=267, arrow="both")
    e("e_results_git", "results", "git", s="b", t="t", sp=381, tp=381)
    return d


# ====================================================================== architecture, 6-page version
def architecture_short() -> Diagram:
    """The architecture for the 6-page version: the same parts and arrows as architecture(), a quarter
    lower. The agent pod has no frame of its own, and each question has two boxes instead of three."""
    d = Diagram("architecture-short", 516, 236)
    b, e = d.box, d.edge
    b("cluster", "boundary", 0, 0, 516, 210, "**Kubernetes cluster**")

    # ---- collect
    b("node1", "node", 6, 11, 298, 39, "**Every node**", parent="cluster")
    b("collector", "pod", 11, 22, 103, 22, "**Metrics collector**\nOpenTelemetry, disk queue", parent="node1",
      extra="spacing=0;")
    b("agent", "kp", 127, 22, 94, 22, "**Agent** (host network)\nheartbeat, node facts", parent="node1",
      extra="spacing=0;")
    b("canary", "kp", 234, 22, 64, 22, "**Canary**\n(pod network)", parent="node1", extra="spacing=0;")
    b("node2", "node", 412, 11, 98, 39, "**Other nodes**", parent="cluster")
    b("canary2", "kp", 430, 22, 64, 22, "**Canary**\n(pod network)", parent="node2", extra="spacing=0;")
    b("ksm", "pod", 6, 64, 66, 22, "**Object metrics**\nkube-state-metrics", parent="cluster",
      extra="spacing=0;")
    b("store", "store", 82, 61, 114, 28, "**Metrics store**\nVictoriaMetrics or Prometheus",
      parent="cluster", extra="spacing=0;")
    b("api", "k8s", 204, 64, 184, 22, "**Kubernetes API server**\nobjects, events, node reports, fixes",
      parent="cluster", extra="spacing=0;")
    b("fixer", "kp", 412, 64, 98, 22, "**Fixer** (off by default)\nmakes or undoes one fix",
      parent="cluster", extra="spacing=0;")

    # ---- analyse
    b("core", "kpgroup", 6, 100, 428, 107, "**KubePulse core** (one active replica; cannot change "
      "workloads)", parent="cluster")
    b("live", "kp", 11, 110, 418, 12,
      "**Live view:** objects (never Secrets); change journal (what, when, which tool); metrics in "
      "60 s windows", parent="core", extra="spacing=0;")
    columns = [
        ("before", 11, "**Before:** what will break?", [
            ("graph", "**Graph and KB**\nchanges tried on a copy"),
            ("findings", "**Findings**\nobjects that would break")]),
        ("during", 115, "**During:** is it failing?", [
            ("detectors", "**Detectors**\nbaseline, step, cohort"),
            ("rec", "**Recommendation**\ncontinue, investigate, pause")]),
        ("after", 219, "**After:** what happened?", [
            ("signals", "**Signals and fixed rules**\ntype, cause, likely trigger"),
            ("incident", "**Incident**\none for each failure")]),
        ("fix", 333, "**Fix:** what could help?", [
            ("options", "**Possible fixes, evidence**\ncomputed by code"),
            ("answer", "**Suggested fix**\nanswer checked by code")]),
    ]
    cw, top, bh, gap = 96, 128, 21, 7
    for gid, x, title, boxes in columns:
        b(gid, "kpgroup", x, top, cw, 62, title, parent="core", extra="fillColor=#FFFFFF;spacingLeft=1;")
        for k, (cid, label) in enumerate(boxes):
            fill = "fillColor=#DCE8F7;" if k == 1 else ""
            b(cid, "kp", x + 1.5, top + 11 + k * (bh + gap), cw - 3, bh, label, parent=gid,
              extra="spacing=0;strokeWidth=0.75;" + fill)
    b("results", "kp", 11, 194, 418, 10,
      "**Results store and API:** findings, recommendations, incidents, fixes. "
      "Nothing changes without approval", parent="core", extra="spacing=0;")
    b("llm", "pod", 446, 128, 64, 62, "**Language model**\npicks a fix, or says\nthat none fits\n"
      "(llama.cpp on\nCPUs; or hosted)", parent="cluster", extra="spacing=0;")

    # ---- decide
    b("ui", "extbox", 219, 216, 96, 20, "**Operator** (dashboard)\napproves or declines", extra="spacing=0;")
    b("git", "extbox", 333, 216, 96, 20, "**Git host**\nor a pull request", extra="spacing=0;")
    for cid, kind, x, y, text, extra in (
        ("k1", "kp", 1, 216, "KubePulse", ""),
        ("k2", "kp", 58, 216, "its results", "strokeWidth=0.75;fillColor=#DCE8F7;"),
        ("k3", "k8s", 114, 216, "Kubernetes", ""),
        ("k4", "pod", 1, 227, "reused tool", ""),
        ("k5", "extbox", 58, 227, "external", ""),
    ):
        b(cid, kind, x, y, 12, 8, "", extra=extra)
        b(cid + "t", "text", x + 15, y - 1, _w(text) + 2, 10, text)
    b("k6t", "text", 114, 226, 90, 10, "Arrows: data flow")

    # ---- edges
    e("e_canary_agent", "canary", "agent", s="l", t="r", sp=33, tp=33)
    e("e_agent_coll", "agent", "collector", s="l", t="r", sp=33, tp=33)
    e("e_probe_pod", "canary", "canary2", "test calls over the pod network", s="r", t="l", sp=30, tp=30,
      arrow="both", lpos=-0.09)
    e("e_probe_host", "agent", "canary2", "test calls over node routes", s="b", t="b", sp=213, tp=462,
      pts=((213, 47), (462, 47)), lpos=0.14)
    lab = "metrics (data channel)"
    e("e_metrics", "collector", "store", lab, s="b", t="t", sp=96, tp=96, lpos=0.4, loff=right_of(lab))
    lab = "heartbeat, facts, probe results (control channel)"
    e("e_control", "agent", "api", lab, s="b", t="t", sp=208, tp=208, lpos=0.3, loff=right_of(lab))
    e("e_ksm", "ksm", "store", s="r", t="l", sp=75, tp=75)
    e("e_fixer", "fixer", "api", s="l", t="r", sp=75, tp=75, arrow="both")
    lab = "queries"
    e("e_query", "store", "core", lab, s="b", t="t", sp=137, tp=137, loff=right_of(lab))
    lab = "live updates; status and planned fixes written back"
    e("e_watch", "api", "core", lab, s="b", t="t", sp=230, tp=230, arrow="both", loff=right_of(lab))
    for gid, x, one, two in (("before", 59, "graph", "findings"), ("during", 163, "detectors", "rec"),
                             ("after", 267, "signals", "incident"), ("fix", 381, "", "")):
        e(f"e_live_{gid}", "live", gid, s="b", t="t", sp=x, tp=x)
        if one:
            e(f"e_{one}_{two}", one, two, s="b", t="t", sp=x, tp=x)
        e(f"e_{gid}_results", gid, "results", s="b", t="t", sp=x, tp=x)
    e("e_det_sig", "detectors", "signals", s="r", t="l", sp=149, tp=149)
    e("e_results_options", "results", "options", s="t", t="l", sp=324, tp=149, pts=((324, 149),))
    e("e_options_llm", "options", "llm", s="r", t="l", sp=149, tp=149)
    e("e_llm_answer", "llm", "answer", s="l", t="r", sp=177, tp=177)
    e("e_results_ui", "results", "ui", s="b", t="t", sp=267, tp=267, arrow="both")
    e("e_results_git", "results", "git", s="b", t="t", sp=381, tp=381)
    return d


# ====================================================================== pre-change analyzer
def prechange() -> Diagram:
    d = Diagram("prechange-analyzer", 516, 10)
    b, e = d.box, d.edge
    xs = [(0, 92), (102, 108), (220, 124), (354, 82), (446, 70)]
    labels = [
        ("snap", "kp", "**Snapshot**\nkubepulse-snapshot/v1: reduced objects (no Secrets) and node "
         "facts, from core's informer cache, kubectl, rendered manifests or KB fixtures"),
        ("graph", "kp", "**Context graph**\nvertices: objects and Nodes; edges: selects, "
         "schedulable_on, owns, runs_on, backs, intercepts; label-key index; CRD adapters: Calico, "
         "Cilium, MetalLB, plus core workloads"),
        ("cf", "kp", "**Counterfactual evaluation** at the target version\nbuild the predicted state "
         "(remove a label, add a taint, apply a node requirement, drain each node in turn) and "
         "re-evaluate each relation; a finding only when the relation changes or a predicate holds"),
        ("find", "kp", "**Findings**\nkubepulse-finding/v1: KB id, object, field, evidence (before "
         "and after), severity, confidence, primary sources"),
        ("out", "kp", "**Outputs**\nUpgradeAssessment status, REST API, CLI kubepulse analyze "
         "(JSON or Markdown)"),
    ]
    h1 = max(fit(lab, w) for (x, w), (_, _, lab) in zip(xs, labels))
    for (x, w), (cid, kind, lab) in zip(xs, labels):
        b(cid, kind, x, 0, w, h1, lab, valign="top")
    y2 = h1 + 26
    kb = ("**Knowledge base**: 213 entries frozen as kb-v1 (Kubernetes 1.24 to 1.38, add-on "
          "compatibility, readiness rules); declarative YAML, each with a primary source and a "
          "verbatim quote. Version filter: current < version ≤ target (default), target ≥ version, "
          "or any upgrade (readiness rules)\n**12 typed check kinds**: selector_depends_on_label, "
          "toleration_missing_for_taint, api_removed, field_removed, default_changed, flag_removed, "
          "node_requirement, config_value, component_version, pdb_blocks_drain, "
          "webhook_blocks_on_failure, manual (never fires; counted in coverage)")
    ex = ("~~Example (S1).~~ The Calico BGPPeer peerSelector has(node-role.kubernetes.io/master) "
          "selects the control-plane node. kubeadm 1.24 removes that label, the selection becomes "
          "empty, and the adapter is network control plane: severity critical.")
    ver = "**Versions**\ncurrent (from the snapshot) and target"
    h2 = max(fit(kb, 242, extra="spacingLeft=4;"), fit(ex, 152, kind="notebox"), fit(ver, 92))
    hv = fit(ver, 92) + 4
    b("ver", "step", 0, y2 + (h2 - hv) / 2, 92, hv, ver)
    b("kb", "kp", 102, y2, 242, h2, kb, valign="top", align="left", extra="spacingLeft=4;")
    b("ex", "notebox", 364, y2, 152, h2, ex)
    foot = ("The analyzer is a pure function of the snapshot (it never reads the cluster), so the same "
            "snapshot and KB always give the same findings.")
    b("foot", "note", 0, y2 + h2 + 6, 516, 10, foot)
    d.height = y2 + h2 + 18
    mid = h1 / 2
    for a, c in (("snap", "graph"), ("graph", "cf"), ("cf", "find"), ("find", "out")):
        e(f"e_{a}_{c}", a, c, s="r", t="l", sp=mid, tp=mid)
    e("e_ver_kb", "ver", "kb", s="r", t="l")
    lab = "applicable entries"
    e("e_kb_cf", "kb", "cf", lab, s="t", t="b", sp=282, tp=282, loff=right_of(lab))
    return d


# ====================================================================== runtime detection
def runtime() -> Diagram:
    d = Diagram("runtime-detection", 516, 10)
    b, e = d.box, d.edge
    A, B, C, D = (0, 96), (110, 126), (252, 136), (402, 114)
    ctx = ("**Rollout context**, from core's node history (kubelet versions, cordons, Ready, "
           "NodeReport upgrade windows, static-pod images) and an optional RolloutMonitor. "
           "**Steps** per node: cp_upgrade, node_cordon, node_drain, node_upgrade, node_uncordon, "
           "node_replace. **Cohorts**: upgraded and pending, by kubelet version or a RolloutMonitor "
           "node-label selector.")
    hc = fit(ctx, 516 - B[0])
    b("ctx", "kp", B[0], 0, 516 - B[0], hc, ctx)
    y0 = hc + 18
    coll = ("**Collected series**: canary and agent probes, kubelet stats (otelcol remote write), "
            "kube-state-metrics (scraped)")
    b("coll", "step", A[0], 0, A[1], fit(coll, A[1]), coll)
    feat = ("**Feature extraction**: PromQL per feature and entity (node, workload, cluster) in 60 s "
            "windows; observed values only; windows missed during a store outage are scored late")
    hf = fit(feat, B[1])
    b("feat", "kp", B[0], y0, B[1], hf, feat)
    mask = ("**Masking** before any detector: pod-churn features while any node is cordoned or in an "
            "upgrade window; node_ready and agent_silent inside a node's own upgrade step")
    hm = fit(mask, B[1])
    ym = y0 + hf + 14
    b("mask", "kp", B[0], ym, B[1], hm, mask)
    b("store", "store", A[0] + 10, y0 + 2, A[1] - 20, 40, "**Metrics store**\nVictoriaMetrics or Prometheus")
    nr = ("**NodeReport** via the API server: fallback for the probe ratios when the store has no "
          "sample")
    hn = fit(nr, A[1])
    b("nr", "greystep", A[0], ym, A[1], hn, nr)
    # detectors group
    step = "**Step mode** (mean-shift): robust z-score of the cluster series after each step start"
    coh = "**Cohort mode** (did): difference-in-differences, upgraded vs pending nodes; names the node"
    base = ("**Baseline mode** (always on): rules, Holt-Winters, Isolation Forest; optional Chronos "
            "and Toto")
    w_in = C[1] - 12
    hs, hco, hb = fit(step, w_in), fit(coh, w_in), fit(base, w_in)
    gh = max(14 + hs + 5 + hco + 5 + hb + 6, ym + hm - y0)
    b("modes", "kpgroup", C[0], y0, C[1], gh, "**Detectors**, every window")
    yy = y0 + 14
    b("step", "kp", C[0] + 6, yy, w_in, hs, step, parent="modes")
    yy += hs + 5
    b("cohort", "kp", C[0] + 6, yy, w_in, hco, coh, parent="modes")
    yy += hco + 5
    b("base", "kp", C[0] + 6, yy, w_in, hb, base, parent="modes")
    attr = ("**Attribution**: only tied detections count: step and cohort detections, and baseline "
            "detections on a node in or just after its own upgrade step. Others are still reported "
            "(incidents use them).")
    ha = fit(attr, D[1])
    b("attr", "kp", D[0], y0, D[1], ha, attr)
    risk = "**Window risk**: maximum over tied detections of mode weight × detector risk"
    hr = fit(risk, D[1])
    b("risk", "kp", D[0], y0 + ha + 12, D[1], hr, risk)
    rec = "**Recommendation**: continue, investigate or pause, with hysteresis"
    hrec = fit(rec, D[1])
    yrec = y0 + ha + 12 + hr + 12
    b("rec", "kp", D[0], yrec, D[1], hrec, rec)
    out = "RolloutMonitor status (advisory; never pauses anything)"
    hout = fit(out, D[1])
    b("out", "greystep", D[0], yrec + hrec + 12, D[1], hout, out)
    d.height = max(yrec + hrec + 12 + hout, y0 + gh, ym + hm) + 1
    # edges
    e("e_coll_store", "coll", "store", s="b", t="t")
    e("e_store_feat", "store", "feat", s="r", t="l", sp=y0 + 22, tp=y0 + 22)
    e("e_nr_feat", "nr", "feat", s="r", t="l", sp=ym + 12, tp=y0 + hf - 10,
      pts=((103, ym + 12), (103, y0 + hf - 10)), dashed=True)
    e("e_feat_mask", "feat", "mask", s="b", t="t")
    ymid = ym + hm / 2 + 8
    e("e_mask_modes", "mask", "modes", s="r", t="l", sp=ymid, tp=ymid)
    e("e_ctx_mask", "ctx", "mask", s="b", t="r", sp=244, tp=ym + 10, pts=((244, ym + 10),))
    lab = "steps, cohorts"
    e("e_ctx_modes", "ctx", "modes", lab, s="b", t="t", sp=320, tp=320, loff=right_of(lab))
    e("e_ctx_attr", "ctx", "attr", s="b", t="t", sp=459, tp=459)
    e("e_modes_attr", "modes", "attr", s="r", t="l", sp=y0 + 30, tp=y0 + 30)
    e("e_attr_risk", "attr", "risk", s="b", t="t")
    e("e_risk_rec", "risk", "rec", s="b", t="t")
    e("e_rec_out", "rec", "out", s="b", t="t")
    return d


def build() -> list[Diagram]:
    return [architecture(), architecture_short(), prechange(), runtime()]
