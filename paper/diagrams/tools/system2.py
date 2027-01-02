"""System diagrams, part 2: incident investigation, remediation chain, scenario runner."""

from __future__ import annotations

from dlib import Diagram
from system import above, fit, left_of, right_of


# ====================================================================== incidents
def incidents() -> Diagram:
    d = Diagram("incident-investigation", 516, 10)
    b, e = d.box, d.edge
    A, B, C, D, E = (0, 86), (98, 84), (194, 122), (328, 104), (444, 72)
    ins = [
        ("in_ev", "step", "**Kubernetes Events** (stored by core)"),
        ("in_st", "step", "**Pod and node status**: waiting and termination reasons, conditions"),
        ("in_ls", "step", "**Agent Leases**: silence"),
        ("in_det", "kp", "**Runtime detections** at or above investigate"),
    ]
    y = 0.0
    ys = {}
    for cid, kind, lab in ins:
        h = fit(lab, A[1])
        b(cid, kind, A[0], y, A[1], h, lab)
        ys[cid] = y + h / 2
        y += h + 8
    top_h = y - 8
    sig = ("**Signals**, every 15 s: one condition on one object (ErrImagePull, CrashLoopBackOff, "
           "OOMKilled, Unschedulable, NodeReadyUnknown, AgentSilent, a detection, ...). A signal opens "
           "an incident after holding for openAfterSeconds; a detection opens one at once")
    b("sig", "kp", B[0], 0, B[1], max(top_h, fit(sig, B[1])), sig)
    wl = ("**workload**: its pods (ReplicaSet to Deployment, Job to CronJob); a node's pod-churn "
          "detection joins the failing workload there")
    nd = "**node**: node signals; pods on a NotReady node roll up here; one node's probe drop is held first"
    cl = "**cluster**: probe drops from two or more nodes (NetworkProbeDrop)"
    wi = C[1] - 12
    hw, hn, hc = fit(wl, wi), fit(nd, wi), fit(cl, wi)
    gh = 14 + hw + 5 + hn + 5 + hc + 6
    b("grp", "kpgroup", C[0], 0, C[1], gh, "**Grouping** into one entity")
    b("g_wl", "kp", C[0] + 6, 14, wi, hw, wl, parent="grp")
    b("g_nd", "kp", C[0] + 6, 14 + hw + 5, wi, hn, nd, parent="grp")
    b("g_cl", "kp", C[0] + 6, 14 + hw + 5 + hn + 5, wi, hc, cl, parent="grp")
    rules = ("**Fixed cause rules** (first match): image_pull.*, oom, crash_loop, config_error, "
             "unschedulable, probe_failure, node_down.*, node_pressure, network, unknown")
    trig = ("**Likely trigger**: the nearest linked change of a kind the rule accepts, made before "
            "the signal started; for DNS probe drops the DNS components first; restart-only changes "
            "rank after content changes")
    wi2 = D[1] - 12
    hr, ht = fit(rules, wi2), fit(trig, wi2)
    maint = ("**Planned maintenance**: signals that start under a planned cordon (a human tool, or "
             "the watched rollout) tag the incident and lower its severity one level; never suppressed")
    hm = fit(maint, C[1] + 6, kind="notebox")
    jl = "**Change journal**: what changed, when, which tool (from managedFields)"
    hj = fit(jl, A[1] + 30)
    jcy = max(gh + 8 + hm + 12, top_h + 14 + hj / 2)
    jy = jcy - hj / 2
    ch = max(jcy + 14, 14 + hr + 5 + ht + 6)
    b("cause", "kpgroup", D[0], 0, D[1], ch, "**Cause** (no LLM)")
    b("c_rules", "kp", D[0] + 6, 14, wi2, hr, rules, parent="cause")
    b("c_trig", "kp", D[0] + 6, 14 + hr + 5, wi2, ch - 14 - hr - 5 - 6, trig, parent="cause",
      valign="top")
    inc = ("**Incident**: type, likely cause and trigger change, severity, affected pods and nodes, "
           "linked changes; during_rollout when on an upgraded node")
    hi = fit(inc, E[1])
    b("inc", "kp", E[0], 0, E[1], hi, inc)
    llm = ("**Incident analysis** (optional): redacted evidence pack, audited; rollback computed "
           "from the change record, never by the model; advise only")
    hl = fit(llm, E[1])
    b("llm", "kp", E[0], hi + 22, E[1], hl, llm)
    b("in_cj", "kp", A[0], jy, A[1] + 30, hj, jl)
    b("maint", "notebox", C[0] - 6, gh + 8, C[1] + 6, hm, maint)
    d.height = max(jy + hj, gh + 8 + hm, hi + 22 + hl, ch) + 1
    for cid in ("in_ev", "in_st", "in_ls", "in_det"):
        e(f"e_{cid}", cid, "sig", s="r", t="l", sp=ys[cid], tp=ys[cid])
    e("e_sig_grp", "sig", "grp", s="r", t="l", sp=30, tp=30)
    e("e_grp_cause", "grp", "cause", s="r", t="l", sp=30, tp=30)
    e("e_cause_inc", "cause", "inc", s="r", t="l", sp=30, tp=30)
    lab = "linked changes"
    e("e_cj_trig", "in_cj", "c_trig", lab, s="r", t="l", sp=jcy, tp=jcy, lpos=0.55, loff=above(6))
    lab = "on request"
    e("e_inc_llm", "inc", "llm", lab, s="b", t="t", loff=left_of(lab))
    return d


# ====================================================================== remediation chain
def remediation() -> Diagram:
    d = Diagram("remediation-chain", 516, 10)
    b, e = d.box, d.edge
    audit = ("**Audit log**: every provider call (redacted prompt and its hash, response, model, "
             "tokens, cost)")
    b("audit", "kpstore", 300, 0, 216, 30, audit)
    y1 = 44
    row = [
        ("finding", 0, 64, "kp", "**Finding** (F1), from the pre-change analyzer"),
        ("pack", 76, 136, "kp", "**Grounding pack**: F1 finding; K1 KB entry (quotes, remediation "
         "hint); G1..n graph neighbourhood; R1..n release-note passages (BM25)"),
        ("redact", 224, 64, "kp", "**Redaction**: IPs, hostnames, tokens (namespaces, labels "
         "optional)"),
        ("provider", 300, 84, "extbox", "**LLM provider** (OpenAI-compatible; local or hosted)"),
        ("answer", 396, 120, "kp", "**Suggestion** (fixed schema): summary, cause, patch, rollback, "
         "confidence, cited item ids; or \"insufficient context\""),
    ]
    h1 = max(fit(lab, w) for _, x, w, _, lab in row)
    for cid, x, w, kind, lab in row:
        b(cid, kind, x, y1, w, h1, lab)
    y2 = y1 + h1 + 30
    steps = [
        ("v1", "**1 schema** (no delete of another object)"),
        ("v2", "**2 evidence**: every label, field, object and kind is in the pack"),
        ("v3", "**3 kubeconform**"),
        ("v4", "**4 server dry-run**"),
        ("v5", "**5 policy** (Kyverno or conftest)"),
        ("v6", "**6 sandbox**: apply the patch, re-inject the fault, run verify.sh"),
    ]
    sw, gap = 76.0, 9.6
    hs = max(fit(lab, sw) for _, lab in steps)
    gh = 16 + hs + 6
    b("val", "kpgroup", 0, y2, 516, gh,
      "**Validation chain** (decides, not the model), right to left: valid only if every enabled "
      "step passes; failures are shown, never hidden")
    for i, (cid, lab) in enumerate(steps):
        x = 516 - 6 - sw - i * (sw + gap)
        b(cid, "kp", x, y2 + 16, sw, hs, lab, parent="val")
    y3 = y2 + gh + 22
    outl = ("**Advise mode**: shown in the UI and API; or **pull-request mode**: a PR to the GitOps "
            "repository, title, body and commit message redacted")
    ho = fit(outl, 170)
    b("out", "kp", 0, y3, 170, ho, outl)
    never = "**Nothing is applied automatically**: direct apply does not exist in the code."
    note = ("In-cluster, schema and evidence run today and the other steps are reported as skipped; "
            "the E3 and E4 harness runs all six. Incident analyses use the same checks except the "
            "sandbox step.")
    b("never", "text", 186, y3, 330, 12, never)
    hn = fit(note, 330, 0, kind="note")
    b("note", "note", 186, y3 + 14, 330, hn, note)
    d.height = max(y3 + ho, y3 + 14 + hn) + 1
    mid = y1 + h1 / 2
    for a, c in (("finding", "pack"), ("pack", "redact"), ("redact", "provider"), ("provider", "answer")):
        e(f"e_{a}_{c}", a, c, s="r", t="l", sp=mid, tp=mid)
    e("e_audit", "provider", "audit", s="t", t="b", sp=342, tp=342, dashed=True)
    e("e_ans_v1", "answer", "v1", s="b", t="t", sp=472, tp=472)
    for i in range(1, 6):
        e(f"e_v{i}_v{i + 1}", f"v{i}", f"v{i + 1}", s="l", t="r")
    e("e_v6_out", "v6", "out", s="b", t="t", sp=44, tp=44)
    return d


# ====================================================================== the fixing agent
def approved_fix() -> Diagram:
    """One approved fix, left to right, with one lane for each part that acts (ADR-0011). The point of
    the lanes: what reads the model's answer cannot write, and what can write never asks the model."""
    d = Diagram("approved-fix", 516, 170)
    b, e = d.box, d.edge
    lanes = [
        ("operator", 0, "**Operator**\ndecides"),
        ("model", 38, "**Language model**\nno access to the\ncluster"),
        ("core", 76, "**KubePulse core**\ncannot change\nworkloads"),
        ("fixer", 114, "**Fixer**\nthe only part that\ncan change them"),
    ]
    h, top = 36, 3
    for k, (cid, y, label) in enumerate(lanes):
        b("lane_" + cid, "node", 0, y, 516, h, "", extra="strokeColor=none;" + (
            "" if k % 2 == 0 else "fillColor=#FFFFFF;"))
        b("name_" + cid, "text", 3, y, 68, h, label)
    y = {cid: v + top for cid, v, _ in lanes}
    bh = h - 2 * top
    step = "spacing=0;strokeWidth=0.75;"
    blue = step + "fillColor=#DCE8F7;"
    b("list", "kp", 74, y["core"], 76, bh, "**1 List fixes:** up to 6\nexact changes, each\ntried on a copy", extra=step)
    b("pack", "kp", 160, y["core"], 66, bh, "**2 Add evidence,**\nnumbered and\nredacted", extra=step)
    b("pick", "pod", 176, y["model"], 104, bh, "**3 Pick one, or “none”**\nwith a reason and the\nevidence it rests on", extra="spacing=0;")
    b("check", "kp", 238, y["core"], 72, bh, "**4 Check answer;**\nif there is none,\nuse a fixed order", extra=step)
    b("dry", "kp", 250, y["fixer"], 76, bh, "**5 Test run** on the\nAPI server, nothing\nis stored", extra=step)
    b("approve", "extbox", 300, y["operator"], 84, bh, "**6 Approve** one exact\nchange, or decline", extra="spacing=0;")
    b("write", "kp", 340, y["fixer"], 74, bh, "**7 Save old values,**\nthen make the\nchange", extra=step)
    b("watch", "kp", 372, y["core"], 72, bh, "**8 Watch:** did it\nwork? Fixed rules,\nno model", extra=step)
    b("partly", "extbox", 428, y["operator"], 86, bh, "**Partly works:**\nkeep or undo", extra="spacing=0;")
    b("kept", "kp", 466, y["core"], 48, bh, "**Works:**\nkept", extra=blue)
    b("undo", "kp", 432, y["fixer"], 82, bh, "**9 Undo,** also when\ncore stays silent", extra=blue)
    b("api", "k8s", 74, 156, 440, 13, "**Kubernetes API server** and the workloads")

    e("e_read", "api", "list", s="t", t="b", sp=112, tp=112)
    e("e_list_pack", "list", "pack", s="r", t="l")
    e("e_pack_pick", "pack", "pick", s="t", t="b", sp=201, tp=201)
    e("e_pick_check", "pick", "check", s="b", t="t", sp=262, tp=262)
    e("e_check_dry", "check", "dry", s="b", t="t", sp=280, tp=280)
    e("e_dry_approve", "dry", "approve", s="t", t="b", sp=318, tp=318)
    e("e_approve_write", "approve", "write", s="b", t="t", sp=356, tp=356)
    e("e_write_watch", "write", "watch", s="t", t="b", sp=396, tp=396)
    e("e_watch_kept", "watch", "kept", s="r", t="l")
    e("e_watch_partly", "watch", "partly", s="t", t="b", sp=436, tp=436)
    e("e_watch_undo", "watch", "undo", s="b", t="t", sp=438, tp=438)
    e("e_dry_api", "dry", "api", s="b", t="t", sp=288, tp=288)
    e("e_write_api", "write", "api", s="b", t="t", sp=377, tp=377)
    e("e_undo_api", "undo", "api", s="b", t="t", sp=473, tp=473)
    e("e_api_watch", "api", "watch", s="t", t="b", sp=423, tp=423)
    return d


def approved_fix_short() -> Diagram:
    """approved_fix() for the 6-page version: the same nine steps and lanes, with two lines per box."""
    d = Diagram("approved-fix-short", 516, 134)
    b, e = d.box, d.edge
    lanes = [
        ("operator", 0, "**Operator**\ndecides"),
        ("model", 28, "**Language model**\nno cluster access"),
        ("core", 56, "**KubePulse core**\ncannot change apps"),
        ("fixer", 84, "**Fixer**\nalone can change apps"),
    ]
    h, top = 27, 2.5
    for k, (cid, y, label) in enumerate(lanes):
        b("lane_" + cid, "node", 0, y, 516, h, "", extra="strokeColor=none;" + (
            "" if k % 2 == 0 else "fillColor=#FFFFFF;"))
        b("name_" + cid, "text", 2, y, 76, h, label)
    y = {cid: v + top for cid, v, _ in lanes}
    bh = h - 2 * top
    step = "spacing=0;strokeWidth=0.75;"
    blue = step + "fillColor=#DCE8F7;"
    b("list", "kp", 80, y["core"], 92, bh, "**1 List fixes:** up to 6\nexact, tried on a copy", extra=step)
    b("pack", "kp", 182, y["core"], 68, bh, "**2 Add evidence,**\nnumbered, redacted", extra=step)
    b("pick", "pod", 200, y["model"], 92, bh, "**3 Pick one, or “none”,**\nwith a reason", extra="spacing=0;")
    b("check", "kp", 262, y["core"], 84, bh, "**4 Check answer;** if\nnone, use a fixed order", extra=step)
    b("dry", "kp", 288, y["fixer"], 72, bh, "**5 Test run,**\nnothing is stored", extra=step)
    b("approve", "extbox", 312, y["operator"], 88, bh, "**6 Approve** one exact\nchange, or decline",
      extra="spacing=0;")
    b("write", "kp", 366, y["fixer"], 72, bh, "**7 Save old values,**\nmake the change", extra=step)
    b("watch", "kp", 388, y["core"], 78, bh, "**8 Watch:** did it work?\nFixed rules, no model", extra=step)
    b("partly", "extbox", 428, y["operator"], 86, bh, "**Partly works:**\nkeep or undo", extra="spacing=0;")
    b("kept", "kp", 476, y["core"], 38, bh, "**Works:**\nkept", extra=blue)
    b("undo", "kp", 446, y["fixer"], 68, bh, "**9 Undo,** also when\ncore stays silent", extra=blue)
    b("api", "k8s", 80, 121, 434, 12, "**Kubernetes API server** and the workloads")

    e("e_read", "api", "list", s="t", t="b", sp=112, tp=112)
    e("e_list_pack", "list", "pack", s="r", t="l")
    e("e_pack_pick", "pack", "pick", s="t", t="b", sp=222, tp=222)
    e("e_pick_check", "pick", "check", s="b", t="t", sp=277, tp=277)
    e("e_check_dry", "check", "dry", s="b", t="t", sp=304, tp=304)
    e("e_dry_approve", "dry", "approve", s="t", t="b", sp=354, tp=354)
    e("e_approve_write", "approve", "write", s="b", t="t", sp=376, tp=376)
    e("e_write_watch", "write", "watch", s="t", t="b", sp=408, tp=408)
    e("e_watch_kept", "watch", "kept", s="r", t="l")
    e("e_watch_partly", "watch", "partly", s="t", t="b", sp=446, tp=446)
    e("e_watch_undo", "watch", "undo", s="b", t="t", sp=456, tp=456)
    e("e_dry_api", "dry", "api", s="b", t="t", sp=324, tp=324)
    e("e_write_api", "write", "api", s="b", t="t", sp=402, tp=402)
    e("e_undo_api", "undo", "api", s="b", t="t", sp=480, tp=480)
    e("e_api_watch", "api", "watch", s="t", t="b", sp=442, tp=442)
    return d


# ====================================================================== scenario runner
def runner() -> Diagram:
    d = Diagram("scenario-runner", 516, 10)
    b, e = d.box, d.edge
    phases = [
        ("p_setup", "setup, manifest"), ("p_snap", "snapshot-pre"), ("p_an", "analyze (pre-change)"),
        ("p_bv", "baseline verify"), ("p_cpre", "collect (pre)"),
        ("p_inj", "**inject** or control (+ steps.sh)"), ("p_poll", "poll verify.sh until impact"),
        ("p_cpost", "collect (post)"), ("p_rec", "recover (optional)"), ("p_snap2", "snapshot-post"),
        ("p_res", "result"), ("p_clean", "cleanup"),
    ]
    wide = {"p_inj": 50.0, "p_poll": 50.0}
    gap = 4.5
    n = len(phases)
    w = (516 - sum(wide.values()) - gap * (n - 1)) / (n - len(wide))
    h = max(fit(lab, wide.get(cid, w), 4) for cid, lab in phases)
    xs = {}
    x = 0.0
    for cid, lab in phases:
        ww = wide.get(cid, w)
        xs[cid] = round(x, 2)
        b(cid, "greystep" if cid in wide else "step", round(x, 2), 0, round(ww, 2), h, lab)
        x += ww + gap
    for (a, _), (c, _) in zip(phases, phases[1:]):
        e(f"e_{a}_{c}", a, c, s="r", t="l")
    ay = h + 14
    b("ax0", "text", 0, ay - 4, 1, 8, "")
    b("ax1", "text", 488, ay - 5, 28, 10, "~~time~~", align="right")
    e("e_axis", "ax0", "ax1", s="r", t="l", sp=ay, tp=ay)
    ti = xs["p_inj"]
    td = xs["p_poll"] + 10
    tm = xs["p_poll"] + 42
    for cid, x, lab, low in (("t_inj", ti, "T_inject", 0), ("t_det", td, "T_detect", 11),
                             ("t_imp", tm, "T_impact", 0)):
        b(cid, "tick", x - 2, ay - 5, 4, 10 + low, "")
        b(cid + "_l", "ctext", x - 20, ay + 6 + low, 40, 10, f"**{lab}**")
    b("lead_l", "note", tm + 24, ay + 7, 516 - tm - 24, 20,
      "lead time = T_impact − T_detect (positive when KubePulse detects before the impact)")
    ay2 = ay + 34
    docs = [
        ("d_man", 0, 96, "**manifest.json**: git SHA, KB tag, tool versions, image digests, model ids, seed"),
        ("d_ev", 104, 196, "**events.jsonl**: setup_start, setup_done, snapshot_pre, analyze_*, "
         "inject, step_start, step_end, detect (copied from core), impact or no_impact, recover"),
        ("d_more", 308, 100, "also verify.jsonl, snapshot-pre/ and snapshot-post/, findings.json, "
         "detections.jsonl, artifacts/, result.json"),
        ("d_gt", 416, 100, "**ground-truth.json**: the scenario's own checks (expect, status, "
         "required), t_inject, t_detect; result.json embeds it"),
    ]
    hd = max(fit(lab, w2, 6, kind="doc") for _, _, w2, lab in docs)
    for cid, x, w2, lab in docs:
        b(cid, "doc", x, ay2, w2, hd, lab)
    d.height = ay2 + hd + 1
    e("e_man", "p_setup", "d_man", s="b", t="t", sp=round(w / 2, 2), tp=round(w / 2, 2), dashed=True)
    gx = round(xs["p_res"] + w / 2, 2)
    e("e_gt", "p_res", "d_gt", s="b", t="t", sp=gx, tp=gx, dashed=True)
    return d


def build() -> list[Diagram]:
    return [incidents(), remediation(), approved_fix(), approved_fix_short(), runner()]
