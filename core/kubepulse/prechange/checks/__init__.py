"""One module per check kind. `CHECKS` is the single registry that maps a kind to its evaluator.

To add a kind, write `checks/<kind>.py` with a `check_<kind>(entry, ctx) -> CheckResult` and add one
line to `CHECKS`. Kinds without an entry load and validate but are reported under `skipped_kinds`
(never silently); `manual` never fires and is counted in coverage.

Evaluated: `selector_depends_on_label`, `toleration_missing_for_taint`, `api_removed`,
`field_removed`, `default_changed`, `flag_removed`, `node_requirement`, `config_value`. Still to
come (Phase 1 slice 2, part 2): `component_version`, `pdb_blocks_drain`, `webhook_blocks_on_failure`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Final

from kubepulse.kb.model import KBEntry
from kubepulse.prechange.checks.api_removed import check_api_removed
from kubepulse.prechange.checks.config_value import check_config_value
from kubepulse.prechange.checks.fields import check_default_changed, check_field_removed
from kubepulse.prechange.checks.flags import check_flag_removed
from kubepulse.prechange.checks.node_requirement import check_node_requirement
from kubepulse.prechange.checks.selector_label import check_selector_depends_on_label
from kubepulse.prechange.checks.toleration import check_toleration_missing_for_taint
from kubepulse.prechange.context import AnalysisContext
from kubepulse.prechange.findings import CheckResult

Check = Callable[[KBEntry, AnalysisContext], CheckResult]

CHECKS: Final[Mapping[str, Check]] = {
    "selector_depends_on_label": check_selector_depends_on_label,
    "toleration_missing_for_taint": check_toleration_missing_for_taint,
    "api_removed": check_api_removed,
    "field_removed": check_field_removed,
    "default_changed": check_default_changed,
    "flag_removed": check_flag_removed,
    "node_requirement": check_node_requirement,
    "config_value": check_config_value,
}
COVERAGE_ONLY_KINDS: Final = frozenset({"manual"})
