# NeerSetu — Implemented Changes Summary

_Snapshot up to commit `2182e04` (`main`) on 2026-12-19._

## Overview

This document summarizes all modules, pipelines, database migrations, frontend views, evaluations, and tests implemented so far in **NeerSetu** (SDG-04 Groundwater Crisis OS, designed in [Architechture.md](Architechture.md); see also [PROJECT_CONTEXT.md](PROJECT_CONTEXT.md), [EVAL_REPORT.md](EVAL_REPORT.md), [DATASET_IMPORT_REPORT.md](DATASET_IMPORT_REPORT.md), and [LIMITATIONS.md](LIMITATIONS.md)).

### Module Status at a Glance

| Module | Spec Ref | Status | Key Files |
|---|---|---|---|
| Repo Scaffold, Config & Ops | §6 | Implemented | `Makefile`, `run.ps1`, `run.bat`, `.env.example`, `docker-compose.yml`, `Dockerfile.backend`, `requirements.txt`, `backend/config.py` |
| Persistence, Alembic & Datasets | §3.8 | Implemented | `backend/db.py`, `alembic.ini`, `alembic/versions/0001..0004`, `scripts/{import_datasets,migrate_sqlite_to_postgres,sync_vidarbha_to_neersetu}.py` |
| Ingestion & Replay | §3.1 | Implemented | `backend/ingest/{mapper,service,replay}.py` |
| Synthetic Data & Faults | §3.2 | Implemented | `backend/qc/{synth,faults}.py` |
| QC Engine & Discriminator | §3.2 | Implemented | `backend/qc/{rules,stats,iforest,engine,features,discriminator,regularize,repair,pipeline,train,seasonal}.py` |
| Recharge & Analytics | §3.3 | Implemented | `backend/analytics/{recharge,seasonal}.py`, `backend/analytics/norms.json` |
| Multi-Horizon & Seasonal Forecasting | §3.4 | Implemented | `backend/forecast/{data,features,models,metrics,train,infer,seasonal}.py` |
| Risk & Alert Engine | §3.5 | Implemented | `backend/alerts/{engine,seasonal,weather}.py` |
| Grounded Policy RAG | §3.6 | Implemented | `backend/rag/{fetch,chunking,index,engine}.py`, `backend/rag/sources.json`, `data/policy_docs/{SOURCES.md,manifest.json}` |
| Multilingual Translation (i18n) | §3.7 | Implemented | `backend/i18n/translate.py` |
| Governance, RBAC & Export | §3.8 | Implemented | `backend/governance/{auth,workflow}.py`, `backend/export/reports.py` |
| Weather-Groundwater Integration | §10 / Phases 1–5 | Implemented | `backend/weather/{providers,cells,indicators,store,analytics,forecast_eval,jobs,rag_state}.py`, `backend/api/weather_api.py` |
| FastAPI App & 9-Step Orchestrator | §2 / §4 | Implemented | `backend/api/{main,orchestrator,bus,weather_api}.py` |
| Frontend Dashboards, 3D Explorer & PWA | §3.9 | Implemented | `frontend/src/{App,api,main}.*`, `pages/`, `components/`, `charts/`, `map/`, `explorer/`, `public/{sw.js,manifest.webmanifest}` |

---

## Detailed Changes Implemented

### 1. Repository Scaffold, Configuration & Task Runners
- **Commits:** `7f54000`, `1f804e2`, `5a4e1a8`, `aaf6650`, `20837b3`, `b92b323`, `2182e04`
- Created project structure (`backend/`, `frontend/`, `alembic/`, `scripts/`, `data/`, `models/`, `eval/`, `tests/`), Docker setup (`Dockerfile.backend`, `docker-compose.yml`), `.env.example`, and `requirements.txt` (including `psycopg[binary]`, `sqlalchemy`, `alembic`, `python-dotenv`, `imdlib`, `pyarrow`).
- Added Unix `Makefile` and Windows task runner (`run.ps1` / `run.bat`) supporting `setup`, `run`, `frontend`, `train`, `eval`, `test`, `smoke`, `rag-fetch`, `rag-index`, `weather-backfill`, `weather-refresh`, and `weather-analytics`.
- `run.ps1` aggregates exit codes across smoke modules (`eval.smoke`, `eval.smoke_analytics`, `eval.smoke_forecast`, `eval.smoke_rag`) and sets `HF_HUB_OFFLINE=1` when `data/processed/rag/index_meta.json` is cached.

### 2. Database, Alembic Migrations & Dataset Import (§3.8)
- **Commits:** `2838347`, `d83ce14`, `b92b323`, `20ea71d`, plus `alembic/` & `scripts/`
- **`backend/db.py`:** Supports SQLite (WAL mode, foreign keys ON) for MVP and PostgreSQL/Supabase via `DATABASE_URL` / `ddl("postgres")` + `duck_query()` analytical reads.
- **Core tables:** `stations`, `readings_raw` (append-only, `UPDATE`/`DELETE` blocked by triggers/rules), `readings_clean`, `qc_events`, `forecasts`, `alerts`, `alert_state`, `users`, `tickets`, `officer_reports`, `audit_log`.
- **Alembic migrations (`alembic/versions/`):**
  - `0001_initial_schema.py` — Core NeerSetu schema.
  - `0002_dataset_tables.py` — Imported dataset tables (`atal_seasonal_levels`, `vidarbha_stations`, `vidarbha_groundwater_6hourly`), totaling **753,421 rows** across 3 tables (`DATASET_IMPORT_REPORT.md`).
  - `0003_weather_tables.py` — Initial additive weather tables.
  - `0004_compact_weather.py` — Compacted weather storage (`weather_sources` lookup, per-cell compact season aggregates, 90-day `weather_recent`), verified against local Parquet before dropping `weather_daily` / long `weather_season_agg`.
- **Migration & sync scripts (`scripts/`):** `import_datasets.py`, `migrate_sqlite_to_postgres.py`, `sync_vidarbha_to_neersetu.py`.

### 3. Data Ingestion, Schema Mapping & Replay Simulator (§3.1)
- **Commits:** `1bed1de`, `0fdc091`, `20837b3`, `bc5d6fb`
- **Flexible column mapper (`backend/ingest/mapper.py`):** Synonym-based column detection (`timestamp`, `water_level`, `station_id`, `lat`, `lon`, `discharge`, `rainfall_mm`), content-based timestamp format detection, unit auto-detection/conversion to meters, `level_kind` detection, and auditable `MappingReport` with override support.
- **Seasonal ingestion (`mapper.py`, `service.py`):** Supports `year` + `season` (`pre`/`post`) + `depth_m` + `status` schemas (e.g., CGWB Atal Bhujal surveys) using nominal CGWB season windows (`config.SEASONS`) without fabricating survey dates or coordinates, mapping `status` to quality flags (`MISSING`, `DRY`, `CENSORED_DEEP`, `NEGATIVE`, `WELL_UNUSABLE`).
- **Replay simulator (`backend/ingest/replay.py`):** Replays uploaded files at configurable `speed` (default `6 * 3600` data-seconds per wall-second).

### 4. Synthetic DWLR Generator & Fault Injector
- **Commits:** `d829d28`, `c4bb72f`, `a68a81e`
- **Files:** `backend/qc/synth.py`, `backend/qc/faults.py`
- Multi-region synthetic DWLR generator with region-shared rainfall, recharge storage, and pumping dynamics.
- Fault injector with train vs. held-out fault splits: spikes, flatlines, `flatline_jitter`, linear/exponential drift, step offsets, gaps, noise bursts, and linear/exponential regional depletion.

### 5. QC Engine & Fault/Depletion Discriminator (§3.2)
- **Commits:** `27698b9`, `7fed966`, `5c7b17f`, `2392315`, `a5f9bc8`, `a68a81e`, `20837b3`, `0590248`
- **Daily/6-hourly QC (`backend/qc/`):**
  - **L1 (`rules.py`):** Physical bounds, rate-of-change limits, flatline detection, cadence/timestamp checks.
  - **L2 (`stats.py`):** Hampel filter, STL residual z-score, CUSUM, Page-Hinkley drift test, rolling variance collapse.
  - **L3 (`iforest.py`):** Causal Isolation Forest on window features.
  - **Evidence fusion & discriminator (`features.py`, `discriminator.py`, `repair.py`):** Shape, jump memory, neighbor-relative water level, and rainfall features; XGBoost + hard gates (near-flat, step-offset, and corroboration gate requiring neighbor or rainfall-deficit evidence for `TRUE_DEPLETION`); `k`-confirmation (`provisional` vs. confirmed); causal repair.
- **Seasonal QC (`backend/qc/seasonal.py`):** Causal status mapping, 0–300 m depth bounds, robust z-score against prior same-season values, and year-over-year jump checks.
- **Recorded Evaluation (`EVAL_REPORT.md`, held-out unseen fault types, `n = 37,944` confirmed decisions):**
  - **Macro-F1 = 0.7952** (class precision / recall: `NORMAL` `0.819 / 0.953`, `GAP` `1.000 / 1.000`, `SENSOR_FLATLINE` `1.000 / 0.868`, `SENSOR_SPIKE` `1.000 / 0.626`, `TRUE_DEPLETION` `0.871 / 0.652`, `SENSOR_DRIFT` `0.553 / 0.374` [`0.434` on offsets >= 0.1 m]).
  - **QC ablation (`raw_no_qc` vs. `qc_validated`):** Median depletion detection latency dropped from **11.0 days** to **3.0 days** with `3/3` depletion recall.

### 6. Recharge & Trend Analytics (§3.3)
- **Commits:** `1f804e2`, `20837b3`, `bc5d6fb`
- **Daily/sub-daily (`backend/analytics/recharge.py`, `norms.json`):** Daily resampling (`to_daily`), causal rolling Theil-Sen slopes (7/30/90d), WTF + RIF recharge estimation, rainfall lag correlation, rolling 12-month stage-of-extraction **proxy**, and rule-based risk classification. (`norms.json` carries `"_verified": false` placeholder values flagged in the UI/PDF).
- **Seasonal (`backend/analytics/seasonal.py`):** Causal same-season Theil-Sen decline rates, lower-bound pre→post-monsoon WTF recharge, and heuristic risk classification (`Insufficient data` when < 4 usable years per season).

### 7. Multi-Horizon & Seasonal Forecasting (§3.4)
- **Commits:** `bfce538`, `20837b3`, `0590248`, `d209885`
- **6-hourly/daily pipeline (`backend/forecast/`):** 48 causal features (`assert_no_future`), 182-day embargoed splits (`train_end`: `2021-10-11`, `dev`: `2022-04-11`, `test_start`: `2023-11-16`), 6 models (`persistence`, `seasonal_mean`, `xgboost`, `random_forest`, `gru`, `hybrid_xgb_gru`) across `7d`, `1m`, and `6m` horizons with dev-calibrated 90% split-conformal intervals, `torch.export` (`.pt2`) + ONNX Runtime inference (`infer.py`), and stage-proxy target evaluation.
- **Recorded Blind-Holdout Metrics (`EVAL_REPORT.md`):**
  - `7d`: `hybrid_xgb_gru` RMSE `0.430 m` (skill `0.307`, cov `0.90`), `random_forest` `0.433 m`, `xgboost` `0.504 m`, `persistence` `0.516 m`.
  - `1m`: `random_forest` RMSE `0.767 m` (skill `0.783`, cov `0.90`), `xgboost` `0.839 m`, `hybrid_xgb_gru` `0.859 m`, `persistence` `1.649 m`.
  - `6m`: `random_forest` RMSE `1.122 m` (skill `0.936`, cov `0.88`), `xgboost` `1.236 m`, `gru` `1.383 m`, `persistence` `4.420 m`.
- **Seasonal forecasting (`backend/forecast/seasonal.py`, `eval/seasonal_forecast_report.json`):** Pooled seasonal models with embargoed holdouts for next-season and next-year horizons, pooled split-conformal intervals, and low-confidence flags for wells with < 5 usable years.

### 8. Risk & Alert Engine (§3.5)
- **Commits:** `e75eca5`, `97c8249`, `20837b3`, `4014913`
- **`backend/alerts/engine.py`:** Evaluates **only** `validated_daily()` readings (dropping faults, gaps, and provisional readings). Supports `Watch` / `Warning` / `Critical` across 5 triggers (`depth`, `decline`, `forecast`, `stage`, `depletion`) with 3-day persistence, hysteresis, 7-day cooldown, deduplication (`OPEN` per `station × trigger`), DOY-window monsoon-aware thresholds, monsoon surge-day suppression (`|daily change| > 0.3 m/day`), and persisted `alert_state`.
  - Surge-day test (`EVAL_REPORT.md`): `0.0244` false alarms / station-month during monsoon.
- **`backend/alerts/seasonal.py`:** Causal `seasonal_depth`, `seasonal_decline`, and `recharge_failure` triggers on `usable` seasonal readings.
- **`backend/alerts/weather.py`:** Proxy weather-groundwater triggers (`weather_dry_spell`, `weather_rain_deficit`, `weather_heat_decline`, `weather_poor_recovery`) under separate `weather::<station_id>` state keys, with missing/stale weather suppression logging.

### 9. Grounded Policy RAG (§3.6)
- **Commits:** `5a4e1a8`, `47bbb48`, `ed06b6a`, `97c8249`, `4014913`
- **Files:** `backend/rag/{fetch,chunking,index,engine}.py`, `backend/rag/sources.json`, `data/policy_docs/{SOURCES.md,manifest.json}`
- Automated corpus downloader/cache (9 of 14 PDFs cached; 5 TLS/SSL failures documented in `SOURCES.md` and `LIMITATIONS.md`; SHA-256 duplicate skipping).
- PyMuPDF section-aware chunking, `multilingual-e5` + FAISS + BM25 Reciprocal Rank Fusion (RRF), and cross-encoder reranking (`mmarco-mMiniLMv2-L12-H384-v1`, top-12 @ 256 tokens).
- Structured `State`-driven deterministic queries (including weather context fields from `backend/weather/rag_state.py`), schema-constrained JSON generation via Ollama (`qwen2.5:3b` default, `keep_alive` + warmup), code-attached `[doc, page]` citations, word-overlap verifier, refusal threshold (`"No grounded recommendation found."`), and extractive fallback.
- **Recorded Grounding Eval (`EVAL_REPORT.md`):** 12/12 structured queries grounded, **100.0%** (`55/55`) served lines with valid `[doc, page]` citations, 3 LLM lines rejected by verifier, `1.0` off-topic refusal rate, median latency `7,292 ms`.

### 10. Multilingual Translation (i18n §3.7)
- **Commit:** `18c96b1`, `4014913`
- **File:** `backend/i18n/translate.py`
- Marathi (`mr`) and Hindi (`hi`) templates for groundwater and weather alerts, Bhashini ULCA pipeline client (3 s timeout, env credentials), translation cache, protected numbers/IDs/citations, and explicit offline-English fallback tagging.

### 11. Governance, RBAC & Export (§3.8)
- **Commits:** `b78dff1`, `0fdc091`, `bc5d6fb`
- **Auth & RBAC (`backend/governance/auth.py`):** HS256 JWT + PBKDF2 password hashing across 4 operational roles (`POLICYMAKER`, `RESEARCHER`, `WATER_MANAGER`, `FIELD_OFFICER`) plus `ADMIN`; CLI user creation (`python -m backend.governance.auth create-user`).
- **Ticket workflow (`backend/governance/workflow.py`):** Persisted 5-state machine (`ALERT` → `DECISION_SUPPORT` → `FIELD_IMPLEMENTATION` → `GEO_TAGGED_OFFICER_REPORT` → `OUTCOME`), geo-tagged officer reports with distance calculation, data-driven outcome closure comparing pre-alert vs. post-report QC-validated Theil-Sen slopes (`EFFECT_M_PER_DAY = 0.005`), and `audit_log`.
- **Reports (`backend/export/reports.py`):** CSV and ReportLab PDF export (for both continuous and seasonal station views, including unverified-norms notices).

### 12. Weather-Groundwater Integration (Phases 1–5 & Compaction)
- **Commits:** `b92b323`, `14c28a3`, `d209885`, `4014913`, `67abb93`, `cec9f8d`, `20ea71d`
- **Providers & grid (`backend/weather/{providers,cells,indicators,store,jobs}.py`):** IMD gridded adapters (`imdlib`: 0.25° rainfall, 1.0° Tmax/Tmin) and Open-Meteo historical/forecast APIs; 0.25° cell mapping for real station coordinates only (test stations excluded); 1991–2020 normals, seasonal/interval aggregation, dry-spell/heat-day indicators; local append-only Parquet archives + size-capped Supabase/DB sync (`--dry-run` supported).
- **Precomputed analytics & forecast eval (`analytics.py`, `forecast_eval.py`):** Season-window Spearman correlations (`n`/`p`/CI, flagging `n < 5` insufficient), rain-response lags from real timestamps, summer `Tmax` vs. decline, origin-only weather features evaluated against groundwater-only baselines on blind holdouts, and transparent weather-stress proxy modifier.
- **API (`backend/api/weather_api.py`):** Precomputed `/weather/*` endpoints returning provenance (`category`, `source`, `resolution`, `fetched_at`, `quality`), `cached_as_of`, and stale flags.

### 13. FastAPI App & 9-Step Async Orchestrator (§2 / §4)
- **Commits:** `0fdc091`, `bc5d6fb`, `d83ce14`, `b92b323`
- **`backend/api/orchestrator.py`:** Runs the 9-step resolution-aware pipeline (`ingest` → `qc_layers` → `classification` → `analytics` → `forecast || rag` → `risk_alerts` → `translation` → `tickets_push`), emitting per-step WebSocket progress events on `/ws/events` and preloading models/indexes at startup (`Services.load()`).
- **Network-off end-to-end latency (`EVAL_REPORT.md`, 5 unseen 10k-row files):** **median 11.17 s**, **p95 15.25 s** (startup preload `7.06 s`, within 60 s budget).
- **`backend/api/main.py`:** Auth (`/auth/*`), ingestion & replay (`/upload`, `/ingest`, `/ws/stream`, `/replay*`), monitoring (`/health`, `/map`, `/summary`, `/pipeline/last`, `/stations*`, `/alerts*`, `/forecasts/*`, `/metrics`, `/norms`, `/datasets/*`), governance (`/tickets*`, `/users/officers`, `/audit`), translation (`/translate`), exports (`/export/{id}.csv|.pdf`), and `/weather/*`.

### 14. Frontend Application, 3D Explorer & Officer PWA (§3.9)
- **Commits:** `eb9232a`, `bc5d6fb`, `dc7baab`, `67abb93`, `2182e04`
- **Core & Dashboards (`frontend/src/`):** Login + role-gated views (`Policymaker.jsx`, `Researcher.jsx`, `WaterManager.jsx`, `FieldOfficer.jsx`, `ADMIN` role switcher), English/Marathi/Hindi selector, `NormsNotice.jsx`, `PipelineTimeline.jsx`, `StationBrowser.jsx`, `StationDetail.jsx`, and `Panels.jsx`.
- **Maps & Charts:** Leaflet `StationMap.jsx` (risk colors, clustering, layer toggles, no-coordinates notice), Recharts `TrendChart.jsx` (raw/clean/QC flags/forecast intervals/rainfall/seasonal views), and MapLibre `Explorer3D.jsx` (3D terrain DEM + hillshade + sky, offline 2D fallback, QC-flag outlines, severity filters).
- **Weather UI:** Lazy `WeatherLazy.jsx` / `Weather.jsx` (Regional Weather Summary card with provenance badges, season-aligned weather × groundwater charts, station weather evidence, weather-vs-baseline skill table) and `WeatherAlertEvidence.jsx`.
- **Field Officer PWA:** `public/manifest.webmanifest` + `public/sw.js` with GPS capture and offline report queue.

---

## Tests & Evaluation Suites

### Backend & End-to-End Tests (`tests/`)
- `tests/conftest.py` — Shared test fixtures
- `tests/test_db.py` — Schema, immutability triggers, DuckDB reads
- `tests/test_synth.py`, `tests/test_faults.py` — Synthetic series & fault splits
- `tests/test_ingest.py`, `tests/test_schema_files.py` — Flexible mapping, unit/timestamp detection, 3-file schema tests, replay
- `tests/test_no_leakage.py`, `tests/test_qc_engine.py`, `tests/test_qc_faults.py`, `tests/test_qc_confirm.py` — L1/L2/L3, causal features, fault vs. depletion discrimination, §3.2 confirmation/repair behaviors
- `tests/test_analytics.py` — WTF+RIF recharge, Theil-Sen slopes, lag correlation, stage proxy, risk
- `tests/test_forecast_leakage.py` — Forecast temporal splits, 182 d embargo, causal feature leakage
- `tests/test_seasonal.py` — Seasonal schema, no fabricated dates/coords, causal QC, seasonal forecast embargo, API coords
- `tests/test_alerts.py` — QC-validated-only alerts, persistence, hysteresis, cooldown, dedup, surge suppression
- `tests/test_grounding.py` — RAG `[doc, page]` citation verifier, refusal threshold, extractive fallback
- `tests/test_translation.py` — Multilingual templates, protected tokens, Bhashini timeout & offline fallback
- `tests/test_governance.py` — JWT RBAC, 5-state ticket machine, geo-tagged officer reports, slope-based closure
- `tests/test_weather.py` — Weather providers/cells/storage compaction, provenance on all values, role gating, offline cache fallback, weather alerts & RAG state
- `tests/test_e2e_pipeline.py` — Full 9-step orchestrator pipeline

### Frontend Unit Tests (`frontend/src/explorer/`)
- `frontend/src/explorer/wells.test.js` — Coordinate filtering and GeoJSON mapping (`npm test` via `node --test`)

### Evaluation & Smoke Scripts (`eval/`)
- `eval/run_all.py`, `eval/report.py`, `eval/netguard.py` — Full eval runner generating `eval/eval_summary.json` and `EVAL_REPORT.md` (with in-process non-loopback socket blocking for network-off latency testing)
- `eval/eval_qc.py`, `eval/eval_forecast.py`, `eval/qc_report.json`, `eval/forecast_report.json`, `eval/forecast_backtest.json`, `eval/seasonal_forecast_report.json`
- `eval/smoke.py`, `eval/smoke_analytics.py`, `eval/smoke_forecast.py`, `eval/smoke_rag.py`

---

## Commit Timeline (`7f54000` → `2182e04`)

1. `7f54000` — Repo scaffold (`Makefile`, Docker, `backend/` & `frontend/` shells, `Architechture.md`)
2. `2838347` — Persistence layer (`backend/db.py`)
3. `d829d28` — Synthetic DWLR series generator (`backend/qc/synth.py`)
4. `1bed1de` — Ingestion, schema mapper, FastAPI + WebSocket endpoints, replay simulator
5. `c4bb72f` — Fault injector with seen & held-out splits
6. `27698b9` — QC engine, discriminator, evaluation scripts, tests, API wiring
7. `7fed966` — QC L1/L2/L3 refinements
8. `5c7b17f` — Discriminator evidence fusion, step-offset gate, `k`-confirmation, causal repair
9. `2392315` — Initial QC evaluation report
10. `a5f9bc8` — §3.2 confirmation tests and updated QC evaluation report
11. `1f804e2` — Analytics §3.3 (WTF+RIF, Theil-Sen, lag corr, stage proxy, risk) + Windows `run.ps1` / `run.bat`
12. `bfce538` — Forecasting §3.4 (6 models, embargoed splits, conformal PIs, ONNX/torch.export, backtest)
13. `5a4e1a8` — Grounded RAG §3.6 (corpus fetch, PyMuPDF chunking, e5+FAISS+BM25 RRF, reranker, Ollama + verifier + extractive fallback)
14. `aaf6650` — `run.ps1` exit-code smoke runner & offline HuggingFace cache flag
15. `e7af65e` — Initial `LIMITATIONS.md` & failed corpus re-fetch notes in `SOURCES.md`
16. `47bbb48` — RAG schema-constrained JSON (`qwen2.5:3b`) + code-attached citations + SHA-256 PDF deduplication
17. `a68a81e` — QC shape/neighbor/rain features, held-out `flatline_jitter`, near-flat & corroboration gates
18. `ed06b6a` — RAG top-12 rerank @256 tok, LLM `keep_alive` + warmup, verifier refusal thresholds
19. `e75eca5` — Alerts §3.5 (`Watch`/`Warning`/`Critical`, persistence, hysteresis, dedup, cooldown, monsoon & surge-day controls)
20. `18c96b1` — i18n §3.7 (Marathi/Hindi templates, Bhashini client, cache, offline-English fallback)
21. `b78dff1` — Governance §3.8 (HS256 JWT + 4-role RBAC, 5-state ticket machine, GPS officer reports, outcome closure, audit log)
22. `0fdc091` — 9-step async orchestrator (`forecast || rag`), startup preload, full FastAPI routes, content-based timestamp detection
23. `eb9232a` — Frontend §3.9 (login + 4 role dashboards, Leaflet map, Recharts trend chart, pipeline timeline, officer PWA, CSV/PDF export, norms banner)
24. `97c8249` — Full evaluation suite (`eval/run_all.py`, `eval/report.py`, `netguard.py`), seasonal-anomaly decline & corroborated depletion alerts, `README.md`
25. `d2161f0` — Generated `EVAL_REPORT.md` & updated `LIMITATIONS.md`
26. `20837b3` — Seasonal ingestion (`year+season+depth`), nominal CGWB periods, seasonal QC/analytics/forecast/alerts, resolution-aware orchestrator
27. `bc5d6fb` — App-shell UI redesign, `/map` risk & `has_coords`, `/summary`, `/pipeline/last`, `StationBrowser`, `StationDetail`, seasonal CSV/PDF & chart
28. `0590248` — Seasonal tests, URL-safe well IDs, `eval/seasonal_forecast_report.json`, seasonal `LIMITATIONS.md` updates
29. `dc7baab` — 3D Groundwater Explorer (`Explorer3D.jsx` with MapLibre terrain + offline 2D fallback, `wells.js`, `wells.test.js`)
30. `d83ce14` — CORS headers on unhandled DB errors + Supabase/dataset import integration (`alembic` `0001..0002`, `DATASET_IMPORT_REPORT.md`, `PROJECT_CONTEXT.md`)
31. `b92b323` — Weather Phase 1 (IMD/Open-Meteo adapters, 0.25° cell mapping, `alembic` `0003`, normals, backfill/refresh jobs, `/weather/*` endpoints)
32. `14c28a3` — Weather Phase 2 (precomputed weather-groundwater Spearman analytics, rain lag, summer Tmax vs. decline)
33. `d209885` — Weather Phase 3 (origin-only weather forecast features, weather-vs-groundwater evaluation, stress proxy modifier)
34. `4014913` — Weather Phase 4 (weather alerts on `AlertEngine`, missing/stale weather suppression logging, weather fields in RAG `State`)
35. `67abb93` — Weather Phase 5 (lazy `Weather.jsx` UI, season-aligned charts, station weather evidence, `WeatherAlertEvidence.jsx`)
36. `cec9f8d` — Weather COPY-safe value conversion + role/provenance/offline cache tests
37. `20ea71d` — Weather storage compaction (`alembic` `0004`: `weather_sources`, compact season aggregates, 90-day `weather_recent`)
38. `2182e04` — `Explorer3D` severity filters, label fixes, and documentation updates
