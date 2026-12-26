"""The bundled release-note index and BM25 retrieval (data-formats §6, "Release-note index").

No dependency: a tokenizer, an inverted index and BM25 (k1 = 1.2, b = 0.75) fit in this file. The
search is restricted to the releases in (current, target], by minor, and statistics (N, document
frequency, average length) are taken over that window, so a term that is rare in the window ranks
high even when it is common across all releases. Equal scores rank by release (older first), then
by position in the changelog, so the output is deterministic.
"""

from __future__ import annotations

import gzip
import json
import math
import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Final

from kubepulse.kb.model import KBEntry
from kubepulse.remediation.relnotes.parse import Passage, minor_key, version_key

FORMAT: Final = "kubepulse-relnotes/v1"
BUNDLED: Final = Path(__file__).resolve().parent / "index.jsonl.gz"
K1: Final = 1.2
B: Final = 0.75
TOP_K: Final = 3
MAX_INDEX_BYTES: Final = 64 * 1024 * 1024  # decompressed; a bundled index is a few MB

_WORD = re.compile(r"[a-z0-9]+")
_STOP_TEXT: Final = (
    "a an and are as at be but by for from has have if in into is it its not of on or that the "
    "their then there these this to was were will with when which who can may must should used use "
    "using also than so such no"
)
STOPWORDS: Final = frozenset(_STOP_TEXT.split())


class RelnoteIndexError(ValueError):
    """The index file is missing, malformed or of another format."""


def _stem(token: str) -> str:
    if len(token) > 3 and token.endswith("s") and not token.endswith(("ss", "us", "is")):
        return token[:-1]
    return token


def tokenize(text: str) -> list[str]:
    """Lower-case alphanumeric words, light plural stemming, no stopwords and no short numbers.
    Dotted, dashed and slashed names split into their parts (`node-role.kubernetes.io/master`)."""
    out: list[str] = []
    for word in _WORD.findall(text.lower()):
        if word in STOPWORDS or len(word) < 2 or (word.isdigit() and len(word) <= 3):
            continue
        out.append(_stem(word))
    return out


@dataclass(frozen=True)
class Hit:
    passage: Passage
    score: float
    url: str


class RelnoteIndex:
    def __init__(self, header: Mapping[str, Any], passages: Sequence[Passage]) -> None:
        self.header = dict(header)
        self.passages = list(passages)
        self._minors = [minor_key(p.minor) for p in self.passages]
        self._lengths: list[int] = []
        self._postings: dict[str, list[tuple[int, int]]] = {}
        for doc, passage in enumerate(self.passages):
            counts = Counter(tokenize(passage.text))
            self._lengths.append(sum(counts.values()))
            for term, tf in counts.items():
                self._postings.setdefault(term, []).append((doc, tf))

    @property
    def version(self) -> str:
        return str(self.header.get("index_version") or "")

    def window(self, current: str, target: str) -> list[int]:
        """Document numbers of the releases of the minors in (current, target]."""
        lo, hi = minor_key(current), minor_key(target)
        return [d for d, minor in enumerate(self._minors) if lo < minor <= hi]

    def url(self, passage: Passage) -> str:
        base = str(self.header.get("source_url") or "")
        minor = passage.minor
        anchor = "v" + passage.version.replace(".", "")
        return f"{base}/CHANGELOG-{minor}.md#{anchor}"

    def search(self, terms: Iterable[str], current: str, target: str, k: int = TOP_K) -> list[Hit]:
        docs = self.window(current, target)
        if not docs:
            return []
        in_window = set(docs)
        total = sum(self._lengths[d] for d in docs)
        average = total / len(docs) if total else 1.0
        scores: dict[int, float] = {}
        for term in dict.fromkeys(terms):
            posting = [(d, tf) for d, tf in self._postings.get(term, ()) if d in in_window]
            if not posting:
                continue
            df = len(posting)
            idf = math.log(1 + (len(docs) - df + 0.5) / (df + 0.5))
            for d, tf in posting:
                norm = K1 * (1 - B + B * self._lengths[d] / average)
                scores[d] = scores.get(d, 0.0) + idf * tf * (K1 + 1) / (tf + norm)
        ranked = sorted(
            scores,
            key=lambda d: (-round(scores[d], 9), version_key(self.passages[d].version), d),
        )
        return [Hit(self.passages[d], scores[d], self.url(self.passages[d])) for d in ranked[:k]]


def passage_line(passage: Passage) -> str:
    """One index line; the form that is hashed for `index_version` (sorted keys, no spaces)."""
    return json.dumps(
        {
            "version": passage.version,
            "section": passage.section,
            "prs": list(passage.prs),
            "text": passage.text,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def parse_index(text: str) -> RelnoteIndex:
    lines = text.splitlines()
    if not lines:
        raise RelnoteIndexError("empty index")
    try:
        header = json.loads(lines[0])
        if not isinstance(header, dict) or header.get("format") != FORMAT:
            raise RelnoteIndexError(f"not a {FORMAT} index")
        passages = []
        for line in lines[1:]:
            raw = json.loads(line)
            passages.append(
                Passage(
                    str(raw["version"]),
                    str(raw["section"]),
                    tuple(int(n) for n in raw["prs"]),
                    str(raw["text"]),
                )
            )
    except (ValueError, KeyError, TypeError) as exc:
        if isinstance(exc, RelnoteIndexError):
            raise
        raise RelnoteIndexError(f"malformed index: {type(exc).__name__}") from exc
    return RelnoteIndex(header, passages)


def load_index(path: Path | str) -> RelnoteIndex:
    path = Path(path)
    try:
        with gzip.open(path, "rb") as handle:
            raw = handle.read(MAX_INDEX_BYTES + 1)
    except (OSError, EOFError) as exc:
        raise RelnoteIndexError(f"cannot read {path.name}: {type(exc).__name__}") from exc
    if len(raw) > MAX_INDEX_BYTES:
        raise RelnoteIndexError(f"{path.name} is larger than {MAX_INDEX_BYTES} bytes")
    return parse_index(raw.decode("utf-8"))


@lru_cache(maxsize=4)
def _load_cached(path: str) -> RelnoteIndex:
    return load_index(path)


def bundled_index() -> RelnoteIndex | None:
    """The index shipped in the package, or None when it is missing or unreadable."""
    try:
        return _load_cached(str(BUNDLED))
    except RelnoteIndexError:
        return None


def _strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value[:200]
    elif isinstance(value, Mapping):
        for child in value.values():
            yield from _strings(child)
    elif isinstance(value, list | tuple):
        for child in value:
            yield from _strings(child)


def query_terms(entry: KBEntry) -> list[str]:
    """Search terms from the KB entry: title, component, change type, and every string value of the
    check params (field paths, flag names, label keys, API group, version and kind). Unique, in order.

    `flag_source` is left out: it says where on the node to look, and its words (`kubeadm`, `env`) would rank
    notes about kubeadm's cleanup first for exactly the flags kubeadm does not clean up."""
    params = {key: value for key, value in entry.params.items() if key != "flag_source"}
    parts = [entry.title, entry.component, entry.change_type.replace("_", " "), *_strings(params)]
    terms: list[str] = []
    for part in parts:
        terms.extend(tokenize(part))
    return list(dict.fromkeys(terms))
