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
    return out, rep


def detect_cadence_s(ts: pd.Series) -> int:
    d = pd.Series(ts).dropna().sort_values().diff().dt.total_seconds()
    d = d[d > 0]
    if d.empty:
        return 6 * 3600
    return int(round(float(d.median())))
