"""FeatureFrame helpers (data-formats §5): build, normalise and slice long-format frames.

A FeatureFrame is a pandas DataFrame with the columns `ts` (tz-aware UTC timestamps), `entity_kind`,
`entity`, `feature` and `value` (float64). `normalize` is the one place that enforces this: detectors
and masking call it, so a frame from PromQL, from a Parquet replay or from a test behaves the same.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from typing import Final

import numpy as np
import numpy.typing as npt
import pandas as pd

from kubepulse.runtime.types import FeatureFrame

COLUMNS: Final = ("ts", "entity_kind", "entity", "feature", "value")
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
        raise ValueError(f"a FeatureFrame needs the columns {', '.join(COLUMNS)}; missing {', '.join(missing)}")
    out = frame.loc[:, list(COLUMNS)].copy()
    out["ts"] = pd.to_datetime(out["ts"], utc=True)
    for column in KEY:
        out[column] = out[column].astype(str)
    out["value"] = pd.to_numeric(out["value"], errors="coerce").astype(np.float64)
    out = out[np.isfinite(out["value"].to_numpy(dtype=np.float64))]
    out = out.sort_values(["ts", *KEY], kind="mergesort")
    out = out.drop_duplicates(subset=["ts", *KEY], keep="last")
    return out.reset_index(drop=True)


def epoch_seconds(frame: FeatureFrame) -> FloatArray:
    """The `ts` column as POSIX seconds (float64), whatever the timestamp resolution."""
    if frame.empty:
        return np.empty(0, dtype=np.float64)
    seconds = (frame["ts"] - EPOCH).dt.total_seconds()
    return np.asarray(seconds.to_numpy(dtype=np.float64), dtype=np.float64)


def series(frame: FeatureFrame, features: Iterable[str] | None = None) -> dict[SeriesKey, tuple[FloatArray, FloatArray]]:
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
    out: dict[SeriesKey, tuple[FloatArray, FloatArray]] = {}
    for key, positions in frame.groupby(KEY, sort=True).indices.items():
        kind, entity, feature = (str(part) for part in key)
        index = np.asarray(positions)
        order = np.argsort(ts[index], kind="mergesort")
        out[(kind, entity, feature)] = (ts[index][order], values[index][order])
    return out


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
