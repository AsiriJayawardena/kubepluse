"""Write every KubePulse paper diagram (uncompressed draw.io XML) from the compact specs below.

    python paper/diagrams/tools/build.py            # write and validate all diagrams
    python paper/diagrams/tools/build.py --lint     # also print layout warnings
    python paper/diagrams/tools/build.py --preview DIR   # also write rough PNG previews (Pillow)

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


def all_diagrams() -> list[tuple[str, dlib.Diagram]]:
    out = [(f"system/{d.name}.drawio", d) for d in system.build() + system2.build()]
    out += [(f"scenarios/{d.name}.drawio", d) for d in scenarios.build()]
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lint", action="store_true", help="print layout warnings")
    ap.add_argument("--preview", type=Path, help="write PNG previews into this directory")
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
        if args.preview:
            import preview

            preview.render(d, args.preview / (d.name + ".png"))
    for e in errors:
        print("ERROR:", e)
    print(f"{'FAILED' if errors else 'OK'}: {len(errors)} validation errors, {warnings} layout warnings")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
