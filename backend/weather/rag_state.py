"""Weather fields for the RAG structured-state query, read from precomputed tables (small indexed reads).
Values are discretised (like the other State fields) so equal conditions share a cached answer."""
from __future__ import annotations

import json


def weather_fields(conn, station_id: str) -> dict:
    try:
        row = conn.execute("SELECT cell_id FROM weather_station_cell WHERE station_id=?", (station_id,)).fetchone()
        if not row or row[0] is None:
            return {}
        cid = row[0]
        ind = dict(conn.execute("SELECT DISTINCT ON (indicator) indicator, value FROM weather_indicators WHERE cell_id=? "
                                "AND quality <> 'MISSING' ORDER BY indicator, as_of DESC", (cid,)).fetchall())
        ws = conn.execute("SELECT payload FROM weather_gw_analytics WHERE scope='station' AND key=? AND "
                          "analysis='weather_stress'", (station_id,)).fetchone()
    except Exception:  # noqa: BLE001 - weather is optional context; never block a recommendation
        return {}
    out = {}
    d = ind.get("season_rain_deficit_pct")
    if d is not None:
        out["rain_deficit_pct"] = -20.0 if -60 < d <= -20 else (-60.0 if d <= -60 else None)
    cdd = ind.get("consecutive_dry_days")
    if cdd is not None and cdd >= 15:
        out["dry_spell_days"] = 15
    hd = ind.get("heat_days_30d")
    if hd is not None and hd >= 3:
        out["heat_days_7d"] = 3
    if ws:
        out["weather_stress"] = json.loads(ws[0]).get("modifier")
    return {k: v for k, v in out.items() if v is not None}
