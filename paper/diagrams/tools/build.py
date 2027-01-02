"""Write every KubePulse paper diagram (uncompressed draw.io XML) from the compact specs below.

    python paper/diagrams/tools/build.py            # write and validate all diagrams
    python paper/diagrams/tools/build.py --lint     # also print layout warnings
    python paper/diagrams/tools/build.py --pdf      # also write the paper's figure (Chrome or Edge)
    python paper/diagrams/tools/build.py --preview DIR   # also write rough PNG previews (Pillow)

The architecture diagram is also written to docs/diagrams/architecture.drawio.svg, the README image,
which carries its draw.io source.

Sources for every box are named in paper/diagrams/README.md. Diagrams carry no measured numbers.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

import dlib  # noqa: E402
import scenarios  # noqa: E402
import system  # noqa: E402
import system2  # noqa: E402

OUT = Path(__file__).resolve().parent.parent
REPO = OUT.parent.parent
PAPER_FIGURES = {"architecture": REPO / "paper/figures/architecture.pdf",
                 "approved-fix": REPO / "paper/figures/approved-fix.pdf",
                 "architecture-short": REPO / "paper/figures/architecture-short.pdf",
                 "approved-fix-short": REPO / "paper/figures/approved-fix-short.pdf"}
README_IMAGES = {"architecture": REPO / "docs/diagrams/architecture.drawio.svg"}


def all_diagrams() -> list[tuple[str, dlib.Diagram]]:
    out = [(f"system/{d.name}.drawio", d) for d in system.build() + system2.build()]
    out += [(f"scenarios/{d.name}.drawio", d) for d in scenarios.build()]
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lint", action="store_true", help="print layout warnings")
    ap.add_argument("--preview", type=Path, help="write PNG previews into this directory")
    ap.add_argument("--pdf", action="store_true", help="write the figures the paper includes")
    ap.add_argument("--only", help="build only diagrams whose name contains this text")
    args = ap.parse_args()
    errors: list[str] = []
    warnings = 0
    for rel, d in all_diagrams():
        if args.only and args.only not in d.name:
            continue
        path = OUT / rel
        d.write(path)
        errs = dlib.validate_file(path)
        errors += errs
        lint = d.lint()
        warnings += len(lint)
        print(f"{rel}: {d.width:g}x{d.height:g}, {len(d.cells)} vertices, {len(d.edges)} edges"
              f"{'' if not errs else ', ' + str(len(errs)) + ' ERRORS'}"
              f"{'' if not lint else ', ' + str(len(lint)) + ' layout warnings'}")
        if args.lint:
            for w in lint:
                print(f"    lint: {w}")
        if d.name in README_IMAGES or (args.pdf and d.name in PAPER_FIGURES):
            import svg

            if not dlib.MEASURE.fonts:
                errors.append(f"{d.name}: the SVG and PDF need Pillow and the Times New Roman fonts")
                continue
            if d.name in README_IMAGES:
                image = README_IMAGES[d.name]
                image.write_text(svg.svg(d, scale=2, embed=True, pad=6), encoding="utf-8", newline="\n")
                errors += dlib.identity_errors(image)
            if args.pdf and d.name in PAPER_FIGURES:
                svg.pdf(d, PAPER_FIGURES[d.name])
                errors += dlib.identity_errors(PAPER_FIGURES[d.name])
        if args.preview:
            import preview

            preview.render(d, args.preview / (d.name + ".png"))
    for e in errors:
        print("ERROR:", e)
    print(f"{'FAILED' if errors else 'OK'}: {len(errors)} validation errors, {warnings} layout warnings")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
