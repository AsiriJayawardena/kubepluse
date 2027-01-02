"""`kubepulse remediate` with one more line in the question: what the problem is.

    python -m experiments.e3.after.named remediate --snapshot DIR --target 1.NN --finding KB_ID ...
    python -m experiments.e3.after.named lines            # the line of each of the 16 upgrade problems

The line is the title of the knowledge base entry, word for word. All titles were written and verified before
E3 was planned (kb-v1.2), so nobody chose the words with the results in mind. The product has no such level of
evidence, and nothing under `core/` changes for it.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml

from experiments.e3.session import CASES, REPO, after_config, load_case


def title(kb: Path, entry: str) -> str:
    found = [p for p in kb.rglob(f"{entry}.yaml") if "fixtures" not in p.parts]
    if len(found) != 1:
        raise ValueError(f"{entry}: {len(found)} knowledge base entries have this id")
    return str(yaml.safe_load(found[0].read_text(encoding="utf-8"))["title"])


def lines() -> dict[str, str]:
    """Case -> the line that its question gets."""
    cases = [c["id"] for c in after_config()["cases"] if "A" in c["blocks"]]
    return {c: title(REPO / "kb", load_case(CASES, c).doc["finding"]["kb_id"]) for c in cases}


def remediate(options: Sequence[str]) -> int:
    from kubepulse import cli
    from kubepulse.remediation import pack

    level, kb = options[options.index("--evidence") + 1], Path(options[options.index("--kb") + 1])
    if level != "object":
        raise ValueError(f"the line belongs to the evidence level object, not to {level}")
    plain = pack.finding_view

    def named(finding: Mapping[str, Any], level: Any = "full") -> dict[str, Any]:
        return {**plain(finding, level), "problem": title(kb, str(finding["kb_id"]))}

    pack.finding_view = named
    try:
        return int(cli.main(["remediate", *options]) or 0)
    finally:
        pack.finding_view = plain


def main(argv: Sequence[str]) -> int:
    if argv[:1] == ["remediate"]:
        return remediate(argv[1:])
    if argv == ["lines"]:
        for case, line in lines().items():
            sys.stdout.write(f"{case}  {line}\n")
        return 0
    sys.stderr.write(__doc__ or "")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
