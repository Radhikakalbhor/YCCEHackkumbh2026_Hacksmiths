# NeerSetu — Complete Project Documentation (PPT Preparation Guide)

**Repository:** https://github.com/Radhikakalbhor/YCCEHackkumbh2026_Hacksmiths  
**Document Purpose:** Self-contained technical and product reference for preparing the final hackathon presentation without repeatedly reading source code.  
**Source of Truth:** Current implemented codebase (verified 2026-12-19), Supabase PostgreSQL live query outputs, `EVAL_REPORT.md`, `DATASET_IMPORT_REPORT.md`, `LIMITATIONS.md`, `requirements.txt`, and `frontend/package.json`.  
**Security Note:** No credentials, passwords, API keys, or tokens are included in this document.

---

## 1. Project Overview

**NeerSetu** (meaning *"Water Bridge"*) is an integrated groundwater monitoring, quality control (QC), multi-horizon forecasting, and crisis decision-support platform designed for India’s groundwater context—with primary monitoring focus on **Maharashtra (Vidarbha region, including Nagpur, Amravati, Akola, Wardha, Yavatmal, Chandrapur, Bhandara, Gondia, Washim, and Gadchiroli)**.

It connects **raw Digital Water Level Recorder (DWLR) telemetry** and **seasonal manual well surveys** to:
- Automated multi-layer data validation and sensor fault detection,
- Fault-versus-true-depletion discrimination,
- Groundwater trend and seasonal recovery analytics,
- Multi-horizon forecasting (7-day, 1-month, 6-month) with uncertainty bands,
- Alerting strictly on QC-validated readings,
- Grounded, citation-verified policy recommendations via Retrieval-Augmented Generation (RAG),
- Farmer-friendly multilingual Q&A (`Ask NeerSetu`) in English, Hindi, and Chhattisgarhi, and
- Role-based governance workflows tracking interventions from **Alert → Outcome**.

**Target Users & Stakeholders:**
- **Policymakers:** District/state risk overview, open alert counts, intervention outcomes, PDF briefs.
- **Researchers:** QC events, raw vs. cleaned series, model benchmarks, AI groundwater assistant, CSV exports.
- **Water Managers:** Alert triage, grounded decision support, field officer ticket assignment, outcome closure.
- **Field Officers:** Mobile-first Progressive Web App (PWA) for GPS-tagged site reports with photo uploads and offline queuing.
- **Administrators (`ADMIN`):** Full cross-role visibility, user management, and audit log access.

---

## 2. Problem Statement

Groundwater management in India faces five compounding operational failures:
1. **Sensor Errors & Unreliable Readings:** Automated DWLR sensors routinely produce spikes, flatlines (stuck floats/transducers), gradual calibration drift, sudden step offsets, duplicate timestamps, and transmission gaps. Treating faulty readings as real causes false drought alarms and wastes field resources.
2. **Distinguishing Faults from True Depletion:** A single well showing a falling water level could be either a drifting sensor or real over-extraction. Without comparing spatial neighbors and rainfall context, agencies cannot reliably tell the difference.
3. **Lack of Actionable Short- & Medium-Term Forecasting:** Monitoring portals show historical levels, not 7-day, 1-month, or 6-month projections with statistically calibrated uncertainty intervals.
4. **Disconnected Systems & Slow Response Loops:** Data collection, policy guidelines, field inspections, and outcome verification live in separate PDFs, spreadsheets, and portals—making it hard to prove whether a recharge intervention actually improved water levels.
5. **Language & Accessibility Barriers:** Technical dashboards and English-only reports are difficult for local water managers, farmers, and rural stakeholders to interpret.

---

## 3. Proposed Solution

NeerSetu provides a **single, end-to-end, QC-first groundwater platform** where:
- **Raw data is immutable** (enforced at the database level via PostgreSQL `BEFORE UPDATE/DELETE` triggers).
- **Every alert and forecast uses only QC-validated readings** (sensor faults, gaps, and provisional flags are excluded).
- **AI recommendations are strictly grounded** in indexed official policy PDFs with `[doc, page]` citation verification, refusing to answer when evidence is missing.
- **Intervention closure is data-driven**, requiring post-intervention QC-validated groundwater observations to compute pre-alert vs. post-report slopes.

---

## 4. Objectives

1. Ingest heterogeneous groundwater files (CSV, Excel, JSON) and streams with automatic column, unit, and timestamp normalization.
2. Validate incoming data causally (no future leakage) through rules (L1), statistics (L2), Isolation Forest (L3), and a fault-vs-depletion discriminator.
3. Quantify water-table trends (Theil–Sen slopes), seasonal monsoon recovery, and statistical risk—honestly flagging missing inputs such as rainfall or extraction volumes.
4. Provide 7-day, 1-month, and 6-month forecasts with split-conformal 90% prediction intervals and per-station model benchmarking across 6 algorithms.
5. Close the governance loop from automated alert detection to cited policy recommendations, field officer GPS/photo reporting, and slope-based outcome verification.
6. Keep the platform usable offline/low-connectivity where possible (cached local embeddings, local Ollama LLM with extractive fallback, offline alert templates, officer report queuing).

---

## 5. Complete System Architecture

```mermaid
flowchart LR
    A["DWLR Files / Streams<br/>(CSV, XLSX, JSON, WS, Replay)"] --> B["Ingestion & Mapper<br/>(backend/ingest)"]
    B --> C["Supabase PostgreSQL<br/>(Immutable Raw Tables)"]
    C --> D["3-Layer QC + Discriminator<br/>(L1 Rules · L2 Stats · L3 IForest)"]
    D --> E["Readings Clean & QC Events<br/>(Fault vs TRUE_DEPLETION)"]
    E --> F["Analytics & Risk Engine<br/>(Theil-Sen · Recovery · Risk)"]
    E --> G["Forecasting Engine<br/>(6 GWL + 3 Stage-Proxy Models)"]
    E --> H["Alert Engine<br/>(Persistence · Hysteresis · Dedup)"]
    F --> I["Policy RAG + AI Assistant<br/>(FAISS + BM25 + Ollama + Verifier)"]
    H --> I
    H --> J["Governance & Tickets<br/>(5-State Workflow + RBAC)"]
    I --> J
    J --> K["FastAPI Backend + WebSockets<br/>(backend/api/main.py)"]
    G --> K
    F --> K
    E --> K
    K --> L["React 18 + Vite Frontend<br/>(Main Dashboard · Explorer3D · Field PWA)"]
```

### Architecture Layers
- **Frontend (`frontend/`):** React 18 + Vite single-page app with role-based views (`Policymaker` as main dashboard, `Researcher`, `WaterManager`, `FieldOfficer` PWA, and `Explorer3D` MapLibre map).
- **Backend (`backend/api/`):** FastAPI REST + WebSocket server with a 9-step async `Orchestrator` (`backend/api/orchestrator.py`), thread-offloaded compute, serialized DB lock, and auto-reconnecting `PgConnection` (`backend/db.py`).
- **Database (`Supabase PostgreSQL`):** Primary persistent relational database (migrated from SQLite via Alembic), with DuckDB (`duck_query`) available for ad-hoc analytical SQL over PostgreSQL snapshots.
- **ML & AI Layer:** Local `joblib` / ONNX Runtime models (`models/`), `sentence-transformers` (`intfloat/multilingual-e5-small`), `faiss-cpu`, `rank-bm25`, cross-encoder reranker (`cross-encoder/mmarco-mMiniLMv2-L12-H384-v1`), and optional local Ollama (`qwen2.5:3b`).
- **External Integrations:** Bhashini ULCA translation API (3 s timeout, offline template fallback), OpenFreeMap/Carto basemap tiles & AWS Mapzen terrain tiles for `Explorer3D`, OpenStreetMap tiles for Leaflet `StationMap`.

---

## 6. Complete Technology Stack

Verified strictly from [requirements.txt](file:///c:/Users/ghosh/Desktop/neersetu/requirements.txt) and [frontend/package.json](file:///c:/Users/ghosh/Desktop/neersetu/frontend/package.json):

| Category | Technology / Library | Role in NeerSetu |
|---|---|---|
| **Frontend** | `react` (`^18.3.1`), `react-dom` (`^18.3.1`), `vite` (`^5.4.0`), `@vitejs/plugin-react` | Single-page UI, role dashboards, PWA |
| **Maps & Visualization** | `maplibre-gl`, `leaflet` (`^1.9.4`), `leaflet.markercluster` (`^1.5.3`), `recharts` (`^2.12.7`) | 3D Groundwater Explorer, clustered 2D risk map, trend/forecast/risk bar charts |
| **Backend API** | `fastapi>=0.110`, `uvicorn[standard]>=0.27`, `pydantic>=2.5`, `python-multipart>=0.0.9`, `websockets>=12` | REST endpoints, file/photo uploads, live pipeline/stream WebSockets |
| **Database & Migrations** | `psycopg[binary]>=3.2`, `sqlalchemy>=2.0`, `alembic>=1.13`, `python-dotenv>=1.0`, `duckdb>=0.10` | Supabase PostgreSQL driver, schema migrations, env loading, analytical SQL |
| **Data Processing** | `numpy>=1.26`, `pandas>=2.1`, `scipy>=1.11`, `statsmodels>=0.14` | Time-series regularization, Theil–Sen slopes, causal STL decomposition |
| **Machine Learning** | `scikit-learn>=1.4`, `xgboost>=2.0`, `torch>=2.2`, `onnx>=1.16`, `onnxruntime>=1.18` | Isolation Forest, Random Forest, XGBoost, GRU/Hybrid neural nets, fast CPU inference |
| **AI / RAG** | `pymupdf>=1.24`, `sentence-transformers>=3.0`, `faiss-cpu>=1.7.4`, `rank-bm25>=0.2.2`, `requests>=2.31` | PDF chunking, multilingual `e5` embeddings, dense+sparse hybrid retrieval, reranking |
| **Reporting & Export** | `reportlab>=4.0`, `matplotlib>=3.8` | Server-side PDF station briefs with embedded trend/forecast charts |
| **Testing & HTTP** | `pytest>=8.0`, `httpx>=0.27`, Node.js built-in test runner (`node --test`) | Backend unit/integration/leakage tests and frontend `wells.test.js` |

*(Note: `torch.jit.trace` is unavailable in the installed `torch 2.16`; neural models are exported as `torch.export` `.pt2` and `.onnx`, served via `onnxruntime`.)*

---

## 7. Datasets Used — Inventory

**Important Distinction:** Never add original CSV counts, database derived/cleaned counts, and synthetic ML evaluation counts together as independent datasets.

### A. Three Imported Real CSV Datasets (`datasets/` → Supabase PostgreSQL)
Verified from [DATASET_IMPORT_REPORT.md](file:///c:/Users/ghosh/Desktop/neersetu/DATASET_IMPORT_REPORT.md) and live Supabase counts:

| Original CSV Filename | Supabase Table | Original Rows | Imported Rows | Rejected | Coverage & Frequency | Key Columns & Quality Notes |
|---|---|---:|---:|---:|---|---|
| `cleaned-atal-levels - Copy.csv` | `atal_seasonal_levels` | **85,632** | **85,632** | 0 | **5,352 wells** (`source_row` 1–5488), **2015–2022**, **seasonal** (`pre` / `post` monsoon). No lat/lon coordinates in file. | `source_row`, `year`, `season`, `depth_m` (`0.0–268.2 m`, **31,165 NULLs**), `status` (12 values including `measured`, `missing`, `dry`, `exceeds_well_depth`, `damage`, etc.). 0 key duplicates. |
| `vidarbha_stations_with_coordinates - Copy.csv` | `vidarbha_stations` | **217** | **217** | 0 | **10 Vidarbha districts**, Maharashtra (`lat` `19.567°–21.599° N`, `lon` `76.783°–80.475° E`). 0 outliers outside Maharashtra. | `station`, `agency` (`Maharashtra GW`), `district_lgd_code`, `district`, `tehsil`, `latitude`, `longitude`, `rl_msl` (**3 NULLs**). `Linga_2` appears twice (Nagpur & Amravati) — preserved via composite `UNIQUE`. |
| `vidarbha_groundwater_6_hourly_2021_2025 - Copy.csv` | `vidarbha_groundwater_6hourly` | **667,572** | **667,572** | 0 | **216 distinct station names / 217 station-district pairs**, **2022-12-19 to 2025-12-31**, **6-hourly DWLR telemetry**. | `sl_no` (PK), `station`, `district`, `latitude`, `longitude`, `rl_msl` (**11,785 NULLs**), `acquired_at` (parsed from `DD-MM-YYYY HH:MM`), `groundwater_level_m` (`-89.1 to 992.0 m`, **6 NULLs**; raw sensor spikes preserved). 2,023 duplicate `(Station, Time)` pairs preserved via `sl_no`. |
| **TOTAL (3 CSVs)** | **3 dedicated tables** | **753,421** | **753,421** | **0** | Maharashtra (Vidarbha + Atal seasonal) | **No rainfall or weather columns** exist in any of the 3 CSV files. |

### B. Raw vs. Cleaned Operational Tables vs. Synthetic Training Data
1. **Raw Operational Tables (append-only copies inside NeerSetu):**
   - `readings_raw`: **667,572** Vidarbha 6-hourly rows (`source='vidarbha_csv'`; synthetic `R31337_*`/`R4242_*` test rows removed).
   - `readings_seasonal_raw`: **171,264** rows (seasonal ingestion batches).
2. **Cleaned / QC-Validated Tables (derived outputs, NOT new raw data):**
   - `readings_clean`: **85,064** evaluated 6-hourly rows across **24** processed DWLR stations (partial sync of the 217 Vidarbha stations due to remote WAN timeouts during batch persistence; see Section 16).
   - `readings_seasonal_clean`: **85,632** evaluated seasonal rows across **5,352** wells (`51,485` usable `NORMAL`, `34,147` non-usable).
3. **Synthetic Data (Model Training & Benchmark Suite Only):**
   - `backend/qc/synth.py` + `backend/qc/faults.py` generate simulated multi-region aquifers and injected faults used to **train** the QC discriminator, Isolation Forest, and 6 forecast models, and to compute the metrics in `EVAL_REPORT.md`.

---

## 8. Database Architecture (Supabase PostgreSQL)

Managed via **Alembic** (`alembic/versions/0001_initial_schema.py`, `0002_dataset_tables.py`). Primary database is **Supabase PostgreSQL 17.12** (connected via Supavisor IPv4 session pooler with `sslmode=require`, TCP keepalives, and automatic reconnect in `PgConnection`). Original SQLite file (`data/processed/neersetu.db`) is kept as a backup only.

```mermaid
erDiagram
    stations ||--o{ readings_raw : "has raw DWLR"
    stations ||--o{ readings_clean : "has QC DWLR"
    stations ||--o{ readings_seasonal_raw : "has raw seasonal"
    stations ||--o{ readings_seasonal_clean : "has QC seasonal"
    stations ||--o| station_analytics : "summarized by"
    stations ||--o{ qc_events : "logs"
    stations ||--o{ forecasts : "forecasts"
    stations ||--o{ alerts : "triggers"
    qc_events ||--o{ alerts : "qc_event_id"
    alerts ||--o{ tickets : "opens"
    users ||--o{ tickets : "assignee_id"
    tickets ||--o{ officer_reports : "ticket_id"
    users ||--o{ officer_reports : "user_id"
```

- **Immutability:** `readings_raw` and `readings_seasonal_raw` have PostgreSQL `BEFORE UPDATE` and `BEFORE DELETE` triggers (`neersetu_immutable_raw()`) that raise an exception if anyone attempts to alter or delete raw history.
- **Core tables (15):** `stations`, `readings_raw`, `readings_clean`, `readings_seasonal_raw`, `readings_seasonal_clean`, `qc_events`, `forecasts`, `alerts`, `alert_state`, `station_analytics`, `users`, `tickets`, `officer_reports`, `audit_log`, `translation_cache`.
- **Dedicated dataset tables (3):** `atal_seasonal_levels`, `vidarbha_stations`, `vidarbha_groundwater_6hourly`.

---

## 9. Complete Features & Implementation Details

| Feature | Key Files | Status | Summary of How It Works |
|---|---|---|---|
| **A. Multi-format Ingestion** | `backend/ingest/mapper.py`, `service.py`, `replay.py` | **Implemented** | Accepts CSV, XLSX, JSON, WebSocket (`/ws/stream`), and time-accelerated replay (`/replay`). Auto-detects columns, units, `level_kind` (`depth` vs `elevation`), resolution (`timestamp` vs `seasonal`), and timestamps. |
| **B. Smart Data Validation & QC** | `backend/qc/rules.py`, `stats.py`, `iforest.py`, `discriminator.py`, `repair.py`, `seasonal.py` | **Implemented** | Causal L1 rules (range, rate spike, flatline, gap, duplicate, out-of-order, unit jump), L2 stats (Hampel z, causal STL residual z, Page-Hinkley/CUSUM drift, variance collapse), L3 Isolation Forest, spatial/rainfall evidence fusion, fault-vs-depletion discriminator, and causal repair. |
| **C. Groundwater Analytics** | `backend/analytics/recharge.py`, `seasonal.py`, `norms.json` | **Implemented (with data caveats)** | Computes rolling Theil–Sen slopes, long-term trends, pre→post monsoon level rise, and decline-rate risk. **Caveat:** `norms.json` has `_verified: false` placeholders; rainfall lag & official extraction stage are unavailable due to missing source data. |
| **D. Multi-Horizon Forecasting** | `backend/forecast/infer.py`, `models.py`, `features.py`, `data.py` | **Implemented** | Live inference for 7d, 1m, 6m across 6 GWL models (`persistence`, `seasonal_mean`, `xgboost`, `random_forest`, `gru` via ONNX, `hybrid_xgb_gru`) with split-conformal 90% intervals, 3 stage-proxy models, and real-history per-station RMSE/MAE benchmarking (`GET /forecasts/{id}/compare`). |
| **E. Weather Intelligence Integration** | `backend/api/weather_api.py`, `backend/alerts/weather.py`, `frontend/src/components/Weather*.jsx` | **Partially Implemented** | Router (`/weather/*`) and lazy-loaded UI exist for precomputed weather-groundwater analytics and proxy alerts (`dry_spell`, `rain_deficit`, `heat_decline`, `poor_recovery`). However, the 3 imported CSV datasets contain **zero rainfall/weather observations** (`readings_raw.rainfall_mm` = 0 non-null rows). |
| **F. Crisis Response & Decision Support** | `backend/governance/workflow.py`, `backend/alerts/engine.py`, `CrisisResponsePanel.jsx`, `WaterManager.jsx`, `FieldOfficer.jsx` | **Implemented** | `Alert → Decision Support → Ticket Assignment → Field Report (GPS + photo) → Outcome Tracking`. Alerts enforce 3-day persistence, hysteresis, 7-day cooldown, dedup, and monsoon rules. Outcome closure supports both DWLR (`readings_clean`) and seasonal (`readings_seasonal_clean`) slopes. |
| **G. Smart Data Validation & QC Dashboard** | `QcValidationPanel.jsx`, `GET /qc/summary`, `Policymaker.jsx` | **Implemented** | Main dashboard panel showing SQL-aggregated KPIs (evaluated, usable, flagged, spikes, drift, flatlines, gaps, affected stations), separate DWLR/seasonal distribution bars, manual refresh, and clickable latest 25 flagged events that scroll smoothly to `<StationDetail />`. |
| **H. Recharge & Extraction Analytics Dashboard** | `RechargeExtractionPanel.jsx`, `GET /analytics/summary`, `Policymaker.jsx` | **Implemented** | Main dashboard panel with Recharts risk distribution, trend counts, median slopes, seasonal recovery stats (labeled as water-level rise, not measured recharge), clickable fastest-deepening stations, and explicit unavailable/unverified data notices. |
| **I. Groundwater Assistant / RAG Chatbot** | `backend/rag/assistant.py`, `backend/rag/engine.py`, `GroundwaterAssistant.jsx`, `Researcher.jsx` | **Implemented** | Replaced the 2 pipeline cards in Research & QC. Supports natural-language Q&A grounded in live Supabase records, `Forecaster`, and verified `[doc, page]` policy RAG. Rejects off-topic questions, discloses missing rainfall/data, supports English (`en`), Hindi (`hi`), and Chhattisgarhi (`cg`). |
| **J. Maps & Station Monitoring** | `Explorer3D.jsx`, `StationMap.jsx`, `wells.js` | **Implemented** | MapLibre 3D Explorer displaying all 217 real Vidarbha stations centered on Maharashtra (`19.567°–21.599° N, 76.783°–80.475° E`), unclustered individual markers + `.badge` severity pills for `<= 50` wells, cluster breakdowns for `> 50` wells, working 5-category severity filters, QC-flagged outlines, and empty-filter state. |
| **K. Multilingual Support** | `backend/i18n/translate.py` | **Implemented (live API untested)** | Bhashini ULCA client (3 s timeout), DB `translation_cache`, placeholder protection for numbers/citations, offline `mr`/`hi` alert templates, English fallback. Chatbot adds `cg` (Chhattisgarhi) templates. |
| **L. Reports & Export** | `backend/export/reports.py` | **Implemented** | `GET /export/{id}.csv` and `GET /export/{id}.pdf` (ReportLab + Matplotlib chart, alerts, forecasts, cited recommendations, unverified-norms notice). |
| **M. Authentication & Governance** | `backend/governance/auth.py`, `workflow.py` | **Implemented** | HS256 JWT + PBKDF2 password hashing (200k iterations), 5 roles (`POLICYMAKER`, `RESEARCHER`, `WATER_MANAGER`, `FIELD_OFFICER`, `ADMIN`), strict permissions, and `audit_log`. |
| **N. Offline / PWA Capabilities** | `frontend/public/manifest.webmanifest`, `sw.js`, `FieldOfficer.jsx` | **Implemented** | Mobile-first Field Officer view with GPS capture, optional photo upload (`POST /tickets/{tid}/photo` when online), and `localStorage` offline queue for GPS + notes report submission. |

---

## 10. Machine Learning Models & Training

> **Critical Disclosure:** All ML models in `models/` were **pre-trained on synthetic multi-region DWLR series** (`backend/qc/synth.py` + injected faults). Evaluation metrics from `EVAL_REPORT.md` measure method performance on **synthetic holdouts**, NOT field accuracy.

### A. QC Models
- **Isolation Forest (`models/iforest.joblib`):** Unsupervised anomaly detector on 8 causal window features (`dz`, `hampel_z`, `stl_z`, `log_var_ratio`, `cusum_pos`, `cusum_neg`, `dz_absmax`, `flat_frac`).
- **Fault-vs-Depletion Discriminator (`models/discriminator.joblib`):** Trained on spike, flatline, linear drift, gap, and linear depletion; evaluated on **unseen** noise bursts, exponential drift, step offsets, jittered flatlines, and accelerating depletion (**37,944** confirmed synthetic decisions):
  - **Macro-F1: `0.7952`**
  - Per-class (P / R): `NORMAL` (`0.819 / 0.953`), `GAP` (`1.000 / 1.000`), `SENSOR_FLATLINE` (`1.000 / 0.868`), `SENSOR_SPIKE` (`1.000 / 0.626`), `TRUE_DEPLETION` (`0.871 / 0.652`), `SENSOR_DRIFT` (`0.553 / 0.374`).
  - **Ablation (synthetic):** Median depletion detection latency dropped from **11.0 days** (raw) to **3.0 days** (QC-validated).

### B. Multi-Horizon GWL Forecasting Models (Synthetic Blind Holdout, `EVAL_REPORT.md` §2)
Split: `2021-10-11`, embargo: `182 days`, blind test from `2023-11-16`, split-conformal 90% intervals:

| Model | 7d RMSE (m) | 1m RMSE (m) | 6m RMSE (m) | 6m Skill vs Persistence |
|---|---:|---:|---:|---:|
| `persistence` | 0.516 | 1.649 | 4.420 | 0.000 |
| `seasonal_mean` | 1.863 | 1.865 | 1.827 | 0.829 |
| `xgboost` | 0.504 | 0.839 | 1.236 | 0.922 |
| `random_forest` | 0.433 | **0.767** | **1.122** | **0.936** |
| `gru` (ONNX) | 0.507 | 1.213 | 1.383 | 0.902 |
| `hybrid_xgb_gru` | **0.430** | 0.859 | 2.318 | 0.725 |

- **Stage-of-Extraction Proxy Models (`models/forecast/stage/`):** Only `persistence`, `seasonal_mean`, and `xgboost` are trained (XGBoost skill vs persistence: `7d: 0.07`, `1m: 0.22`, `6m: 0.41`). `random_forest`, `gru`, and `hybrid_xgb_gru` are **untrained** for stage-proxy.
- **Example Real-Station Backtest (`Achalpur_1`, `n=13` origins, 7d horizon, live `/forecasts/Achalpur_1/compare`):** `hybrid_xgb_gru` RMSE `1.654 m`, `xgboost` `1.703 m`, `persistence` `1.703 m`, `seasonal_mean` `1.703 m`, `random_forest` `1.717 m`, `gru` `1.737 m`.

### C. Grounded RAG Evaluation (Real Policy Corpus, `qwen2.5:3b`)
- **9 unique policy PDFs indexed** (**901 chunks**, `intfloat/multilingual-e5-small`, `384`-dim FAISS + BM25 RRF + cross-encoder reranker).
- **12/12** structured-state queries grounded; **100.0%** (`55/55`) served lines carried valid `[doc, page]` citations; **3** LLM lines rejected by verifier; off-topic refusal rate **`1.0`**.

---

## 11. Quantitative Project Statistics (Verified Snapshot)

| Metric | Verified Value | Source / Date |
|---|---:|---|
| Imported CSV datasets | **3 files / 753,421 rows** (0 rejected) | `DATASET_IMPORT_REPORT.md` (2026-12-18) |
| Atal seasonal dataset (`atal_seasonal_levels`) | **85,632 rows** (5,352 wells, 2015–2022) | Live Supabase PG |
| Vidarbha stations (`vidarbha_stations`) | **217 stations** (10 districts, Maharashtra) | Live Supabase PG |
| Vidarbha 6-hourly telemetry (`vidarbha_groundwater_6hourly`) | **667,572 rows** (2022-12-19 to 2025-12-31) | Live Supabase PG |
| PostgreSQL tables (`public`) | **18 tables** (15 core + 3 dataset) | Alembic `0001` & `0002` |
| QC evaluated readings (`GET /qc/summary`) | **170,696** (85,064 DWLR + 85,632 seasonal) | Live API (2026-12-19) |
| QC usable readings (`GET /qc/summary`) | **107,785** (56,300 DWLR + 51,485 seasonal) | Live API (2026-12-19) |
| QC flagged / non-normal readings | **64,273** (30,126 DWLR + 34,147 seasonal) | Live API (2026-12-19) |
| QC spikes / drift / flatlines / gaps / true depletion | `1,677` / `7,428` / `6,004` / `44,316` / `1,362` | Live API (2026-12-19) |
| Stations analyzed (`GET /analytics/summary`) | **5,376** (5,352 seasonal + 24 DWLR) | Live API (2026-12-19) |
| Open alerts / ALERT-state tickets | **1,314** open alerts / **955** tickets | Live Supabase PG (2026-12-19) |
| Indexed policy PDFs (RAG) | **9 docs / 901 chunks** | `data/processed/rag/index_meta.json` |
| Forecast horizons / GWL models | **3 horizons** (`7d`, `1m`, `6m`) × **6 models** | `models/forecast/` |
| End-to-end pipeline latency (network OFF, ~10k rows) | **11.17 s median / 15.25 s p95** (budget: 60 s) | `EVAL_REPORT.md` §5 |

---

## 12. APIs & System Communication

- **Auth:** `POST /auth/login`, `POST /auth/users`, `GET /auth/me`
- **Ingestion & Streaming:** `POST /upload`, `POST /ingest`, `WS /ws/stream`, `POST /replay`, `GET /replay/{rid}`, `DELETE /replay/{rid}`, `WS /ws/events`
- **Monitoring & Maps:** `GET /health`, `GET /summary`, `GET /map`, `GET /stations`, `GET /stations/{id}/series`, `GET /stations/{id}/analytics`, `GET /stations/{id}/qc_events`, `GET /qc/summary`, `GET /analytics/summary`, `GET /norms`, `GET /metrics`
- **Datasets:** `GET /datasets/summary`, `GET /datasets/vidarbha/stations`, `GET /datasets/vidarbha/series`, `GET /datasets/atal/levels`
- **Forecasting & Alerts:** `GET /forecasts/{id}`, `GET /forecasts/{id}/compare`, `GET /alerts`, `GET /alerts/counts`
- **AI Assistant & i18n:** `POST /assistant/ask`, `POST /translate`
- **Governance & Field Ops:** `GET /tickets`, `GET /users/officers`, `POST /tickets/{tid}/decision_support`, `POST /tickets/{tid}/assign`, `POST /tickets/{tid}/photo`, `POST /tickets/{tid}/report`, `POST /tickets/{tid}/close`, `GET /tickets/{tid}/outcome`, `GET /audit`
- **Weather (router):** `/weather/*` (`backend/api/weather_api.py`)
- **Exports:** `GET /export/{id}.csv`, `GET /export/{id}.pdf`

---

## 13. End-to-End Workflow

```mermaid
flowchart TD
    U["User Uploads DWLR CSV/XLSX/JSON"] --> S1["1. Ingest & Auto-Map<br/>(Store Immutable readings_raw)"]
    S1 --> S2["2. L1/L2/L3 QC Layers<br/>(Rules, Stats, Isolation Forest)"]
    S2 --> S3["3. Fault vs Depletion Discriminator<br/>(Causal Repair -> readings_clean)"]
    S3 --> S4["4. Analytics<br/>(Theil-Sen, Recovery, Risk)"]
    S4 --> S5["5. Forecasts (7d / 1m / 6m)<br/>(6 GWL + 3 Stage-Proxy)"]
    S4 --> S7["7. Policy RAG<br/>(FAISS + BM25 + Verifier)"]
    S5 --> S6["6. Alert Engine<br/>(QC-Validated Only)"]
    S6 --> S8["8. Translation (en / hi / mr / cg)"]
    S7 --> S8
    S8 --> S9["9. Ticket Creation & WS Push<br/>(Alert -> Officer Report -> Outcome)"]
```

---

## 14. Security & Data Integrity

- **Secrets Management:** Credentials stored only in `.env` (gitignored); template provided in `.env.example`; zero service keys exposed in frontend JS.
- **Authentication & RBAC:** HS256 JWT + PBKDF2-SHA256 password hashes (`200,000` iterations); 5 roles (`POLICYMAKER`, `RESEARCHER`, `WATER_MANAGER`, `FIELD_OFFICER`, `ADMIN`) enforced server-side.
- **Immutable Raw History:** PostgreSQL triggers block `UPDATE` and `DELETE` on `readings_raw` and `readings_seasonal_raw`.
- **Audit Logging:** All ingests, logins, alerts, and ticket state transitions are recorded in `audit_log`.
- **RAG Grounding Guardrails:** Strict `[doc, page]` citation verifier, off-topic refusal, and explicit `"Data unavailable"` disclosures instead of fabricated numbers.

---

## 15. Testing & Evaluation

Verified test results executed against Supabase PostgreSQL (isolated via `tests/conftest.py` per-test schemas):
- `tests/test_db.py`: **2/2 passed**
- `tests/test_governance.py` + `tests/test_crisis_dss.py`: **4/4 passed** (includes photo upload + seasonal outcome closure)
- `tests/test_alerts.py`: **3/3 passed**
- `tests/test_ingest.py`: **4/4 passed**
- `tests/test_translation.py`: **4/4 passed**
- `tests/test_seasonal.py`: **9/9 passed**
- `tests/test_e2e_pipeline.py`: **2/2 passed** (within 60 s wall-time budget)
- `tests/test_qc_engine.py` + `tests/test_qc_faults.py` + `tests/test_no_leakage.py`: **8/8 passed**
- `tests/test_analytics.py`: **2/2 passed**
- `tests/test_forecast_compare.py` + `tests/test_forecast_leakage.py`: **5/5 passed**
- `tests/test_assistant.py` + `tests/test_grounding.py`: **5/5 passed**
- `frontend/src/explorer/wells.test.js` (`node --test`): **2/2 passed** (all 10 severity filter combinations)
- `npm --prefix frontend run build`: **Passed** (`vite build` succeeded cleanly)

---

## 16. Current Limitations & Honest Disclosures

1. **Missing Rainfall / Weather Data:** Zero non-null rows in `readings_raw.rainfall_mm`; rainfall–groundwater lag and correlation cannot be computed from the 3 imported CSVs.
2. **Missing Extraction & Resource Volumes:** Official GEC stage of extraction requires metered extraction and annual extractable resource data; only a proxy is implemented.
3. **Unverified Norms:** `backend/analytics/norms.json` has `_verified: false` (placeholder `Sy` and `RIF` values pending official GEC-2015 PDF verification).
4. **Synthetic Training Data:** All QC and forecast models were pre-trained on synthetic data (`EVAL_REPORT.md`); real-world accuracy requires retraining on labeled field telemetry.
5. **Partial DWLR QC Sync:** All 217 Vidarbha stations are in `stations` and all 667,572 raw readings are in `readings_raw`, but remote Supavisor WAN timeouts left **24/217** DWLR stations persisted in `readings_clean` / `station_analytics` (seasonal: all **5,352/5,352** wells complete).
6. **Policy PDF Gaps:** 5 of 14 target PDFs failed automated download (`gec2015`, `nagpur_brochure`, `saoner_amp_2024`, `mh_gw_act_note`, `mh_wl_bulletin_aug2025`; `cgwb.gov.in` timed out on TLS).
7. **Live Operational Gaps:** `0` `FIELD_OFFICER` accounts exist in production `users` yet (must be created manually); Bhashini live API credentials are untested.
8. **Weakest Model Areas:** `SENSOR_DRIFT` QC recall (`0.374`), 7-day forecast skill vs persistence (`0.04–0.31`), and missing per-station aquifer lithology classification.

---

## 17. Future Scope

1. Complete QC & analytics persistence for all remaining **193/217** Vidarbha DWLR stations (using a local/regional Postgres runner or batch worker).
2. Ingest real daily rainfall & weather data (IMD, GPM IMERG, or CHIRPS) to enable rainfall lag, drought indices, and true WTF/RIF recharge comparison.
3. Add official GEC-2015 norms, per-station aquifer lithology, and actual extraction/extractable-resource tables.
4. Manually add the 5 missing official CGWB/Maharashtra PDFs and re-run `.\run.ps1 rag-index`.
5. Retrain QC discriminator and forecasting models on real labeled Maharashtra DWLR telemetry.
6. Create operational `FIELD_OFFICER` accounts and migrate officer photo uploads to Supabase Storage for cloud persistence.

---

## 18. Expected Impact & Practical Applications

- **For Groundwater Authorities:** Reduces false-alarm field visits by filtering sensor faults before alerts fire, while prioritizing verified `Critical`/`High` stations.
- **For Water Managers:** Links every alert directly to citation-backed policy guidance and tracks whether field interventions actually improve water-level slopes.
- **For Researchers:** Preserves immutable raw observations alongside QC flags, conformal forecast comparisons, and reproducible evaluation scripts.
- **For Farmers & Communities:** Translates technical groundwater status and forecasts into simple English, Hindi, and Chhattisgarhi answers without jargon.

*(No proven real-world deployment impact is claimed; the platform is a validated hackathon prototype.)*

---

## 19. Conclusion

**NeerSetu** bridges the gap between raw groundwater telemetry and verifiable field action. By combining immutable Supabase PostgreSQL storage, causal 3-layer QC + fault-vs-depletion discrimination, 6-model multi-horizon forecasting, citation-verified policy RAG, a multilingual farmer assistant, and a data-driven 5-state governance workflow, NeerSetu delivers a scientifically honest, end-to-end groundwater intelligence system built for real operational needs.

---

## 20. PPT Preparation Reference

### A. Suggested 14-Slide Structure
1. **Title Slide:** NeerSetu — Groundwater Monitoring, QC, Forecasting & Decision Support
2. **Problem Statement:** Sensor errors, blind depletion, missing forecasts, disconnected workflows
3. **Why Current Systems Fail:** Raw-data false alarms & unverified policy actions
4. **Proposed Solution:** End-to-end QC-first platform from telemetry to outcome
5. **System Architecture:** Mermaid diagram (Slide visual) + tech stack highlights
6. **Datasets & Scale:** 3 real CSVs (**753,421 rows**, 0 rejected) — Vidarbha + Atal
7. **Database & Data Integrity:** Supabase PostgreSQL, 18 tables, immutable raw triggers
8. **Smart Data Validation & QC:** L1/L2/L3 + Fault vs. True Depletion (**170,696** evaluated)
9. **Multi-Horizon Forecasting:** 6 GWL models (7d/1m/6m), conformal 90% intervals, real-station benchmark
10. **Recharge & Extraction Analytics:** Trends, pre→post monsoon recovery, honest data-gap flags
11. **3D Groundwater Explorer:** 217 real Vidarbha stations, 5 working severity filters, QC outlines
12. **Crisis Response & Decision Support:** 5-state workflow, GPS + photo officer PWA, outcome tracking
13. **Ask NeerSetu (Grounded RAG Chatbot):** Real DB + `[doc, page]` citations, `en`/`hi`/`cg`, guardrails
14. **Limitations, Future Scope & Demo Summary:** Honest disclosures + clear roadmap

### B. Key Technical Differentiators to Highlight
- **QC-Before-Alerts Architecture:** Sensor faults never trigger crisis alerts.
- **Fault vs. True Depletion Discriminator:** Prevents wasting field visits on drifting sensors.
- **Immutable Raw Data:** PostgreSQL triggers physically reject edits/deletes on raw tables.
- **Scientific Honesty:** Explicitly separates proxies, synthetic training metrics, and missing rainfall/extraction data.
- **Citation-Verified RAG:** 100% of served policy lines in evaluation carried valid `[doc, page]` references.

### C. Recommended Live Demo Workflows (3–5 Minutes)
1. **Main Dashboard (`Policymaker`):** Show KPIs → `Smart Data Validation & QC` (click a flagged event to scroll to `StationDetail`) → `Recharge & Extraction Analytics`.
2. **3D Groundwater Explorer:** Show the 217 real Vidarbha stations centered on Maharashtra → toggle `Critical`/`High`/`Moderate`/`Low` filters → click `Achalpur_1`.
3. **Multi-Horizon Forecast Compare:** Open `Achalpur_1` detail → show 6-model 7d/1m/6m forecasts + real-history RMSE benchmark + anomaly breakdown.
4. **Ask NeerSetu Chatbot (`Research & QC`):** Ask about `Achalpur_1` in English/Hindi/Chhattisgarhi → ask about rainfall (shows honest unavailable notice) → ask an off-topic question (shows guardrail refusal).
5. **Crisis Response Lifecycle:** Select an active alert → show the 5-step tracker → explain `FIELD_OFFICER` GPS + photo report and slope-based outcome verification.

### D. Likely Judge Questions & Concise Answers
- **Q: Are your ML metrics real-world accuracy?**  
  *A:* No—training and `EVAL_REPORT.md` holdout metrics use synthetic aquifers (`macro-F1 0.7952`, 6m RF RMSE `1.122 m`). We also include live per-station backtesting on real Vidarbha history (e.g., `Achalpur_1` 7d RMSE `1.654–1.737 m`).
- **Q: Why don't you show exact rainfall recharge or official extraction stage?**  
  *A:* The 3 provided CSVs contain zero rainfall or extraction-volume columns, and `norms.json` is unverified pending GEC-2015. We show pre→post monsoon water-level rise and explicitly mark unavailable metrics rather than fabricating values.
- **Q: How do you stop the AI chatbot from hallucinating?**  
  *A:* Structured queries retrieve real Supabase records and policy chunks first; a verifier rejects any line without a valid retrieved `[doc, page]` citation and adequate word overlap; off-topic queries are refused outright.
- **Q: How is raw data protected?**  
  *A:* PostgreSQL `BEFORE UPDATE/DELETE` triggers enforce append-only immutability on `readings_raw` and `readings_seasonal_raw`, and every workflow transition writes to `audit_log`.
