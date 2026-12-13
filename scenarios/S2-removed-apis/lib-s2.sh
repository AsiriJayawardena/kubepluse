# shellcheck shell=bash
# S2 shared helpers, sourced by setup.sh, inject.sh, control.sh, verify.sh and collect.sh after
# scenario.env. Sourced, never run. Nothing here touches a cluster: callers do that with kc.
#
# S2 has two clusters: the source (PROFILE, 1.24) holds the objects, the target (TARGET_PROFILE,
# 1.25) is the API server that no longer serves the old versions. `serving` records which of the two
# the objects are being applied to; the fault is the cutover from source to target.

# s2_manifest_dir: the manifests of the current mode (control runs use the current API versions).
s2_manifest_dir() {
  if [ "${KP_MODE:-fault}" = control ]; then
    printf '%s\n' "$SCENARIO_DIR/manifests-current"
  else
    printf '%s\n' "$SCENARIO_DIR/manifests"
  fi
}

# s2_state_file: where the serving cluster ("source" or "target") is recorded.
s2_state_file() {
  local dir="${KP_RUN_DIR:-$KP_ROOT/.cache/s2}"
  mkdir -p "$dir"
  printf '%s\n' "$dir/s2-serving"
}

s2_serving() {
  local f
  f="$(s2_state_file)"
  if [ -f "$f" ]; then tr -d '\r\n' <"$f"; else printf 'source'; fi
}

# s2_dry_run_dir DIR OUT_TSV: server-side dry-run apply of every YAML file in DIR through kc (the
# caller has loaded and checked the profile of the serving cluster). Writes one line per file:
# "<file>\t<ok|removed|error>\t<first line of the message>". Sets S2_OK, S2_TOTAL, S2_ERRORS.
s2_dry_run_dir() {
  local dir="$1" out="$2" f msg
  S2_OK=0
  S2_TOTAL=0
  S2_ERRORS=0
  : >"$out"
  for f in "$dir"/*.yaml; do
    [ -f "$f" ] || continue
    S2_TOTAL=$((S2_TOTAL + 1))
    if kc apply --dry-run=server -f "$(kp_native_path "$f")" >"$out.o" 2>"$out.e"; then
      S2_OK=$((S2_OK + 1))
      printf '%s\tok\t\n' "$(basename "$f")" >>"$out"
    else
      msg="$(tr -d '\r' <"$out.e" | grep -v '^[[:space:]]*$' | head -n 1 | cut -c1-240)"
      case "$msg" in
        *'no matches for kind'* | *'could not find the requested resource'* | *'the server could not find'*)
          printf '%s\tremoved\t%s\n' "$(basename "$f")" "$msg" >>"$out"
          ;;
        *)
          S2_ERRORS=$((S2_ERRORS + 1))
          printf '%s\terror\t%s\n' "$(basename "$f")" "$msg" >>"$out"
          ;;
      esac
    fi
  done
  rm -f "$out.o" "$out.e"
}
