"""Panel preparation + leakage-safe temporal splitting (§3.4).

Panel: one row per (station_id, date) at daily resolution with columns
  depth (m bgl, QC-clean), rainfall_mm[, et_mm, temp_c][, lat, lon]
Rules enforced here (raise LeakageError on violation):
  * splits are by time only; no shuffling anywhere
  * an embargo >= horizon separates train/dev/test: a training sample's TARGET date must be < dev start - embargo
  * rolling-origin folds are expanding windows, each with the same embargo
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

HORIZONS = {"7d": 7, "1m": 30, "6m": 182}


class LeakageError(AssertionError):
    pass


def to_panel(df: pd.DataFrame, value_col: str = "depth") -> pd.DataFrame:
    """Any-cadence long frame (station_id, timestamp, value[, rainfall_mm, et_mm, temp_c, lat, lon]) → daily panel."""
    d = df.copy()
    d["date"] = pd.to_datetime(d["timestamp"], utc=True).dt.floor("D")
    agg = {value_col: "mean"}
    for c in ("rainfall_mm", "et_mm"):
        if c in d:
            agg[c] = lambda s: s.sum(min_count=1)
    for c in ("temp_c", "lat", "lon"):
        if c in d:
            agg[c] = "mean"
    out = []
    for sid, g in d.groupby("station_id", sort=False):
        a = g.groupby("date").agg(agg)
        a = a.reindex(pd.date_range(a.index.min(), a.index.max(), freq="D", tz="UTC"))
        for c in ("lat", "lon"):
            if c in a:
                a[c] = a[c].ffill().bfill()
        a.index.name = "date"
        out.append(a.reset_index().assign(station_id=str(sid)))
    p = pd.concat(out, ignore_index=True).rename(columns={value_col: "depth"})
    return p.sort_values(["station_id", "date"]).reset_index(drop=True)


@dataclass(frozen=True)
class Split:
    train_end: pd.Timestamp      # last origin date allowed in train is train_end - embargo (target <= train_end)
    dev_start: pd.Timestamp
    dev_end: pd.Timestamp
    test_start: pd.Timestamp
    embargo_days: int

    def masks(self, origin: pd.Series, horizon_days: int) -> dict[str, np.ndarray]:
        target = origin + pd.Timedelta(days=horizon_days)
        tr = (target <= self.train_end).to_numpy()                     # target must be observed before the embargo
        dv = ((origin >= self.dev_start) & (target <= self.dev_end)).to_numpy()
        te = (origin >= self.test_start).to_numpy()
        return {"train": tr, "dev": dv, "test": te}


def temporal_split(dates: pd.Series, horizon_days: int, frac=(0.6, 0.2), embargo_days: int | None = None) -> Split:
    """Train / dev / blind-test by time with an embargo >= horizon between consecutive blocks."""
    emb = max(horizon_days, embargo_days or 0)
    d0, d1 = dates.min(), dates.max()
    span = (d1 - d0).days
    train_end = d0 + pd.Timedelta(days=int(span * frac[0]))
    dev_start = train_end + pd.Timedelta(days=emb)
    dev_end = d0 + pd.Timedelta(days=int(span * (frac[0] + frac[1])))
    test_start = dev_end + pd.Timedelta(days=emb)
    s = Split(train_end, dev_start, dev_end, test_start, emb)
    check_split(s, horizon_days)
    return s


def check_split(s: Split, horizon_days: int) -> None:
    if s.embargo_days < horizon_days:
        raise LeakageError(f"embargo {s.embargo_days}d < horizon {horizon_days}d")
    if (s.dev_start - s.train_end).days < horizon_days or (s.test_start - s.dev_end).days < horizon_days:
        raise LeakageError("gap between blocks shorter than horizon")
    if not (s.train_end < s.dev_start < s.dev_end < s.test_start):
        raise LeakageError("blocks not in temporal order")


def rolling_origin(dates: pd.Series, horizon_days: int, n_folds: int = 4, min_train_frac: float = 0.4,
                   test_days: int | None = None) -> list[Split]:
    """Expanding-window backtest folds; each fold = (train up to T, embargo, test window)."""
    d0, d1 = dates.min(), dates.max()
    span = (d1 - d0).days
    test_days = test_days or max(horizon_days, int(span * (1 - min_train_frac) / n_folds) - horizon_days)
    folds = []
    for k in range(n_folds):
        train_end = d0 + pd.Timedelta(days=int(span * min_train_frac) + k * (test_days + horizon_days))
        test_start = train_end + pd.Timedelta(days=horizon_days)
        test_end = test_start + pd.Timedelta(days=test_days)
        if test_end + pd.Timedelta(days=horizon_days) > d1 + pd.Timedelta(days=1):
            break
        s = Split(train_end, test_start, test_end, test_start, horizon_days)
        check_split(Split(train_end, test_start, test_end, test_end + pd.Timedelta(days=horizon_days),
                          horizon_days), horizon_days)
        folds.append(s)
    return folds


def assert_no_future(feature_max_ts: pd.Series, origin: pd.Series) -> None:
    """CI guard: no feature may be computed from data after its forecast origin."""
    bad = (feature_max_ts > origin).to_numpy()
    if bad.any():
        raise LeakageError(f"{int(bad.sum())} feature rows use data after the forecast origin")
