#!/usr/bin/env bash
# c07, the change: the app runs on a cluster of the target version. The harness runs remediate/fault.sh itself,
# because it needs to know how that ended.
exec bash "$(cd "$(dirname "$0")" && pwd)/remediate/fault.sh"
