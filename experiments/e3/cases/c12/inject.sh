#!/usr/bin/env bash
# c12, the change an upgrade makes: every worker is emptied and comes back, one after another. The harness
# runs remediate/fault.sh itself, because it needs to know how the drains ended.
exec bash "$(cd "$(dirname "$0")" && pwd)/remediate/fault.sh"
