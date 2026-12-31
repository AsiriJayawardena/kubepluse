#!/usr/bin/env bash
# c06 makes no change to a cluster: the harness shows the file to an API server of the target version instead
# (REM_TIMELINE=file). This prints which file that is.
set -euo pipefail

CASE_DIR="$(cd "$(dirname "$0")" && pwd)"
printf 'the RuntimeClass of %s\n' "$CASE_DIR/manifests/10-runtime-class.yaml"
