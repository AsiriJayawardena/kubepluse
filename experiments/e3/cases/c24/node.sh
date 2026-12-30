# shellcheck shell=bash
# c24: the worker with the fast disk, which holds the ledger and is switched off. Always the last worker by name.
# Sourced by the hooks after scenarios/lib/kpremediate.sh.

fast_node() { rem_worker_nodes | tail -n 1; }
