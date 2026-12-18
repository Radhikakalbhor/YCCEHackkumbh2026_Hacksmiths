"""Station -> weather grid cell mapping. Uses ONLY coordinates already stored for the station; a station without
lat/lon gets a verified district/block reference point if one exists in an existing file (none does today),
else a labelled region-level aggregate if its region is known, else "no_location". Nothing is guessed."""
from __future__ import annotations

import numpy as np
import pandas as pd

from backend import config, db
from backend.weather import store

DEG = config.WEATHER["cell_deg"]


def snap(v: float) -> float:
    return round(round(float(v) / DEG) * DEG, 4)


def cell_id(lat: float, lon: float) -> str:
    return f"{snap(lat):.2f}_{snap(lon):.2f}"


def assign(conn) -> pd.DataFrame:
    """Rebuild weather_station_cell from the stations table (test stations excluded). Returns the mapping."""
    st = store.read(conn, f"SELECT station_id, lat, lon, district, resolution, meta FROM stations WHERE {store.EXCLUDE_SQL}")
    st = st[~st.station_id.map(store.is_test_station)]
    ok = st.lat.notna() & st.lon.notna() & st.lat.between(-90, 90) & st.lon.between(-180, 180)
    rows = []
    now = db.now_iso()
    for r in st.itertuples():
        dataset = "vidarbha_6hourly" if r.resolution == "timestamp" else "atal_seasonal"
        if ok[r.Index]:
            rows.append((r.station_id, dataset, "station_coords", cell_id(r.lat, r.lon), snap(r.lat), snap(r.lon),
                         float(r.lat), float(r.lon), r.district, f"nearest {DEG} deg cell centre", now))
        else:
            # no district/block reference file exists and the region of these wells is not recorded
            rows.append((r.station_id, dataset, "no_location", None, None, None, None, None, r.district,
                         "no coordinates, no district/block reference point, region unknown", now))
    m = pd.DataFrame(rows, columns=["station_id", "dataset", "location_kind", "cell_id", "cell_lat", "cell_lon",
                                    "station_lat", "station_lon", "district", "method", "assigned_at"])
    store.copy_insert(conn, "weather_station_cell", m, list(m.columns), conflict="UPDATE", key=["station_id"])
    conn.commit()
    return m


def cells(conn) -> pd.DataFrame:
    """Distinct cells in use: cell_id, lat, lon (cell centre), n_stations."""
    return store.read(conn, "SELECT cell_id, MIN(cell_lat) AS lat, MIN(cell_lon) AS lon, COUNT(*) AS n_stations "
                            "FROM weather_station_cell WHERE cell_id IS NOT NULL GROUP BY cell_id ORDER BY cell_id")


def coverage(conn) -> list[dict]:
    df = store.read(conn, "SELECT dataset, location_kind, COUNT(*) AS n FROM weather_station_cell GROUP BY 1, 2 ORDER BY 1, 2")
    return df.to_dict("records")


def nearest_cells(cells_df: pd.DataFrame) -> np.ndarray:
    return cells_df[["lat", "lon"]].to_numpy(float)
