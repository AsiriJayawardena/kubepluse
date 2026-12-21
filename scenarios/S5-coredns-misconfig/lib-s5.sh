# shellcheck shell=bash
# S5 helpers, sourced by the S5 scripts after scenario.env. Sourced, never run: they act on a
# cluster only through the kubectl function their callers pass in (KFN, context-pinned `kc`).

# s5_saved_corefile: where setup.sh keeps the pristine Corefile (per cluster; testbed/down.sh
# removes .cache/kind/<cluster>).
s5_saved_corefile() {
  printf '%s/s5-corefile.orig\n' "$(kp_scn_cache_dir)"
}

# s5_current_corefile KFN OUT: write the live Corefile to OUT, byte for byte.
s5_current_corefile() {
  "$1" -n "$S5_COREDNS_NAMESPACE" get configmap "$S5_COREDNS_CONFIGMAP" -o jsonpath='{.data.Corefile}' >"$2"
}

# s5_pristine FILE: 0 when FILE is an unchanged kubeadm Corefile: the kubernetes plugin serves
# $S5_GOOD_ZONE, and there is no S5 marker and no $S5_BAD_ZONE.
s5_pristine() {
  grep -Eq "^[[:space:]]*kubernetes[[:space:]]+$(printf '%s' "$S5_GOOD_ZONE" | sed 's/\./\\./g')[[:space:]]" "$1" &&
    ! grep -qF "$S5_MARKER" "$1" && ! grep -qF "$S5_BAD_ZONE" "$1"
}

# s5_patch MODE SRC OUT: write a JSON merge patch for the coredns ConfigMap to OUT, built from the
# Corefile SRC. MODE fault: the kubernetes plugin serves $S5_BAD_ZONE; control: a comment line
# above the server block; restore: SRC unchanged. Pure: no cluster access.
s5_patch() {
  kp_py -c '
import json, re, sys
mode, src, out, good, bad, marker, ts = sys.argv[1:8]
with open(src, "r", encoding="utf-8", newline="") as fh:
    text = fh.read()
if mode == "fault":
    new, n = re.subn(r"^(\s*kubernetes\s+)" + re.escape(good) + r"(?=\s)", lambda m: m.group(1) + bad, text, count=1, flags=re.M)
    if n != 1:
        sys.exit("s5_patch: no `kubernetes %s` line in the Corefile" % good)
elif mode == "control":
    new = "# %s control %s\n" % (marker, ts) + text
elif mode == "restore":
    new = text
else:
    sys.exit("s5_patch: unknown mode %s" % mode)
with open(out, "w", encoding="utf-8", newline="\n") as fh:
    json.dump({"data": {"Corefile": new}}, fh)
' "$1" "$(kp_native_path "$2")" "$(kp_native_path "$3")" "$S5_GOOD_ZONE" "$S5_BAD_ZONE" "$S5_MARKER" "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
}

# s5_apply KFN PATCH_FILE: patch the coredns ConfigMap, then restart CoreDNS (no waiting).
s5_apply() {
  "$1" -n "$S5_COREDNS_NAMESPACE" patch configmap "$S5_COREDNS_CONFIGMAP" --type merge --patch-file "$(kp_native_path "$2")" &&
    "$1" -n "$S5_COREDNS_NAMESPACE" rollout restart "deployment/$S5_COREDNS_DEPLOYMENT"
}

# s5_restore KFN TMP_DIR TIMEOUT_S: when the live Corefile differs from the saved one, put the saved
# one back, restart CoreDNS and wait for the rollout. 0 when the live Corefile equals the saved one.
s5_restore() {
  local kfn="$1" tmp="$2" timeout="$3" saved
  saved="$(s5_saved_corefile)"
  [ -f "$saved" ] || return 0
  s5_current_corefile "$kfn" "$tmp/corefile.now" || return 1
  if cmp -s "$saved" "$tmp/corefile.now"; then
    return 0
  fi
  s5_patch restore "$saved" "$tmp/restore.json" || return 1
  s5_apply "$kfn" "$tmp/restore.json" || return 1
  "$kfn" -n "$S5_COREDNS_NAMESPACE" rollout status "deployment/$S5_COREDNS_DEPLOYMENT" --timeout="${timeout}s" || return 1
  s5_current_corefile "$kfn" "$tmp/corefile.now" && cmp -s "$saved" "$tmp/corefile.now"
}
