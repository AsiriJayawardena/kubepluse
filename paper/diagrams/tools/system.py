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
    d = Diagram("architecture", 516, 336)
    b = d.box
    b("browser", "extbox", 238, 0, 104, 16, "**Dashboard UI** (browser)")
    b("cluster", "boundary", 0, 28, 444, 292, "**Kubernetes cluster**")

    # ---- core
    b("core", "kpgroup", 6, 42, 340, 112,
      "**kubepulse-core** (Deployment, leader-elected; one active replica)", parent="cluster")
    cols = [14, 126, 238]
    rows = [56, 88, 120]
    cw, ch = 104, 28
    comps = [
        ("informers", 0, 0, "kp", "**Informers + cluster cache**\n(no Secrets)"),
        ("journal", 0, 1, "kp", "**Change journal**\n(what, when, which tool)"),
        ("fstore", 0, 2, "kpstore", "**Findings store**\n(SQLite on a PVC)"),
        ("prechange", 1, 0, "kp", "**Pre-change analyzer**\n(snapshot, graph, KB)"),
        ("detectors", 1, 1, "kp", "**Runtime detectors**\n(baseline, step, cohort)"),
        ("incidents", 1, 2, "kp", "**Incident engine**\n(fixed cause rules)"),
        ("restapi", 2, 0, "kp", "**REST / SSE API**\n(serves the UI bundle)"),
        ("remediation", 2, 1, "kp", "**Remediation engine**\n(advise or pull request)"),
        ("redaction", 2, 2, "kp", "**Redaction layer**"),
    ]
    for cid, ci, ri, kind, label in comps:
        b(cid, kind, cols[ci], rows[ri], cw, ch, label, parent="core")

    # ---- redaction boundary and providers
    b("rb", "vline", 353, 44, 6, 110, "", parent="cluster")
    b("rb_label", "note", 362, 40, 80, 20, "~~redaction boundary~~\n~~(prompts, PR bodies)~~",
      parent="cluster")
    b("llm_local", "pod", 362, 91, 78, 22, "local model server\n(llama.cpp, optional)", parent="cluster")
    b("llm_hosted", "ext", 448, 54, 68, 40, "hosted LLM provider")
    b("git", "ext", 448, 114, 68, 40, "Git host (GitOps repo)")

    # ---- API server and metrics stack
    b("api", "k8s", 6, 176, 286, 30,
      "**Kubernetes API server**\nNodes, Pods, Events, Leases; custom resources UpgradeAssessment,\n"
      "RolloutMonitor, NodeReport, NodeFacts", parent="cluster")
    b("vm", "store", 304, 172, 52, 34, "**Victoria-\nMetrics**", parent="cluster")
    b("ksm", "pod", 372, 176, 68, 26, "kube-state-metrics\n(scraped by VM)", parent="cluster")

    # ---- nodes
    b("node2", "node", 6, 232, 126, 82, "**other nodes**", parent="cluster")
    b("agent2", "kp", 12, 246, 114, 26, "**kubepulse-agent** pod\n(agent, otelcol)", parent="node2")
    b("canary2", "kp", 12, 288, 60, 22, "**canary**", parent="node2")
    b("node1", "node", 140, 232, 300, 82, "**node** (the same on every node)", parent="cluster")
    b("agentpod", "kpgroup", 146, 244, 224, 38, "**kubepulse-agent** (DaemonSet, hostNetwork)",
      parent="node1")
    b("agent", "kp", 152, 256, 60, 22, "**agent**\nprobes, facts", parent="agentpod")
    b("init", "kp", 218, 256, 74, 22, "**store-endpoint**\n(init container)", parent="agentpod")
    b("otelcol", "pod", 300, 256, 64, 22, "**otelcol**\n(WAL on disk)", parent="agentpod")
    b("kubelet", "k8s", 378, 256, 56, 22, "kubelet\n(stats API)", parent="node1")
    b("canary", "kp", 146, 288, 80, 22, "**kubepulse-canary**\n(pod network)", parent="node1")
    b("legend", "text", 0, 324, 516, 10,
      "(1) agent probes remote canary pod IPs over node routing (host network).  "
      "(2) canary to canary over the pod network: pod-to-pod, DNS, large payload.")

    # ---- edges
    e = d.edge
    lab = "REST + SSE"
    e("e_ui", "restapi", "browser", lab, s="t", t="b", sp=290, tp=290, arrow="both", lpos=0.7,
      loff=right_of(lab))
    lab = "informers (watch); CR status"
    e("e_inf", "core", "api", lab, s="b", t="t", sp=60, tp=60, arrow="both", loff=right_of(lab))
    lab = "PromQL (by ClusterIP)"
    e("e_promql", "core", "vm", lab, s="b", t="t", sp=330, tp=330, loff=right_of(lab))
    e("e_rem_red", "remediation", "redaction", s="b", t="t")
    lab = "redacted prompts"
    e("e_hosted", "redaction", "llm_hosted", lab, s="r", t="l", sp=134, tp=74,
      pts=((349, 134), (349, 74)), lpos=0.55, loff=above(6))
    e("e_local", "redaction", "llm_local", s="r", t="l", sp=134, tp=102, pts=((349, 134), (349, 102)))
    lab = "pull request"
    e("e_git", "redaction", "git", lab, s="r", t="l", sp=134, tp=134, lpos=0.3, loff=above(6))
    e("e_ksm", "vm", "ksm", s="r", t="l", sp=189, tp=189)
    lab = "heartbeat Lease, NodeReport,\nNodeFacts (node network)"
    e("e_ctrl", "agent", "api", lab, s="t", t="b", sp=182, tp=182, lpos=0.4, loff=left_of(lab))
    lab = "ClusterIP lookup"
    e("e_init", "init", "api", lab, s="t", t="b", sp=254, tp=254, dashed=True, lpos=0.4,
      loff=right_of(lab))
    lab = "remote write to ClusterIP\n(no DNS; replays after outages)"
    e("e_rw", "otelcol", "vm", lab, s="t", t="b", sp=330, tp=330, lpos=0.4, loff=right_of(lab))
    e("e_kubelet", "otelcol", "kubelet", s="r", t="l")
    lab = "scrape /metrics, PUT /peers (node-local veth)"
    e("e_local_canary", "agent", "canary", lab, s="b", t="t", sp=182, tp=182,
      loff=(_w(lab) / 2 + 48, 11))
    e("e_probe_host", "agent", "canary2", "(1)", s="l", t="r", sp=270, tp=294,
      pts=((136, 270), (136, 294)), lpos=0.55)
    e("e_probe_pod", "canary", "canary2", "(2)", s="l", t="r", sp=305, tp=305, arrow="both",
      lpos=0.2)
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
    return [architecture(), prechange(), runtime()]
