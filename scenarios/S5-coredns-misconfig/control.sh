#!/usr/bin/env bash
# S5 control (docs/specs/scenarios.md, S5): a harmless Corefile change (a comment line above the
# server block) plus a restart: the same ConfigMap patch and the same rollout restart as inject.sh.
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S5-coredns-misconfig/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S5-control
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=scenarios/lib/kpcore.sh
. "$KP_ROOT/scenarios/lib/kpcore.sh"
# shellcheck source=scenarios/S5-coredns-misconfig/lib-s5.sh
. "$SCENARIO_DIR/lib-s5.sh"

SAVED="$(s5_saved_corefile)"
[ -f "$SAVED" ] || die "no saved Corefile ($SAVED): run setup.sh first"
PATCH="$(kp_run_dir)/artifacts/corefile-control.patch.json"
mkdir -p "$(dirname "$PATCH")"
s5_patch control "$SAVED" "$PATCH"
log "adding a comment line to the Corefile, then restarting CoreDNS"
s5_apply kc "$PATCH"
