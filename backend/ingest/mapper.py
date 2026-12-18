"""Flexible schema mapping (§3.1): canonical columns, timestamp format and unit auto-detection.

Canonical output columns:
  station_id, timestamp (UTC, tz-aware), water_level_m, value_original, ts_original,
  [lat, lon, discharge, rainfall_mm]
plus a `MappingReport` describing every decision so it can be audited / overridden.
"""
from __future__ import annotations

import io
import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

SYNONYMS: dict[str, list[str]] = {
    "timestamp": ["timestamp", "datetime", "date_time", "time_stamp", "ts", "observation_time", "obs_time",
                  "data_time", "reading_time", "recorded_at", "measured_at", "time", "date", "dt", "epoch", "when",
                  "sampled_at", "observed_at", "logged_at"],
    "water_level": ["water_level", "waterlevel", "wl", "level", "gwl", "depth_to_water", "dtw", "depth",
                    "water_depth", "mbgl", "bgl", "swl", "static_water_level", "groundwater_level", "gw_level",
                    "head", "piezometric", "value", "reading", "measurement", "stage", "lvl", "wtd", "gw_depth"],
    "station_id": ["station_id", "stationid", "station", "station_code", "site_id", "site", "well_id", "well",
                   "dwlr_id", "sensor_id", "device_id", "id", "code", "location_id", "station_name", "name"],
    "lat": ["lat", "latitude", "y", "lat_dd"],
    "lon": ["lon", "lng", "long", "longitude", "x", "lon_dd"],
    "discharge": ["discharge", "flow", "q", "extraction", "pumping", "abstraction"],
    "rainfall_mm": ["rainfall", "rain", "precip", "precipitation", "rainfall_mm", "rf", "ppt"],
}
UNIT_TO_M = {"m": 1.0, "cm": 0.01, "mm": 0.001, "ft": 0.3048, "in": 0.0254}
_UNIT_PATTERNS = [("mm", r"(^|[^a-z])mm([^a-z]|$)|millimet"), ("cm", r"(^|[^a-z])cm([^a-z]|$)|centimet"),
                  ("ft", r"(^|[^a-z])(ft|feet|foot)([^a-z]|$)"), ("in", r"(^|[^a-z])(in|inch|inches)([^a-z]|$)"),
                  ("m", r"(^|[^a-z])(m|mbgl|bgl|meters?|metres?|mamsl|amsl)([^a-z]|$)")]
_ELEV_HINTS = re.compile(r"amsl|elev|altitude|rl\b|reduced_level|head|piezometric|msl")


@dataclass
class MappingReport:
    columns: dict[str, str | None] = field(default_factory=dict)
    timestamp_format: str = ""
    unit: str = "m"
    unit_source: str = ""
    level_kind: str = "depth"          # depth (mbgl, larger = deeper) | elevation (amsl, larger = shallower)
    sign_flipped: bool = False
    station_id_source: str = ""
    n_rows_in: int = 0
    n_rows_out: int = 0
    n_bad_timestamp: int = 0
    n_bad_value: int = 0
    resolution: str = "timestamp"      # timestamp (DWLR / dated readings) | seasonal (year + season, no dates)
    has_coordinates: bool = False
    status_counts: dict = field(default_factory=dict)
    flag_counts: dict = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _norm(c: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(c).strip().lower()).strip("_")


def _match(cols: list[str], canon: str, taken: set[str]) -> str | None:
    norm = {c: _norm(c) for c in cols if c not in taken}
    syns = SYNONYMS[canon]
    for s in syns:                                         # exact (normalised) match, priority by synonym order
        for c, n in norm.items():
            if n == s:
                return c
    for s in syns:                                         # token / prefix match, e.g. "water_level_m_bgl"
        if len(s) < 3:
            continue
        for c, n in norm.items():
            toks = n.split("_")
            if s in toks or n.startswith(s + "_") or ("_" in s and s in n):
                return c
    return None


def map_columns(df: pd.DataFrame, overrides: dict[str, str] | None = None) -> dict[str, str | None]:
    overrides = overrides or {}
    cols = list(df.columns)
    taken: set[str] = set(v for v in overrides.values() if v)
    out: dict[str, str | None] = {}
    for canon in ["timestamp", "water_level", "station_id", "lat", "lon", "discharge", "rainfall_mm"]:
        if canon in overrides:
            out[canon] = overrides[canon]
            continue
        c = _match(cols, canon, taken)
        if canon == "timestamp" and c is None:
            c = _timestamp_by_content(df, [k for k in cols if k not in taken])
        if canon == "water_level" and c is None:
            # fallback: the numeric column with most distinct values not otherwise mapped
            num = [k for k in cols if k not in taken and pd.to_numeric(df[k], errors="coerce").notna().mean() > 0.8]
            c = max(num, key=lambda k: df[k].nunique(), default=None)
        out[canon] = c
        if c:
            taken.add(c)
    # separate date + time columns
    if "timestamp" not in overrides and out["timestamp"] is not None and _norm(out["timestamp"]) in ("time", "date"):
        dcol = next((c for c in cols if _norm(c) == "date"), None)
        tcol = next((c for c in cols if _norm(c) in ("time", "hour", "time_of_day")), None)
        if dcol and tcol:
            out["timestamp"], out["time_part"] = dcol, tcol
    return out


def _timestamp_by_content(df: pd.DataFrame, cols: list[str]) -> str | None:
    """Fallback: the column whose values parse as datetimes (non-numeric strings) for > 90% of a sample."""
    best, score = None, 0.9
    for c in cols:
        s = df[c].dropna().astype(str).head(200)
        if s.empty or pd.to_numeric(s, errors="coerce").notna().mean() > 0.5:
            continue
        ok = max(pd.to_datetime(s, errors="coerce", format="mixed", dayfirst=d).notna().mean() for d in (True, False))
        if ok > score:
            best, score = c, ok
    return best


def parse_timestamps(s: pd.Series, date_part: pd.Series | None = None) -> tuple[pd.Series, str]:
    """Auto-detect epoch (s/ms/us/ns), Excel serial, ISO / day-first / month-first strings. Returns UTC series."""
    if date_part is not None:
        s = s.astype(str).str.strip() + " " + date_part.astype(str).str.strip()
    num = pd.to_numeric(s, errors="coerce")
    if num.notna().mean() > 0.95:
        med = float(num.median())
        for unit, lo, hi in [("s", 1e8, 1e10), ("ms", 1e11, 1e13), ("us", 1e14, 1e16), ("ns", 1e17, 1e19)]:
            if lo <= abs(med) < hi:
                return pd.to_datetime(num, unit=unit, utc=True, errors="coerce"), f"epoch_{unit}"
        if 20000 < med < 80000:                                  # Excel serial days
            return pd.to_datetime(num, unit="D", origin="1899-12-30", utc=True, errors="coerce"), "excel_serial"
    st = s.astype(str).str.strip()
    cands: list[tuple[str, pd.Series]] = []
    for name, kwargs in [("iso8601", {"format": "ISO8601"}), ("mixed_dayfirst", {"format": "mixed", "dayfirst": True}),
                         ("mixed_monthfirst", {"format": "mixed", "dayfirst": False})]:
        try:
            p = pd.to_datetime(st, utc=True, errors="coerce", **kwargs)
        except (ValueError, TypeError):
            continue
        cands.append((name, p))
    if not cands:
        return pd.Series(pd.NaT, index=s.index, dtype="datetime64[ns, UTC]"), "unparsed"

    def score(p: pd.Series) -> tuple:
        ok = p.notna().mean()
        d = p.dropna().diff().dropna()
        # prefer parses that are mostly monotonic and have a regular cadence
        mono = (d >= pd.Timedelta(0)).mean() if len(d) else 0
        reg = (d == d.mode().iloc[0]).mean() if len(d) else 0
        return (round(ok, 3), round(mono, 2), round(reg, 2))

    # day-first vs month-first ambiguity: if any field > 12 in the first slot, pandas resolves; else use score
    name, best = max(cands, key=lambda kv: score(kv[1]))
    return best, name


def detect_unit(col_name: str, values: pd.Series, level_kind: str) -> tuple[str, str]:
    n = _norm(col_name)
    for unit, pat in _UNIT_PATTERNS:
        if re.search(pat, n):
            return unit, "column_name"
    v = values.dropna().abs()
    if v.empty:
        return "m", "default"
    med = float(v.median())
    if level_kind == "depth":
        if med > 1500:
            return "mm", "magnitude"
        if med > 200:
            return "cm", "magnitude"
    return "m", "magnitude_default"


def detect_level_kind(col_name: str, values: pd.Series) -> tuple[str, bool]:
    """Return (kind, sign_flipped). Negative depths (e.g. '-12.3 m bgl') are flipped to positive."""
    n = _norm(col_name)
    v = values.dropna()
    if _ELEV_HINTS.search(n):
        return "elevation", False
    if len(v) and (v < 0).mean() > 0.9:
        return "depth", True
    return "depth", False


def read_any(content: bytes | str | Path, filename: str = "") -> pd.DataFrame:
    """Read CSV / TSV / JSON / JSON-lines / Excel content into a flat DataFrame."""
    if isinstance(content, Path) or (isinstance(content, str) and Path(content).exists() and len(content) < 1024):
        p = Path(content)
        filename = filename or p.name
        content = p.read_bytes()
    raw = content.encode() if isinstance(content, str) else content
    name = filename.lower()
    if name.endswith((".xlsx", ".xls")):
        return pd.read_excel(io.BytesIO(raw))
    text = raw.decode("utf-8-sig", errors="replace").strip()
    if name.endswith((".json", ".jsonl", ".ndjson")) or text[:1] in "[{":
        return records_to_frame(_parse_json_text(text))
    return pd.read_csv(io.StringIO(text), sep=None, engine="python")


def _parse_json_text(text: str) -> Any:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return [json.loads(line) for line in text.splitlines() if line.strip()]


def records_to_frame(obj: Any) -> pd.DataFrame:
    """Flatten common JSON shapes: list of records; {data|records|readings: [...]};
    {stations: [{id, lat, lon, readings: [...]}]}; {station_id: [...]} dict-of-lists."""
    if isinstance(obj, dict):
        for k in ("data", "records", "readings", "observations", "items", "results"):
            if isinstance(obj.get(k), list):
                meta = {kk: vv for kk, vv in obj.items() if not isinstance(vv, (list, dict))}
                df = records_to_frame(obj[k])
                for kk, vv in meta.items():
                    if kk not in df.columns:
                        df[kk] = vv
                return df
        if isinstance(obj.get("stations"), list):
            return records_to_frame(obj["stations"])
        if obj and all(isinstance(v, list) for v in obj.values()):
            if len({len(v) for v in obj.values()}) == 1 and not any(isinstance(x, dict) for v in obj.values() for x in v):
                return pd.DataFrame(obj)
            frames = [records_to_frame(v).assign(station_id=k) for k, v in obj.items()]
            return pd.concat(frames, ignore_index=True)
        obj = [obj]
    if not isinstance(obj, list):
        raise ValueError("unsupported JSON payload")
    nested_key = None
    if obj and isinstance(obj[0], dict):
        nested_key = next((k for k, v in obj[0].items() if isinstance(v, list) and v and isinstance(v[0], dict)), None)
    if nested_key:
        meta = [k for k, v in obj[0].items() if not isinstance(v, (list, dict))]
        return pd.json_normalize(obj, record_path=nested_key, meta=meta, errors="ignore", record_prefix="")
    return pd.json_normalize(obj)


def normalize(df: pd.DataFrame, default_station: str = "station_0",
              overrides: dict[str, str] | None = None,
              unit_override: str | None = None) -> tuple[pd.DataFrame, MappingReport]:
    rep = MappingReport(n_rows_in=len(df))
    df = df.copy()
    df.columns = [str(c) for c in df.columns]
    cols = map_columns(df, overrides)
    rep.columns = {k: v for k, v in cols.items()}
    if cols["timestamp"] is None and "timestamp" not in (overrides or {}):
        sch = detect_seasonal(df, overrides)
        if sch is not None:
            return normalize_seasonal(df, sch, default_station, unit_override)
    if cols["timestamp"] is None or cols["water_level"] is None:
        raise ValueError(f"could not identify timestamp/water_level columns in {list(df.columns)}")

    tpart = df[cols["time_part"]] if cols.get("time_part") else None
    ts, rep.timestamp_format = parse_timestamps(df[cols["timestamp"]], tpart)
    vals = pd.to_numeric(df[cols["water_level"]].astype(str).str.replace(",", ".", regex=False)
                         .str.extract(r"(-?\d+(?:\.\d+)?(?:[eE]-?\d+)?)")[0], errors="coerce")
    rep.level_kind, rep.sign_flipped = detect_level_kind(cols["water_level"], vals)
    if rep.sign_flipped:
        vals = -vals
        rep.notes.append("negative depths flipped to positive mbgl")
    if unit_override:
        rep.unit, rep.unit_source = unit_override, "override"
    else:
        rep.unit, rep.unit_source = detect_unit(cols["water_level"], vals, rep.level_kind)
    out = pd.DataFrame({
        "timestamp": ts,
        "water_level_m": vals * UNIT_TO_M[rep.unit],
        "value_original": pd.to_numeric(df[cols["water_level"]], errors="coerce"),
        "ts_original": df[cols["timestamp"]].astype(str),
    })
    if cols["station_id"] is not None:
        out["station_id"] = df[cols["station_id"]].astype(str).str.strip()
        rep.station_id_source = cols["station_id"]
    else:
        out["station_id"] = default_station
        rep.station_id_source = "default"
    for c in ("lat", "lon", "discharge", "rainfall_mm"):
        if cols.get(c) is not None:
            out[c] = pd.to_numeric(df[cols[c]], errors="coerce")
    if "lat" in out and not out["lat"].dropna().between(-90, 90).all():
        out = out.drop(columns=["lat", "lon"], errors="ignore")
        rep.notes.append("lat/lon out of range; dropped")
    rep.n_bad_timestamp = int(out.timestamp.isna().sum())
    rep.n_bad_value = int(out.water_level_m.isna().sum())
    out = out[out.timestamp.notna()].reset_index(drop=True)   # NaN values are kept: they are evidence of gaps
    rep.n_rows_out = len(out)
    rep.has_coordinates = bool("lat" in out and out["lat"].notna().any())
    return out, rep


# ---------------------------------------------------------------- seasonal (year + season) schema
_YEAR_NAMES = ("year", "yr", "water_year", "obs_year", "survey_year", "yyyy")
_SEASON_NAMES = ("season", "period", "monsoon", "season_name", "survey", "survey_season", "round")
_STATUS_NAMES = ("status", "remark", "remarks", "flag", "quality", "condition", "well_status", "qc", "obs_status")
_ROW_KEY_NAMES = ("source_row", "row", "row_id", "row_no", "sr_no", "s_no", "sno", "serial", "serial_no", "well_no",
                  "index")


def canonical_season(v: Any) -> str | None:
    from backend import config
    n = _norm(v)
    for canon, aliases in config.SEASON_ALIASES.items():
        if n in aliases:
            return canon
    return None


def detect_seasonal(df: pd.DataFrame, overrides: dict[str, str] | None = None) -> dict | None:
    """A year column + a season column (values like pre/post/monsoon/rabi) + a depth column, and no timestamp."""
    ov = overrides or {}
    cols = list(df.columns)
    norm = {c: _norm(c) for c in cols}

    def by_name(names):
        return next((c for c in cols if norm[c] in names), None)

    year = ov.get("year") or by_name(_YEAR_NAMES)
    if year is None or pd.to_numeric(df[year], errors="coerce").between(1900, 2100).mean() < 0.95:
        return None
    season = ov.get("season") or by_name(_SEASON_NAMES)
    if season is None:                                   # by content: >90% of values are known season labels
        season = next((c for c in cols if c != year and df[c].dropna().astype(str).head(500).map(canonical_season)
                       .notna().mean() > 0.9), None)
    if season is None:
        return None
    taken = {year, season}
    status = ov.get("status") or next((c for c in cols if norm[c] in _STATUS_NAMES and c not in taken), None)
    if status:
        taken.add(status)
    level = ov.get("water_level") or _match(cols, "water_level", taken)
    if level is None:
        return None
    taken.add(level)
    key = ov.get("station_id") or _match(cols, "station_id", taken)
    key_kind = "station_id"
    if key is None:
        key = next((c for c in cols if norm[c] in _ROW_KEY_NAMES and c not in taken), None)
        key_kind = "row_key"
    if key is not None and df.duplicated([key, year, season]).any():
        key, key_kind = None, "none"                     # not a per-well key: (key, year, season) must be unique
    if key:
        taken.add(key)
    lat = _match(cols, "lat", taken)
    lon = _match(cols, "lon", taken | ({lat} if lat else set()))
    return {"year": year, "season": season, "water_level": level, "status": status, "key": key,
            "key_kind": key_kind if key else "none", "lat": lat, "lon": lon}


def season_period(year: int, season: str) -> tuple[str, str]:
    """Nominal [start, end] dates of a survey season (config.SEASONS). Not an observation timestamp."""
    from backend import config
    s = config.SEASONS[season]
    y = int(year) + s["year_offset"]
    return f"{y:04d}-{s['start']}", f"{y:04d}-{s['end']}"


def normalize_seasonal(df: pd.DataFrame, sch: dict, default_station: str = "dataset",
                       unit_override: str | None = None) -> tuple[pd.DataFrame, MappingReport]:
    """Seasonal rows → canonical frame (one row per station × year × season). Raw values are kept as given;
    nothing is interpolated and no dates or coordinates are invented."""
    from backend import config
    rep = MappingReport(n_rows_in=len(df), resolution="seasonal", timestamp_format="year+season (nominal period)")
    rep.columns = {k: v for k, v in sch.items() if k != "key_kind"}
    seasons = df[sch["season"]].map(canonical_season)
    bad = df.loc[seasons.isna(), sch["season"]].astype(str).unique().tolist()
    if bad:
        raise ValueError(f"unrecognised season labels {bad[:10]} in column '{sch['season']}' "
                         f"(known: {sorted(config.SEASONS)}; aliases in config.SEASON_ALIASES)")
    raw_vals = df[sch["water_level"]]
    vals = pd.to_numeric(raw_vals.astype(str).str.replace(",", ".", regex=False)
                         .str.extract(r"(-?\d+(?:\.\d+)?(?:[eE]-?\d+)?)")[0], errors="coerce")
    rep.level_kind, rep.sign_flipped = detect_level_kind(sch["water_level"], vals)
    if rep.sign_flipped:
        vals = -vals
        rep.notes.append("negative depths flipped to positive mbgl")
    rep.unit, rep.unit_source = (unit_override, "override") if unit_override else \
        detect_unit(sch["water_level"], vals, rep.level_kind)
    years = pd.to_numeric(df[sch["year"]], errors="coerce").astype("Int64")
    if sch["status"]:
        status = df[sch["status"]].astype(str).str.strip()
        flags = status.map(lambda s: config.STATUS_FLAGS.get(_norm(s), "UNKNOWN_STATUS"))
    else:
        status = pd.Series([None] * len(df), index=df.index, dtype=object)
        flags = pd.Series("OK", index=df.index)
    flags = flags.where(~(flags.eq("OK") & vals.isna()), "MISSING")          # "measured" but no number
    if sch["key"]:
        sid = df[sch["key"]].astype(str).str.strip()
        if sch["key_kind"] == "row_key":
            sid = default_station + "-r" + sid
            rep.notes.append(f"no station code: wells keyed by '{sch['key']}' (row index of the source table), "
                             f"ids '{default_station}-r<{sch['key']}>'")
        rep.station_id_source = f"{sch['key']} ({sch['key_kind']})"
    else:
        sid = pd.Series(default_station, index=df.index)
        rep.station_id_source = "default (dataset-level series)"
        rep.notes.append("no station key: all rows ingested as one dataset-level series")
    per = [season_period(y, s) if pd.notna(y) else (None, None) for y, s in zip(years, seasons)]
    out = pd.DataFrame({
        "station_id": sid.to_numpy(), "year": years.to_numpy(), "season": seasons.to_numpy(),
        "period_start": [p[0] for p in per], "period_end": [p[1] for p in per],
        "water_level_m": (vals * UNIT_TO_M[rep.unit]).to_numpy(),
        "value_original": vals.to_numpy(), "ts_original": (df[sch["year"]].astype(str) + " " +
                                                         df[sch["season"]].astype(str)).to_numpy(),
        "status_original": status.to_numpy(), "quality_flag": flags.to_numpy(),
        "key_original": (df[sch["key"]].astype(str).to_numpy() if sch["key"] else None),
    })
    for c in ("lat", "lon"):
        if sch.get(c):
            out[c] = pd.to_numeric(df[sch[c]], errors="coerce").to_numpy()
    if "lat" in out and not (out["lat"].dropna().between(-90, 90).all() and out["lon"].dropna().between(-180, 180).all()):
        out = out.drop(columns=["lat", "lon"])
        rep.notes.append("lat/lon out of range; dropped")
    rep.has_coordinates = bool("lat" in out and out["lat"].notna().any())
    if not rep.has_coordinates:
        rep.notes.append("no station coordinates in file: stations are not placed on the map")
    rep.n_bad_timestamp = int(out.year.isna().sum())
    rep.n_bad_value = int(out.water_level_m.isna().sum())
    out = out[out.year.notna()].reset_index(drop=True)
    rep.n_rows_out = len(out)
    rep.status_counts = {str(k): int(v) for k, v in status.value_counts(dropna=False).items()} if sch["status"] else {}
    rep.flag_counts = {str(k): int(v) for k, v in out.quality_flag.value_counts().items()}
    return out, rep


def detect_cadence_s(ts: pd.Series) -> int:
    d = pd.Series(ts).dropna().sort_values().diff().dt.total_seconds()
    d = d[d > 0]
    if d.empty:
        return 6 * 3600
    return int(round(float(d.median())))
