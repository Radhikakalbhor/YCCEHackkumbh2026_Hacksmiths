# Dataset Import Report — NeerSetu (Supabase PostgreSQL)

All three CSV datasets in `datasets/` were inspected, schema-mapped, imported into dedicated Supabase PostgreSQL tables via Alembic migration (`0002_dataset_tables`) and `scripts/import_datasets.py`, and validated against the original files.

## 1. Summary Table

| Original CSV Filename | Supabase Table | Original Rows | Imported Rows | Rejected | Duplicate Keys | Missing Values | Status |
|---|---|---:|---:|---:|---:|---:|---|
| `cleaned-atal-levels - Copy.csv` | `atal_seasonal_levels` | 85,632 | 85,632 | 0 | 0 on `(source_row, year, season)` | `depth_m`: 31,165 | Success |
| `vidarbha_stations_with_coordinates - Copy.csv` | `vidarbha_stations` | 217 | 217 | 0 | 1 `Station` name (`Linga_2` in Nagpur & Amravati) | `rl_msl`: 3 | Success |
| `vidarbha_groundwater_6_hourly_2021_2025 - Copy.csv` | `vidarbha_groundwater_6hourly` | 667,572 | 667,572 | 0 | 2,023 `(Station, Data Acquisition Time)` pairs; 0 on `sl_no` | `rl_msl`: 11,785; `groundwater_level_m`: 6 | Success |

**Total imported:** **753,421 rows** across 3 tables. Zero records rejected. Original CSV files were not modified.

---

## 2. Dataset Details

### A. `cleaned-atal-levels - Copy.csv` → `atal_seasonal_levels`
- **What it contains:** Seasonal manual groundwater depth surveys across 5,352 wells (`source_row` 1–5488), spanning `year` 2015–2022 (`pre` and `post` monsoon).
- **Columns & PostgreSQL types:**
  - `source_row INTEGER NOT NULL`
  - `year INTEGER NOT NULL`
  - `season TEXT NOT NULL`
  - `depth_m DOUBLE PRECISION` (0.0 to 268.2 m; 31,165 NULLs for `missing`/`dry`/`damage`/etc.)
  - `status TEXT NOT NULL` (12 values: `measured`, `missing`, `dry`, `exceeds_well_depth`, `na`, `damage`, `filled up`, `collapsed`, `abandoned`, `negative`, `closed`, `buried`)
  - **Primary Key:** `(source_row, year, season)`
  - **Indexes:** `ix_atal_year_season`, `ix_atal_status`

### B. `vidarbha_stations_with_coordinates - Copy.csv` → `vidarbha_stations`
- **What it contains:** Metadata and coordinates for 217 groundwater monitoring stations across 10 districts in Maharashtra (Vidarbha).
- **Key finding:** `Station` name `Linga_2` appears twice (District `Nagpur`, LGD 484, lat `21.256630`, lon `78.63150`, `RL_MSL` `420.0`; and District `Amravati`, LGD 468, lat `21.524197`, lon `78.42929`, `RL_MSL` `451.0`). Using `UNIQUE (station, district_lgd_code, latitude, longitude)` with `id BIGSERIAL PRIMARY KEY` preserved all 217 rows.
- **Columns & PostgreSQL types:** `id BIGSERIAL PRIMARY KEY`, `station TEXT`, `agency TEXT`, `state TEXT`, `district_lgd_code INTEGER`, `district TEXT`, `tehsil TEXT`, `block TEXT`, `village TEXT`, `latitude DOUBLE PRECISION`, `longitude DOUBLE PRECISION`, `rl_msl DOUBLE PRECISION` (3 NULLs), `basin TEXT`, `river TEXT`.

### C. `vidarbha_groundwater_6_hourly_2021_2025 - Copy.csv` → `vidarbha_groundwater_6hourly`
- **What it contains:** 6-hourly DWLR telemetry readings across 216 distinct station names and 10 Vidarbha districts, spanning `2022-12-19 00:00:00+00` to `2025-12-31 18:00:00+00` (parsed from `DD-MM-YYYY HH:MM`).
- **Cleaning & transformations:**
  - `Data Acquisition Time` parsed from `%d-%m-%Y %H:%M` into `acquired_at TIMESTAMPTZ NOT NULL`; original string preserved in `acquired_at_raw TEXT NOT NULL`.
  - `State LGD Code` and `District LGD Code` cast from float to `INTEGER`.
  - Raw `groundwater_level_m` values (-89.1 to 992.0 m, 6 NULLs) preserved as-is so NeerSetu's QC engine can flag spikes/anomalies.
  - `sl_no BIGINT PRIMARY KEY` preserves all 667,572 rows (including the 2,023 `(Station, Data Acquisition Time)` pairs such as `Linga_2` across Nagpur/Amravati).
- **Indexes:** `ix_vidarbha_gw_station_time`, `ix_vidarbha_gw_district_time`, `ix_vidarbha_gw_time`.

---

## 3. Connection to NeerSetu Application

- **`backend/db.py`:** Added `atal_seasonal_levels`, `vidarbha_stations`, and `vidarbha_groundwater_6hourly` to `read_table()` (enabling `duck_query()` and analytics) and added `load_vidarbha_station_series(conn, station, district=None)` to return 6-hourly telemetry in NeerSetu's normalized QC/analytics DataFrame format.
- **`backend/api/main.py`:**
  - Extended `GET /summary` with `datasets` row counts.
  - Added role-gated endpoints (`view_map`): `GET /datasets/summary`, `GET /datasets/vidarbha/stations`, `GET /datasets/vidarbha/series`, and `GET /datasets/atal/levels`.

---

## 4. Remaining Notes

- None of the three CSVs include rainfall or weather columns; rainfall-coupled analytics require separate rainfall data (e.g., via `/upload` or `/ingest`).
- ML models were **not** retrained on these new datasets; existing pre-trained QC/forecast models remain active.
