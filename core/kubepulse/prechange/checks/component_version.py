"""`component_version`: an add-on version read from a workload image is outside the supported range
for the target Kubernetes minor (data-formats §3.2, "`component_version` ranges").

Params are parsed by `kubepulse.prechange.addons.ComponentSpec` (validated when the KB loads).

For every workload that matches `detect`, and each of its containers named `detect.container`:
- The version is the `version` group of `image_regex` (Python `re.search`, unanchored, over the full
  image reference). An image the regex does not match, a version that does not parse, or a
  digest-only image records an `unparsed_value` error and no finding.
- The target minor has a `supported` row and the version is outside it: a finding at the entry's
  severity, confidence 0.85.
- The target minor has no row: an `info` "unknown compatibility" finding, confidence 0.5.
- No workload matches `detect`: the add-on is not installed, so there is nothing to report.

The finding names the workload; `field` is `spec.template.spec.containers[<container>].image`.
Message placeholders: `{value}` is the detected version, `{version}` the target minor and `{detail}`
the supported range for that minor (`unknown` without a row). `evidence.value` is the detected version.
"""

from __future__ import annotations

from typing import Any, Final

from kubepulse.graph.model import GraphError
from kubepulse.kb.model import KBEntry
from kubepulse.prechange.addons import ComponentParamsError, ComponentSpec
from kubepulse.prechange.context import AnalysisContext
from kubepulse.prechange.findings import CheckResult, Finding

CONFIDENCE: Final = 0.85
UNKNOWN_CONFIDENCE: Final = 0.5
UNKNOWN_SEVERITY: Final = "info"
UNKNOWN_RANGE: Final = "unknown"


def check_component_version(entry: KBEntry, ctx: AnalysisContext) -> CheckResult:
    result = CheckResult()
    try:
        spec = ComponentSpec.from_params(entry.params)
    except ComponentParamsError:
        return result  # rejected by KB validation; never reached for a loaded entry
    graph = ctx.graph
    supported = spec.supported.get(ctx.target)
    range_text = str(supported) if supported is not None else UNKNOWN_RANGE
    field = spec.container_field
    for key, obj in graph.by_key.items():
        ref = graph.refs[key]
        if not spec.matches_workload(ref):
            continue
        for image in spec.images(obj):
            extracted = spec.extract(image)
            if extracted.version is None:
                result.errors.append(GraphError(ref, "unparsed_value", extracted.detail, field))
                continue
            if supported is not None and supported.contains(extracted.version):
                continue
            if supported is None:
                severity, confidence = UNKNOWN_SEVERITY, UNKNOWN_CONFIDENCE
                detail = (
                    f"unknown compatibility: no supported row for Kubernetes {ctx.target} "
                    f"({spec.component} {extracted.text})"
                )
            else:
                severity, confidence = entry.severity, CONFIDENCE
                detail = (
                    f"{spec.component} {extracted.text} is outside {range_text} for Kubernetes {ctx.target}"
                )
            evidence: dict[str, Any] = {
                "component": spec.component,
                "container": spec.container,
                "image": image,
                "value": extracted.text,
                "target": ctx.target,
                "supported": range_text,
                "detail": detail,
            }
            result.findings.append(
                Finding(
                    entry=entry,
                    ref=ref,
                    field=field,
                    severity=severity,
                    confidence=confidence,
                    evidence=evidence,
                    message_values={"value": extracted.text, "version": ctx.target, "detail": range_text},
                )
            )
    return result
