"""Write `experiments/e3/frozen/assistant.yaml`: what E3 measures, by hash (PREREG E3.13, step 2).

    VIRTUAL_ENV= uv run --project core python -m experiments.e3.freeze

It reads the last commit, not the working tree: product code, prompts, KB tag and model files have to be
committed first. The file is then committed together with the frozen PREREG section, which names its sha256.
The gates `freeze_order` and `frozen_assistant` check both (experiments/common/gates.py).
"""

from __future__ import annotations

import sys
from pathlib import Path

import yaml

from experiments.common import gates

REPO = Path(__file__).resolve().parents[2]
HEADER = (
    "# What E3 measures, by hash. Written by experiments/e3/freeze.py from commit {sha}, never by hand.\n"
    "# prompts: sha256 of the text with LF line ends. code: git object ids.\n"
)


def problems(repo: Path) -> list[str]:
    """Why a freeze now would not describe what the runs would use."""
    paths = [*gates.E3_CODE, gates.E3_CONFIG_REL, gates.E3_CASES_REL, "kb"]
    dirty = gates.git(repo, "status", "--porcelain=v1", "--untracked-files=all", "--", *paths).stdout
    found = [f"not committed: {line[3:]}" for line in dirty.splitlines() if line.strip()]
    if gates.git(repo, "rev-parse", "-q", "--verify", f"HEAD:{gates.E3_CASES_REL}", check=False).returncode:
        found.append(f"{gates.E3_CASES_REL}/ is not committed: the cases come first")
    tag = gates.gate_kb_tag(repo, str(gates.e3_assistant(repo, "HEAD")["kb_tag"]))
    return found if tag.passed else [*found, tag.detail]


def write(repo: Path) -> tuple[Path, str]:
    """The file and the sha256 that PREREG E3.13 has to name."""
    text = HEADER.format(sha=gates.head_sha(repo)) + yaml.safe_dump(
        gates.e3_assistant(repo, "HEAD"), sort_keys=True, width=200
    )
    path = repo / gates.E3_ASSISTANT_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path, gates._sha256_text(text)


def main() -> int:
    if found := problems(REPO):
        sys.stderr.write("not frozen:\n" + "".join(f"  {p}\n" for p in found[:20]))
        return 1
    path, digest = write(REPO)
    sys.stdout.write(
        f"{path.relative_to(REPO).as_posix()}\nsha256 {digest}  <- write this into PREREG E3.13\n"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
