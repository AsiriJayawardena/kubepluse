"""FeatureFrame helpers (data-formats §5): build, normalise and slice long-format frames.

A FeatureFrame is a pandas DataFrame with the columns `ts` (tz-aware UTC timestamps), `entity_kind`,
`entity`, `feature` and `value` (float64). `normalize` is the one place that enforces this: detectors
and masking call it, so a frame from PromQL, from a Parquet replay or from a test behaves the same.

Rows that did not come from the metrics store (data-formats §5, "NodeReport fallback") are listed in
`frame.attrs[SOURCES]` as a `FilledRows`; the columns stay the same. `filled_rows` reads it, and
`rows_at` turns it into a row mask (fits leave those rows out).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Any, Final

import numpy as np
import numpy.typing as npt
import pandas as pd

from kubepulse.runtime.types import FeatureFrame

COLUMNS: Final = ("ts", "entity_kind", "entity", "feature", "value")
NORMALIZED: Final = "kubepulse.normalized"  # attrs marker set by normalize()
SOURCES: Final = "kubepulse.sources"  # attrs: the rows that came from another source (FilledRows)
KEY: Final = ["entity_kind", "entity", "feature"]
EPOCH: Final = pd.Timestamp(0, tz="UTC")
_TS_BITS: Final = 41  # milliseconds since the frame's first timestamp: about 70 years

Row = tuple[float, str, str, str, float]  # (epoch seconds, entity_kind, entity, feature, value)
SeriesKey = tuple[str, str, str]  # (entity_kind, entity, feature)
FloatArray = npt.NDArray[np.float64]


class FilledRows:
    """The rows of a frame that came from another source than the metrics store (data-formats §5,
    "NodeReport fallback"): series -> {epoch seconds: source}.

    Read-only, and copied by reference: pandas copies `attrs` into every frame derived from this
    one (filtering, sorting), so a deep copy per operation would cost as much as the rows themselves.
    """

    __slots__ = ("_points",)

    def __init__(self, points: Mapping[SeriesKey, Mapping[float, str]]) -> None:
        self._points: Mapping[SeriesKey, Mapping[float, str]] = MappingProxyType(
            {key: MappingProxyType(dict(times)) for key, times in sorted(points.items()) if times}
        )

    def __deepcopy__(self, memo: dict[int, Any]) -> FilledRows:
        return self

    def __copy__(self) -> FilledRows:
        return self

    def __bool__(self) -> bool:
        return bool(self._points)

    def __len__(self) -> int:
        return sum(len(times) for times in self._points.values())

    def __repr__(self) -> str:
        return f"FilledRows({len(self)} rows in {len(self._points)} series)"

    @property
    def points(self) -> Mapping[SeriesKey, Mapping[float, str]]:
        return self._points

    def source(self, key: SeriesKey, ts: float) -> str | None:
        """Where the row of `key` at `ts` (epoch seconds) came from, or None for the metrics store."""
        times = self._points.get(key)
        return times.get(float(ts)) if times is not None else None

    def counts_at(self, ts: float) -> dict[tuple[str, str], int]:
        """Filled rows at `ts` (epoch seconds) by (feature, source), one per entity, sorted."""
        counts: dict[tuple[str, str], int] = {}
        for (_, _, feature), times in self._points.items():
            source = times.get(float(ts))
            if source is not None:
                counts[(feature, source)] = counts.get((feature, source), 0) + 1
        return dict(sorted(counts.items()))


def filled_rows(frame: Any) -> FilledRows | None:
    """The frame's `FilledRows`, or None when every row came from the metrics store (also for an
    object that is not a frame: the loop's test fakes pass other things)."""
    attrs = getattr(frame, "attrs", None)
    found = attrs.get(SOURCES) if isinstance(attrs, Mapping) else None
    return found if isinstance(found, FilledRows) and found else None


def rows_at(frame: FeatureFrame, points: Mapping[SeriesKey, Iterable[float]]) -> npt.NDArray[np.bool_]:
    """A row mask of `frame` (normalised) for the given (series, epoch seconds) points.

    One `isin` over integer (series, millisecond) keys, so the cost does not grow with the number of
    points per series (the engine's flagged-point drop uses the same keys).
    """
    drop = np.zeros(len(frame), dtype=bool)
    if frame.empty or not points:
        return drop
    codes: list[npt.NDArray[np.int64]] = []
    lookup: list[dict[str, int]] = []
    for column in KEY:
        column_codes, uniques = pd.factorize(frame[column].to_numpy(dtype=object))
        codes.append(np.asarray(column_codes, dtype=np.int64))
        lookup.append({str(u): i for i, u in enumerate(uniques)})
    sizes = [len(table) for table in lookup]
    combined = (codes[0] * sizes[1] + codes[1]) * sizes[2] + codes[2]
    seconds = epoch_seconds(frame)
    base = float(seconds.min())
    row_keys = (combined << _TS_BITS) | np.rint((seconds - base) * 1000.0).astype(np.int64)
    wanted: list[int] = []
    for (kind, entity, feature), times in points.items():
        try:
            code = (lookup[0][kind] * sizes[1] + lookup[1][entity]) * sizes[2] + lookup[2][feature]
        except KeyError:
            continue
        offsets = np.rint((np.asarray(sorted(times), dtype=np.float64) - base) * 1000.0).astype(np.int64)
        offsets = offsets[(offsets >= 0) & (offsets < (1 << _TS_BITS))]
        wanted.extend(((code << _TS_BITS) | offsets).tolist())
    if wanted:
        drop = np.isin(row_keys, np.asarray(wanted, dtype=np.int64))
    return drop


def empty_frame() -> FeatureFrame:
    return from_rows([])


@dataclass(frozen=True)
class Block:
    """One series in columnar form: its key and two aligned arrays (POSIX seconds, values)."""

    entity_kind: str
    entity: str
    feature: str
    ts: FloatArray
    values: FloatArray


def from_blocks(blocks: Sequence[Block]) -> FeatureFrame:
    """A normalised frame from columnar series, equal to `normalize` of the same rows in order.

    The extractor's path: no per-row Python object is made, and the sort runs on integer codes.
    Later blocks win on a duplicate (ts, entity_kind, entity, feature), as in `normalize`.
    """
    present = [b for b in blocks if b.ts.size]
    if not present:
        return empty_frame()
    keys = sorted({(b.entity_kind, b.entity, b.feature) for b in present})
    rank = {key: i for i, key in enumerate(keys)}
    sizes = np.array([b.ts.size for b in present], dtype=np.int64)
    if any(b.values.size != b.ts.size for b in present):
        raise ValueError("a block's timestamps and values differ in length")
    ts = np.concatenate([np.asarray(b.ts, dtype=np.float64) for b in present])
    values = np.concatenate([np.asarray(b.values, dtype=np.float64) for b in present])
    codes = np.repeat(
        np.array([rank[(b.entity_kind, b.entity, b.feature)] for b in present], dtype=np.int64), sizes
    )
    finite = np.isfinite(values)
    if not finite.all():
        ts, values, codes = ts[finite], values[finite], codes[finite]
    order = np.lexsort((codes, ts))  # stable: equal (ts, key) rows keep their input order
    ts, values, codes = ts[order], values[order], codes[order]
    del order
    if ts.size > 1:
        last = np.ones(ts.size, dtype=bool)
        last[:-1] = (ts[1:] != ts[:-1]) | (codes[1:] != codes[:-1])
        if not last.all():
            ts, values, codes = ts[last], values[last], codes[last]
    columns: dict[str, Any] = {"ts": pd.to_datetime(ts, unit="s", utc=True)}
    for position, column in enumerate(KEY):
        labels = np.array([key[position] for key in keys], dtype=object)
        columns[column] = pd.Series(labels[codes], dtype=object).astype(str)
    columns["value"] = values
    frame = pd.DataFrame(columns)
    frame.attrs[NORMALIZED] = True
    return frame


def from_rows(rows: Iterable[Row]) -> FeatureFrame:
    """A normalised frame from (epoch seconds, entity_kind, entity, feature, value) tuples."""
    items = list(rows)
    frame = pd.DataFrame(
        {
            "ts": pd.to_datetime(np.array([r[0] for r in items], dtype=np.float64), unit="s", utc=True),
            "entity_kind": pd.Series([r[1] for r in items], dtype=object),
            "entity": pd.Series([r[2] for r in items], dtype=object),
            "feature": pd.Series([r[3] for r in items], dtype=object),
            "value": np.array([r[4] for r in items], dtype=np.float64),
        }
    )
    return normalize(frame)


def normalize(frame: FeatureFrame) -> FeatureFrame:
    """Check the columns, coerce dtypes, drop non-finite values, sort, and keep the last duplicate.

    The result is sorted by (ts, entity_kind, entity, feature) with a fresh index, so every
    consumer sees the same row order for the same content.
    """
    missing = [c for c in COLUMNS if c not in frame.columns]
    if missing:
        raise ValueError(
            f"a FeatureFrame needs the columns {', '.join(COLUMNS)}; missing {', '.join(missing)}"
        )
    out = frame.loc[:, list(COLUMNS)].copy()
    out["ts"] = pd.to_datetime(out["ts"], utc=True)
    for column in KEY:
        out[column] = out[column].astype(str)
    out["value"] = pd.to_numeric(out["value"], errors="coerce").astype(np.float64)
    out = out[np.isfinite(out["value"].to_numpy(dtype=np.float64))]
    out = out.sort_values(["ts", *KEY], kind="mergesort")
    out = out.drop_duplicates(subset=["ts", *KEY], keep="last")
    out = out.reset_index(drop=True)
    out.attrs[NORMALIZED] = True
    return out


def ensure_normalized(frame: FeatureFrame) -> FeatureFrame:
    """`frame` itself when `normalize` produced it (or a row subset of it), else `normalize(frame)`.

    The marker survives row filtering, which keeps a normalised frame normalised. The cheap checks
    (columns, dtypes, finite values, time order) catch frames built or concatenated by hand.
    Treat frames as immutable: a frame edited in place after `normalize` is not re-checked fully.
    """
    if (
        frame.attrs.get(NORMALIZED) is True
        and tuple(frame.columns) == COLUMNS
        and isinstance(frame["ts"].dtype, pd.DatetimeTZDtype)
        and str(frame["ts"].dtype.tz) == "UTC"
        and frame["value"].dtype == np.float64
        and bool(np.isfinite(frame["value"].to_numpy(dtype=np.float64)).all())
        and bool(frame["ts"].is_monotonic_increasing)
    ):
        return frame
    return normalize(frame)


_PER_SECOND: Final = {"s": 1.0, "ms": 1e3, "us": 1e6, "ns": 1e9}


def epoch_seconds(frame: FeatureFrame) -> FloatArray:
    """The `ts` column as POSIX seconds (float64), whatever the timestamp resolution."""
    if frame.empty:
        return np.empty(0, dtype=np.float64)
    column = frame["ts"]
    if isinstance(column.dtype, pd.DatetimeTZDtype):
        array: Any = column.array
        raw = np.asarray(array.asi8, dtype=np.int64)
        return raw.astype(np.float64) / _PER_SECOND[str(array.unit)]
    seconds = (pd.to_datetime(column, utc=True) - EPOCH).dt.total_seconds()
    return np.asarray(seconds.to_numpy(dtype=np.float64), dtype=np.float64)


def series(
    frame: FeatureFrame, features: Iterable[str] | None = None
) -> dict[SeriesKey, tuple[FloatArray, FloatArray]]:
    """Per (entity_kind, entity, feature): (epoch seconds, values), both sorted by time.

    `frame` must be normalised. `features` limits the result to those features.
    """
    if features is not None:
        wanted = set(features)
        frame = frame[frame["feature"].isin(wanted)]
    if frame.empty:
        return {}
    ts = epoch_seconds(frame)
    values = frame["value"].to_numpy(dtype=np.float64)
    # One integer per (entity_kind, entity, feature) from per-column codes: far cheaper than a
    # pandas groupby on three string columns, which matters at one evaluation per window.
    combined = np.zeros(len(frame), dtype=np.int64)
    labels: list[npt.NDArray[np.object_]] = []
    for column in KEY:
        codes, uniques = pd.factorize(frame[column].to_numpy(dtype=object))
        combined = combined * max(1, len(uniques)) + codes
        labels.append(np.asarray(uniques, dtype=object))
    order = np.lexsort((ts, combined))
    combined, ts, values = combined[order], ts[order], values[order]
    starts = np.flatnonzero(np.r_[True, combined[1:] != combined[:-1]])
    ends = np.r_[starts[1:], combined.size]
    radix = [max(1, len(u)) for u in labels]
    out: dict[SeriesKey, tuple[FloatArray, FloatArray]] = {}
    for start, end in zip(starts.tolist(), ends.tolist(), strict=True):
        code = int(combined[start])
        feature = labels[2][code % radix[2]]
        entity = labels[1][(code // radix[2]) % radix[1]]
        kind = labels[0][code // (radix[2] * radix[1])]
        out[(str(kind), str(entity), str(feature))] = (ts[start:end], values[start:end])
    return dict(sorted(out.items()))


def latest_ts(frame: FeatureFrame) -> float | None:
    """The frame's latest timestamp in POSIX seconds; None for an empty frame."""
    if frame.empty:
        return None
    return float(epoch_seconds(frame).max())


def iso(seconds: float) -> str:
    """POSIX seconds as `YYYY-MM-DDTHH:MM:SSZ` (fractions dropped). Formatted field by field:
    `strftime` costs about 18 µs a call on Windows, and a rollout context formats two per step."""
    d = datetime.fromtimestamp(seconds, UTC)
    return f"{d.year:04d}-{d.month:02d}-{d.day:02d}T{d.hour:02d}:{d.minute:02d}:{d.second:02d}Z"


def align_down(seconds: float, step: int) -> float:
    """The largest multiple of `step` that is at most `seconds`."""
    return float(np.floor(seconds / step) * step)


def concat(frames: Sequence[FeatureFrame]) -> FeatureFrame:
    """Several frames as one normalised frame (later frames win on duplicates)."""
    present = [f for f in frames if not f.empty]
    if not present:
        return empty_frame()
    return normalize(pd.concat(present, ignore_index=True))
