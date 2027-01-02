"""Check the built paper against the SCSE 2027 rules (scse-paper skill). Standard library only.

Usage: python -I hack/paper_check.py --paper paper --mode draft|submit
       python -I hack/paper_check.py --paper paper/short --mode draft|submit   (the 6-page version)

Reads build/main.log and the sources of that version. The 6-page version has no refs.bib of its own:
it shares refs.bib, the tables and the generated numbers of the folder above, which are checked too. In draft mode every problem is a warning; in
submit mode any problem fails (exit 1). Checks:
- pages: at most 6 (the venue's 4-6 page rule); fewer than 4 is a warning in both modes
- undefined references and citations
- overfull boxes wider than 1 pt
- abstract at most 300 words; at most 5 keywords
- submit only: no reference marked UNVERIFIED, empty PDF author metadata, none of the git user's name
  or e-mail in the sources (only file names are printed, never the matched text), and author.tex, which
  holds the author's details for the camera-ready version, was not loaded by the build
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

MAX_PAGES = 6
MIN_PAGES = 4
MAX_ABSTRACT_WORDS = 300
MAX_KEYWORDS = 5
MAX_OVERFULL_PT = 1.0


def strip_comments(tex: str) -> str:
    return "\n".join(re.sub(r"(?<!\\)%.*$", "", line) for line in tex.splitlines())


def environment(tex: str, name: str) -> str | None:
    m = re.search(r"\\begin\{" + name + r"\}(.*?)\\end\{" + name + r"\}", tex, re.S)
    return m.group(1) if m else None


def words(text: str) -> int:
    text = re.sub(r"\\[A-Za-z@]+\*?", " ", text)  # commands, not their arguments
    text = re.sub(r"[{}\[\]~]", " ", text)
    return len([w for w in text.split() if re.search(r"[A-Za-z0-9]", w)])


def log_problems(log: str) -> tuple[int | None, list[str], list[str]]:
    pages = None
    m = re.search(r"Output written on .*?\((\d+) pages?", log)
    if m:
        pages = int(m.group(1))
    undefined = sorted(
        set(re.findall(r"LaTeX Warning: (?:Reference|Citation) [`']([^']+)' .*?undefined", log))
    )
    widths = re.findall(r"Overfull \\hbox \(([\d.]+)pt too wide\)", log)
    overfull = [f"{w}pt" for w in widths if float(w) > MAX_OVERFULL_PT]
    return pages, undefined, overfull


def git_identity() -> list[str]:
    """The git user's name parts and e-mail, used only for matching; never printed."""
    tokens: list[str] = []
    for key in ("user.name", "user.email"):
        try:
            value = subprocess.run(
                ["git", "config", key], capture_output=True, text=True, check=False
            ).stdout.strip()
        except OSError:
            value = ""
        if not value:
            continue
        tokens.append(value)
        if key == "user.name":
            tokens += [part for part in value.split() if len(part) >= 4]
        else:
            local = value.split("@", 1)[0]
            if len(local) >= 4:
                tokens.append(local)
    return [t for t in tokens if t]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--paper", default="paper")
    ap.add_argument("--mode", choices=("draft", "submit"), default="draft")
    args = ap.parse_args()
    paper = Path(args.paper)
    problems: list[str] = []
    notes: list[str] = []

    log_path = paper / "build" / "main.log"
    if not log_path.is_file():
        print(f"paper-check: no {log_path}; build first", file=sys.stderr)
        return 1
    pages, undefined, overfull = log_problems(log_path.read_text(encoding="utf-8", errors="replace"))
    if pages is None:
        problems.append("no PDF was written (see build/main.log)")
    else:
        notes.append(f"pages: {pages} (allowed {MIN_PAGES}-{MAX_PAGES})")
        if pages > MAX_PAGES:
            problems.append(f"{pages} pages, more than {MAX_PAGES}")
        elif pages < MIN_PAGES:
            notes.append(f"warning: {pages} pages, fewer than the venue's minimum of {MIN_PAGES}")
    if undefined:
        problems.append("undefined references or citations: " + ", ".join(undefined))
    if overfull:
        problems.append("overfull boxes wider than 1 pt: " + ", ".join(overfull))

    sections = paper / "sections"
    abstract_tex = strip_comments((sections / "00-abstract.tex").read_text(encoding="utf-8"))
    abstract = environment(abstract_tex, "abstract")
    if abstract is None:
        problems.append("no abstract environment in sections/00-abstract.tex")
    else:
        n = words(abstract)
        notes.append(f"abstract: {n} words (max {MAX_ABSTRACT_WORDS})")
        if n > MAX_ABSTRACT_WORDS:
            problems.append(f"abstract has {n} words, more than {MAX_ABSTRACT_WORDS}")
    keywords = environment(abstract_tex, "IEEEkeywords")
    if keywords is None:
        problems.append("no IEEEkeywords environment in sections/00-abstract.tex")
    else:
        k = len([kw for kw in keywords.split(",") if kw.strip()])
        notes.append(f"keywords: {k} (max {MAX_KEYWORDS})")
        if k > MAX_KEYWORDS:
            problems.append(f"{k} keywords, more than {MAX_KEYWORDS}")

    if args.mode == "submit":
        shared = paper if (paper / "refs.bib").is_file() else paper.parent
        bib = (shared / "refs.bib").read_text(encoding="utf-8")
        if "UNVERIFIED" in bib:
            problems.append("refs.bib has entries marked UNVERIFIED; verify them first")
        main_tex = (paper / "main.tex").read_text(encoding="utf-8")
        if "pdfauthor={}" not in main_tex.replace(" ", ""):
            problems.append("main.tex must keep pdfauthor={} (empty PDF author metadata)")
        if "KP-AUTHOR-DETAILS-LOADED" in log_path.read_text(encoding="utf-8", errors="replace"):
            problems.append("the build loaded author.tex, so the paper names its author: build it again with submit")
        identity = [t.lower() for t in git_identity()]
        sources = {*paper.rglob("*.tex"), shared / "refs.bib"}
        for folder in ("tables", "generated"):
            sources.update((shared / folder).glob("*.tex"))
        sources.discard(shared / "author.tex")
        leaks = sorted(
            {
                str(p.relative_to(shared))
                for p in sources
                if p.is_file() and "build" not in p.parts
                and any(t in p.read_text(encoding="utf-8", errors="replace").lower() for t in identity)
            }
        )
        if leaks:
            problems.append("files that contain the git user's name or e-mail: " + ", ".join(leaks))
        notes.append("anonymity: checked sources against the git identity (values not shown)")

    for line in notes:
        print(f"paper-check: {line}")
    for line in problems:
        print(f"paper-check: {'FAIL' if args.mode == 'submit' else 'warning'}: {line}")
    if args.mode == "submit" and problems:
        return 1
    print(f"paper-check: {args.mode} checks {'passed' if not problems else 'done with warnings'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
