"""One module per check kind. `CHECKS` maps a kind to its evaluator.

Slice 1 evaluates `selector_depends_on_label`, `toleration_missing_for_taint`, `api_removed`,
`field_removed` and `default_changed`; `manual` never fires and is counted in coverage. The other
six kinds load and validate but are reported under `skipped_kinds` until slice 2.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Final

from kubepulse.kb.model import KBEntry
from kubepulse.prechange.checks.api_removed import check_api_removed
from kubepulse.prechange.checks.fields import check_default_changed, check_field_removed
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
}
COVERAGE_ONLY_KINDS: Final = frozenset({"manual"})
