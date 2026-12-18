"""Swappable weather provider adapters. Each returns a long DataFrame with provenance:
   cell_id, date, variable, value, category, source, resolution, quality

Verified against official docs (2026-12-19):
- IMD gridded (imdlib 0.4.0, data from imdpune.gov.in): daily rainfall 0.25 deg (1901-, complete years only),
  daily Tmax/Tmin 1.0 deg (1951-). Category "observed" (gauge/station-interpolated grids).
- Open-Meteo Historical Weather API (https://archive-api.open-meteo.com/v1/archive): ERA5 0.25 deg / ERA5-Land 0.1 deg
  reanalysis, ~5 day delay; daily et0_fao_evapotranspiration; hourly soil_moisture_0_to_7cm. Category
  "reanalysis". CC BY 4.0, free tier non-commercial, < 10,000 calls/day, 5,000/h, 600/min; > 2 weeks or
  > 10 variables per location count as fractional extra calls.
- Open-Meteo Forecast API (https://api.open-meteo.com/v1/forecast): daily precipitation_sum,
  precipitation_probability_max, temperature_2m_max/min, et0_fao_evapotranspiration; forecast_days <= 16,
  past_days <= 92. Category "forecast" (past_days values are model analysis, labelled as such).
Nothing here invents values: a failed fetch returns an empty frame and the caller records the gap.
"""
from __future__ import annotations

import time
from pathlib import Path

import numpy as np
import pandas as pd
import requests

from backend import config

CACHE = config.ROOT / "data" / "weather_cache"
TIMEOUT = 60
UA = {"User-Agent": "neersetu-groundwater/1.0"}

IMD_VARS = {"rain": ("rain_mm", "IMD gridded rainfall (imdlib, imdpune.gov.in)", "0.25deg"),
            "tmax": ("tmax_c", "IMD gridded max temperature (imdlib, imdpune.gov.in)", "1.0deg"),
            "tmin": ("tmin_c", "IMD gridded min temperature (imdlib, imdpune.gov.in)", "1.0deg")}
IMD_MISSING = {"rain": -999.0, "tmax": 99.9, "tmin": 99.9}


def _get(url: str, params: dict) -> dict:
    """GET with timeout and exactly one retry (rate limit -> wait 65 s first)."""
    for attempt in (0, 1):
        try:
            r = requests.get(url, params=params, timeout=TIMEOUT, headers=UA)
            if r.status_code == 429 and attempt == 0:
                time.sleep(65)
                continue
            r.raise_for_status()
            return r.json()
        except requests.RequestException:
            if attempt == 1:
                raise
            time.sleep(5)
    raise RuntimeError("unreachable")


# ------------------------------------------------------------------ IMD gridded (observed)
def imd_download(var: str, years: list[int], log=print) -> dict:
    """Download yearly IMD grids into the cache (skip existing). Returns {year: 'ok'|'cached'|'failed: ...'}."""
    import imdlib
    d = CACHE / "imd" / var
    d.mkdir(parents=True, exist_ok=True)
    out = {}
    for y in years:
        if imd_file(var, y) is not None:
            out[y] = "cached"
            continue
        for attempt in (0, 1):
            try:
                imdlib.get_data(var, y, y, fn_format="yearwise", file_dir=str(d))
                out[y] = "ok" if imd_file(var, y) is not None else "failed: no file"
                break
            except Exception as e:  # noqa: BLE001
                out[y] = f"failed: {type(e).__name__}"
                if attempt == 0:
                    time.sleep(5)
        log(f"imd {var} {y}: {out[y]}")
    return out


def imd_file(var: str, y: int) -> Path | None:
    d = CACHE / "imd" / var
    for p in d.rglob("*"):
        if p.is_file() and p.stem == str(y) and p.suffix.lower() == ".grd" and p.stat().st_size > 0:
            return p
    return None


def imd_grid(var: str, y: int) -> tuple[np.ndarray, np.ndarray, pd.DatetimeIndex, np.ndarray] | None:
    """(lats, lons, dates, data[t, lat, lon]) from a cached yearly IMD file, missing -> NaN. None if not cached."""
    import imdlib
    p = imd_file(var, y)
    if p is None:
        return None
    ds = imdlib.open_data(var, y, y, "yearwise", str(p.parent)).get_xarray()
    da = ds[list(ds.data_vars)[0]]
    arr = da.values.astype("float64")
    arr[np.isclose(arr, IMD_MISSING[var])] = np.nan
    if var == "rain":
        arr[arr < 0] = np.nan
    lat = ds["lat"].values if "lat" in ds else ds["latitude"].values
    lon = ds["lon"].values if "lon" in ds else ds["longitude"].values
    return lat, lon, pd.DatetimeIndex(ds["time"].values), arr


def imd_cells(var: str, years: list[int], cells: pd.DataFrame) -> pd.DataFrame:
    """Daily values for each cell from the IMD grid node nearest to the cell centre (no interpolation).
    A node farther than half the grid step from the cell centre is not used (recorded as missing)."""
    col, src, res = IMD_VARS[var]
    step = 0.25 if var == "rain" else 1.0
    frames = []
    for y in years:
        g = imd_grid(var, y)
        if g is None:
            continue
        lat, lon, dates, arr = g
        for c in cells.itertuples():
            i, j = int(np.abs(lat - c.lat).argmin()), int(np.abs(lon - c.lon).argmin())
            if abs(lat[i] - c.lat) > step / 2 + 1e-6 or abs(lon[j] - c.lon) > step / 2 + 1e-6:
                continue
            v = arr[:, i, j]
            frames.append(pd.DataFrame({"cell_id": c.cell_id, "date": dates.date, "variable": col, "value": v,
                                        "category": "observed", "source": src, "resolution": f"daily/{res}",
                                        "quality": np.where(np.isnan(v), "MISSING", "OK"),
                                        "grid_lat": float(lat[i]), "grid_lon": float(lon[j])}))
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


# ------------------------------------------------------------------ Open-Meteo (reanalysis + forecast)
ARCHIVE = "https://archive-api.open-meteo.com/v1/archive"
FORECAST = "https://api.open-meteo.com/v1/forecast"


def openmeteo_archive(cells: pd.DataFrame, start: str, end: str, batch: int = 10, pause_s: float = 6.0,
                      log=print) -> tuple[pd.DataFrame, list[str]]:
    """Daily ET0 (daily variable) and soil moisture 0-7 cm (hourly -> daily mean) per cell centre. Batched
    multi-coordinate requests, one retry each. Returns (frame, failures)."""
    out, fails = [], []
    for k in range(0, len(cells), batch):
        b = cells.iloc[k:k + batch]
        p = {"latitude": ",".join(f"{x:.4f}" for x in b.lat), "longitude": ",".join(f"{x:.4f}" for x in b.lon),
             "start_date": start, "end_date": end, "timezone": "Asia/Kolkata",
             "daily": "et0_fao_evapotranspiration", "hourly": "soil_moisture_0_to_7cm"}
        try:
            js = _get(ARCHIVE, p)
        except Exception as e:  # noqa: BLE001
            fails.append(f"archive cells {list(b.cell_id)}: {type(e).__name__}")
            log(fails[-1])
            continue
        js = js if isinstance(js, list) else [js]
        for c, j in zip(b.itertuples(), js):
            d = j.get("daily", {})
            if d.get("time"):
                v = pd.to_numeric(pd.Series(d.get("et0_fao_evapotranspiration")), errors="coerce").to_numpy(float)
                out.append(pd.DataFrame({"cell_id": c.cell_id, "date": pd.to_datetime(d["time"]).date,
                                         "variable": "et0_mm", "value": v, "category": "reanalysis",
                                         "source": "Open-Meteo Historical API (ERA5/ERA5-Land), et0_fao_evapotranspiration",
                                         "resolution": "daily/0.1-0.25deg",
                                         "quality": np.where(np.isnan(v), "MISSING", "OK")}))
            h = j.get("hourly", {})
            if h.get("time"):
                s = pd.Series(pd.to_numeric(pd.Series(h.get("soil_moisture_0_to_7cm")), errors="coerce").to_numpy(float),
                              index=pd.to_datetime(h["time"]))
                g = s.groupby(s.index.date)
                mean, n = g.mean(), g.count()
                out.append(pd.DataFrame({"cell_id": c.cell_id, "date": mean.index, "variable": "soil_moisture_0_7cm",
                                         "value": mean.to_numpy(), "category": "reanalysis",
                                         "source": "Open-Meteo Historical API (ERA5-Land), soil_moisture_0_to_7cm hourly mean",
                                         "resolution": "daily/0.1deg",
                                         "quality": np.where(n.to_numpy() >= 20, "OK", np.where(n.to_numpy() > 0, "PARTIAL", "MISSING"))}))
        log(f"archive batch {k // batch + 1}/{-(-len(cells) // batch)} ok")
        time.sleep(pause_s)
    return (pd.concat(out, ignore_index=True) if out else pd.DataFrame()), fails


def openmeteo_forecast(cells: pd.DataFrame, past_days: int = 31, batch: int = 25, log=print) -> tuple[pd.DataFrame, list[str]]:
    """7-day forecast + past_days model analysis per cell centre."""
    out, fails = [], []
    today = pd.Timestamp.now(tz="Asia/Kolkata").date()
    for k in range(0, len(cells), batch):
        b = cells.iloc[k:k + batch]
        p = {"latitude": ",".join(f"{x:.4f}" for x in b.lat), "longitude": ",".join(f"{x:.4f}" for x in b.lon),
             "timezone": "Asia/Kolkata", "forecast_days": 7, "past_days": past_days,
             "daily": "precipitation_sum,precipitation_probability_max,temperature_2m_max,temperature_2m_min,"
                      "et0_fao_evapotranspiration",
             "current": "temperature_2m,precipitation"}
        try:
            js = _get(FORECAST, p)
        except Exception as e:  # noqa: BLE001
            fails.append(f"forecast cells {list(b.cell_id)}: {type(e).__name__}")
            log(fails[-1])
            continue
        js = js if isinstance(js, list) else [js]
        for c, j in zip(b.itertuples(), js):
            d = j.get("daily", {})
            if not d.get("time"):
                continue
            df = pd.DataFrame(d)
            df["date"] = pd.to_datetime(df.pop("time")).dt.date
            df["cell_id"] = c.cell_id
            df["kind"] = np.where(df.date < today, "past_analysis", np.where(df.date == today, "today", "forecast"))
            cur = j.get("current", {})
            df["current_temp_c"] = cur.get("temperature_2m")
            df["current_time"] = cur.get("time")
            out.append(df)
    return (pd.concat(out, ignore_index=True) if out else pd.DataFrame()), fails
