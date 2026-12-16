"""FeatureFrame helpers (data-formats §5): build, normalise and slice long-format frames.

A FeatureFrame is a pandas DataFrame with the columns `ts` (tz-aware UTC timestamps), `entity_kind`,
`entity`, `feature` and `value` (float64). `normalize` is the one place that enforces this: detectors
and masking call it, so a frame from PromQL, from a Parquet replay or from a test behaves the same.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from typing import Any, Final

import numpy as np
import numpy.typing as npt
import pandas as pd

from kubepulse.runtime.types import FeatureFrame

COLUMNS: Final = ("ts", "entity_kind", "entity", "feature", "value")
NORMALIZED: Final = "kubepulse.normalized"  # attrs marker set by normalize()
KEY: Final = ["entity_kind", "entity", "feature"]
EPOCH: Final = pd.Timestamp(0, tz="UTC")

Row = tuple[float, str, str, str, float]  # (epoch seconds, entity_kind, entity, feature, value)
SeriesKey = tuple[str, str, str]  # (entity_kind, entity, feature)
FloatArray = npt.NDArray[np.float64]


def empty_frame() -> FeatureFrame:
    return from_rows([])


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
    """POSIX seconds as `YYYY-MM-DDTHH:MM:SSZ`."""
    return datetime.fromtimestamp(seconds, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def align_down(seconds: float, step: int) -> float:
    """The largest multiple of `step` that is at most `seconds`."""
    return float(np.floor(seconds / step) * step)


def concat(frames: Sequence[FeatureFrame]) -> FeatureFrame:
    """Several frames as one normalised frame (later frames win on duplicates)."""
    present = [f for f in frames if not f.empty]
    if not present:
        return empty_frame()
    return normalize(pd.concat(present, ignore_index=True))
