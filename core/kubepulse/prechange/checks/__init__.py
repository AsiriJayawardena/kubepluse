"""One module per check kind. `CHECKS` is the single registry that maps a kind to its evaluator.

To add a kind, write `checks/<kind>.py` with a `check_<kind>(entry, ctx) -> CheckResult` and add one
line to `CHECKS`. Every check kind of data-formats §3.2 is evaluated: the eleven below, plus `manual`,
which never fires and is counted in coverage. The readiness kinds (`pdb_blocks_drain`,
`webhook_blocks_on_failure`) run only for `any_upgrade` entries selected with `include_readiness`.
`tests/prechange/test_prechange.py::TestCoverageAndFormat::test_every_schema_kind_has_an_evaluator`
asserts that this registry covers the schema's kind enum.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Final

from kubepulse.kb.model import KBEntry
from kubepulse.prechange.checks.api_removed import check_api_removed
from kubepulse.prechange.checks.component_version import check_component_version
from kubepulse.prechange.checks.config_value import check_config_value
from kubepulse.prechange.checks.fields import check_default_changed, check_field_removed
from kubepulse.prechange.checks.flags import check_flag_removed
from kubepulse.prechange.checks.node_requirement import check_node_requirement
from kubepulse.prechange.checks.pdb_blocks_drain import check_pdb_blocks_drain
from kubepulse.prechange.checks.selector_label import check_selector_depends_on_label
from kubepulse.prechange.checks.toleration import check_toleration_missing_for_taint
from kubepulse.prechange.checks.webhook_blocks_on_failure import check_webhook_blocks_on_failure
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
    "component_version": check_component_version,
    "pdb_blocks_drain": check_pdb_blocks_drain,
    "webhook_blocks_on_failure": check_webhook_blocks_on_failure,
}
COVERAGE_ONLY_KINDS: Final = frozenset({"manual"})
