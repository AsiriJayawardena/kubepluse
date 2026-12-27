"""How large a difference can twelve cases show? (experiments/PREREG.md, E3.10)

    VIRTUAL_ENV= uv run --project core python -m experiments.e3.power

It repeats the planned comparison with assumed chances of a right answer, applies the pre-registered rule
to every repetition (the 95% interval over cases lies above zero: "the evidence helps"), and prints how
often the rule says so. Nothing here uses a result of E3; the assumptions are stated below.

**How answers to one case hang together**
- `all or nothing`: the five answers to a case are all right or all wrong. In the development tries of the
  7B model, both tries agreed on all twelve (finding, evidence) pairs, so this is the realistic one. It is
  counted exactly, without random numbers.
- `in between`: cases differ in difficulty and answers to one case differ too. Simulated with a fixed seed.

**How the two modes hang together**
- `never hurts`: whatever the model gets right without the evidence, it also gets right with it.
- `unrelated`: which cases are right with the evidence says nothing about which are right without it.
"""

from __future__ import annotations

import functools
import math
import random
import sys
from statistics import NormalDist

from experiments.common.stats import bootstrap_mean, sign_flip

CASES = 12  # findings that have a right fix
ANSWERS = 5  # answers per case and mode
BASELINE = 0.2  # right without the evidence; the development tries gave 2 of 10 on findings with a fix
DIFFERENCES = (0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6)
SPREAD = 2.0  # `in between`: standard deviation of the difficulty on the logit scale
STUDIES = 4000
SEED = 20261227


@functools.cache
def says_helps(differences: tuple[float, ...]) -> bool:
    """The rule of PREREG E3.2 for H3a, on one sorted tuple of per-case differences."""
    low = bootstrap_mean(differences).low
    return low is not None and low > 0


def turned(up: int, down: int, cases: int = CASES) -> tuple[float, ...]:
    """`up` cases turn from wrong to right with the evidence, `down` the other way, the rest do not change."""
    return (-1.0,) * down + (0.0,) * (cases - up - down) + (1.0,) * up


def all_or_nothing(baseline: float, difference: float, *, never_hurts: bool) -> float:
    """How often the rule says "helps"; every outcome is counted with its probability."""
    grounded = baseline + difference
    up = difference if never_hurts else grounded * (1 - baseline)
    down = 0.0 if never_hurts else baseline * (1 - grounded)
    same = 1 - up - down
    return sum(
        math.comb(CASES, a) * math.comb(CASES - a, b) * up**a * down**b * same ** (CASES - a - b)
        for a in range(CASES + 1)
        for b in range(CASES + 1 - a)
        if says_helps(turned(a, b))
    )


def _sigmoid(x: float) -> float:
    return 1 / (1 + math.exp(-x))


@functools.cache
def _centre(mean: float) -> float:
    """The logit at which cases spread by SPREAD are right with probability `mean` on average."""
    grid = [NormalDist().inv_cdf((i + 0.5) / 1000) for i in range(1000)]
    low, high = -30.0, 30.0
    for _ in range(50):
        middle = (low + high) / 2
        if sum(_sigmoid(middle + SPREAD * z) for z in grid) / len(grid) < mean:
            low = middle
        else:
            high = middle
    return (low + high) / 2


def in_between(baseline: float, difference: float, *, never_hurts: bool, studies: int = STUDIES) -> float:
    rnd = random.Random(SEED)  # noqa: S311 - a simulation, not a secret
    bare, grounded = _centre(baseline), _centre(baseline + difference)
    helps = 0
    for _ in range(studies):
        differences = []
        for _ in range(CASES):
            z = rnd.gauss(0, 1)
            y = z if never_hurts else rnd.gauss(0, 1)
            p_bare, p_grounded = _sigmoid(bare + SPREAD * z), _sigmoid(grounded + SPREAD * y)
            right = sum(rnd.random() < p_grounded for _ in range(ANSWERS))
            right -= sum(rnd.random() < p_bare for _ in range(ANSWERS))
            differences.append(right / ANSWERS)
        helps += says_helps(tuple(sorted(differences)))
    return helps / studies


WORLDS = {
    "all or nothing, never hurts": functools.partial(all_or_nothing, never_hurts=True),
    "all or nothing, unrelated": functools.partial(all_or_nothing, never_hurts=False),
    "in between, never hurts": functools.partial(in_between, never_hurts=True),
    "in between, unrelated": functools.partial(in_between, never_hurts=False),
}


def report() -> list[str]:
    lines = [
        f"{CASES} cases, {ANSWERS} answers per case and mode, {BASELINE:.0%} right without the evidence.",
        "",
        "Share of studies in which the rule says that the evidence helps, by the true difference:",
        "| True difference | " + " | ".join(WORLDS) + " |",
        "|---|" + "---|" * len(WORLDS),
    ]
    for d in DIFFERENCES:
        cells = [f"{world(BASELINE, d):.0%}" for world in WORLDS.values()]
        lines.append(f"| {d:.1f} | " + " | ".join(cells) + " |")
    exact = max(all_or_nothing(b / 100, 0.0, never_hurts=False) for b in range(5, 100, 5))
    mixed = max(in_between(b / 100, 0.0, never_hurts=n) for b in (20, 50, 80) for n in (True, False))
    lines += [
        "",
        "Without any true difference, the rule still says that the evidence helps in at most "
        f"{exact:.1%} of studies (all or nothing, baselines from 5% to 95%) and {mixed:.1%} (in between, "
        "baselines 20%, 50% and 80%). A perfect rule would do so in 2.5%.",
        "",
        "What the interval is when cases turn as a whole:",
        "| Turned right | Turned wrong | Mean difference | 95% interval | Exact test, p |",
        "|---|---|---|---|---|",
    ]
    for up, down in ((3, 0), (4, 0), (5, 0), (6, 0), (8, 0), (5, 1), (6, 1), (8, 1), (8, 2)):
        case = turned(up, down)
        ci, p = bootstrap_mean(case), sign_flip(case)
        lines.append(f"| {up} | {down} | {ci.estimate:+.2f} | {ci.low:+.2f} to {ci.high:+.2f} | {p:.3f} |")
    return lines


if __name__ == "__main__":
    sys.stdout.write("\n".join(report()) + "\n")
