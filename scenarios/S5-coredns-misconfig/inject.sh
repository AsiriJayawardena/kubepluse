#!/usr/bin/env bash
# S5 fault (docs/specs/scenarios.md, S5): the Corefile's kubernetes plugin serves the wrong zone
# ($S5_BAD_ZONE instead of $S5_GOOD_ZONE), then CoreDNS is restarted. The patch is built from the
# Corefile setup.sh saved. No waiting: the runner's verify loop observes the impact.
set -euo pipefail

SCENARIO_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=testbed/lib.sh
. "$SCENARIO_DIR/../../testbed/lib.sh"
# shellcheck source=scenarios/S5-coredns-misconfig/scenario.env
. "$SCENARIO_DIR/scenario.env"
KP_LOG_TAG=S5-inject
load_profile "$PROFILE"
require_sandbox_context "$KCTX"
# shellcheck source=scenarios/lib/kpcore.sh
. "$KP_ROOT/scenarios/lib/kpcore.sh"
# shellcheck source=scenarios/S5-coredns-misconfig/lib-s5.sh
. "$SCENARIO_DIR/lib-s5.sh"

SAVED="$(s5_saved_corefile)"
[ -f "$SAVED" ] || die "no saved Corefile ($SAVED): run setup.sh first"
PATCH="$(kp_run_dir)/artifacts/corefile-fault.patch.json"
mkdir -p "$(dirname "$PATCH")"
s5_patch fault "$SAVED" "$PATCH"
log "kubernetes plugin zone $S5_GOOD_ZONE -> $S5_BAD_ZONE, then restarting CoreDNS"
s5_apply kc "$PATCH"
