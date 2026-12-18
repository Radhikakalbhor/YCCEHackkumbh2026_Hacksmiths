# NeerSetu — Complete Project Context & AI Handoff Guide

> **Purpose of this document:** A self-contained technical briefing so any AI assistant (or new engineer) can understand the entire **NeerSetu** codebase, architecture, data flow, models, APIs, frontend, evaluation results, and limitations without modifying any code.

---

## 1. Executive Summary

**NeerSetu** is an end-to-end groundwater **DWLR (Digital Water Level Recorder)** monitoring, quality-control (QC), forecasting, and decision-support platform.

Core flow:
1. **Ingest** any DWLR file or stream (CSV/XLSX/JSON/WebSocket/replay) with automatic column, unit, and timestamp detection.
2. **QC & Fault-vs-Depletion Discrimination** using rules (L1), rolling statistics (L2), Isolation Forest (L3), neighbour/rainfall evidence fusion, a trained classifier (`NORMAL`, `SENSOR_SPIKE`, `SENSOR_FLATLINE`, `SENSOR_DRIFT`, `GAP`, `TRUE_DEPLETION`), and causal repair.
3. **Hydrological Analytics** (WTF + RIF recharge estimation, Theil-Sen slopes, rainfall response lag, stage-of-extraction *proxy*, risk categorization).
4. **Multi-Horizon Forecasting** (7-day, 1-month, 6-month) across 6 models with split-conformal 90% prediction intervals and ONNX Runtime inference.
5. **Alerting** (`Watch` / `Warning` / `Critical`) evaluated **only on QC-validated readings**, with persistence, hysteresis, cooldown, deduplication, and monsoon/surge awareness.
6. **Grounded Policy RAG** using a local PDF policy corpus (PyMuPDF chunking, `e5` embeddings + FAISS + BM25 RRF + cross-encoder reranking) and local Ollama (`qwen2.5:3b` by default) with strict `[doc, page]` citation verification and extractive fallback.
7. **Multilingual Alerts** via Bhashini ULCA client (3 s timeout) with offline Marathi (`mr`) and Hindi (`hi`) templates and English fallback.
8. **Governance & Field Workflow** with JWT RBAC (4 operational roles + `ADMIN`), immutable `readings_raw`, audit logging, and a 5-state ticket lifecycle where closure (`OUTCOME`) is **data-driven** (comparing pre-alert vs post-report validated water-level slopes).
9. **Frontend** built in React + Vite with Leaflet station map, Recharts trend charts, live WebSocket pipeline timeline, CSV/PDF export, and an offline-capable Field Officer PWA.

---

## 2. End-to-End 9-Step Pipeline (`backend/api/orchestrator.py`)

Every ingestion batch (via `/upload`, `/ingest`, `/ws/stream`, or `/replay`) runs through `Orchestrator._run()` in 9 tracked steps, emitting `pipeline_step` WebSocket events (`start` / `done` / `error`, elapsed time, duration, summary):

1. **`ingest`** — Parse file/JSON, auto-map schema/units/timestamps, store raw rows immutably in `readings_raw`, audit log.
2. **`qc_layers`** — Run L1 (rules), L2 (statistics), and L3 (Isolation Forest) on regularized series.
3. **`classification`** — Fuse station + neighbour + rainfall evidence, run the fault-vs-depletion discriminator, apply causal repair, write `readings_clean` and `qc_events`.
4. **`analytics`** — Compute recharge, Theil-Sen slopes, rainfall lag, stage-of-extraction proxy, and risk level.
5. **`forecast`** *(runs in parallel with step 7)* — Run inference for 7d / 1m / 6m horizons with conformal intervals and store in `forecasts`.
6. **`risk_alerts`** — Run `AlertEngine` on `validated_daily()` (drops sensor faults, gaps, and provisional readings).
7. **`rag`** *(runs in parallel with step 5)* — Build structured `State` query from DWLR-derived metrics, retrieve & rerank policy chunks, generate & verify `[doc, page]` grounded recommendations.
8. **`translation`** — Translate alert/recommendation outputs (`en`, `mr`, `hi`) via `Translator` (Bhashini or offline templates).
9. **`tickets_push`** — Open/dedup governance tickets for alerts and broadcast events over `/ws/events`.

All models and indexes are preloaded once at startup via `Services.load()` (setting `HF_HUB_OFFLINE=1` when `data/processed/rag/index_meta.json` exists). SQLite writes are serialized via an `asyncio.Lock` while heavy compute runs in worker threads.

---

## 3. Repository Layout

| Path | Responsibility |
|---|---|
| `Architechture.md` | Original system design specification |
| `README.md` | Quick start, layout summary, API essentials, env vars |
| `EVAL_REPORT.md` | Latest evaluation metrics (on **synthetic** DWLR data + real policy PDFs) |
| `LIMITATIONS.md` | Detailed caveats, missing data, unverified norms, and model limitations |
| `run.ps1` / `run.bat` / `Makefile` | Task runners (`setup`, `train`, `rag-fetch`, `rag-index`, `run`, `frontend`, `test`, `smoke`, `eval`) |
| `docker-compose.yml` / `Dockerfile.backend` | Containerized setup |
| `backend/config.py` | Paths, constants, neighbour radius, environment configuration |
| `backend/db.py` | SQLite (WAL) / Postgres-compatible DDL, `readings_raw` immutability triggers, `audit_log` |
| `backend/ingest/` | `mapper.py` (column/unit/timestamp auto-detect), `service.py`, `replay.py` |
| `backend/qc/` | `rules.py` (L1), `stats.py` (L2), `iforest.py` (L3), `regularize.py`, `features.py`, `discriminator.py`, `repair.py`, `engine.py`, `pipeline.py`, `synth.py`, `faults.py`, `train.py` |
| `backend/analytics/` | `recharge.py` (WTF + RIF, Theil-Sen rolling slopes, rain lag, stage proxy), `norms.json` (`_verified: false` placeholders) |
| `backend/forecast/` | `data.py`, `features.py`, `models.py`, `train.py`, `infer.py`, `metrics.py` |
| `backend/alerts/` | `engine.py` (`AlertEngine`, `AlertConfig`, `validated_daily`, `alert_state` persistence) |
| `backend/rag/` | `sources.json`, `fetch.py`, `chunking.py`, `index.py`, `engine.py` |
| `backend/i18n/` | `translate.py` (Bhashini ULCA client, cache, `mr`/`hi` templates, offline fallback) |
| `backend/governance/` | `auth.py` (JWT RBAC), `workflow.py` (5-state ticket machine + data-driven outcome evaluation) |
| `backend/export/` | `reports.py` (CSV and ReportLab PDF export) |
| `backend/api/` | `main.py` (FastAPI app + routes), `orchestrator.py` (9-step pipeline), `bus.py` (WebSocket broadcast) |
| `frontend/` | React 18 + Vite app: `App.jsx`, `api.js`, 4 role pages, `StationMap.jsx`, `TrendChart.jsx`, `PipelineTimeline.jsx`, `NormsNotice.jsx`, `Panels.jsx`, PWA (`manifest.webmanifest`, `sw.js`) |
| `data/` | `raw/`, `processed/`, `policy_docs/` (`SOURCES.md`, `manifest.json`, cached PDFs) |
| `models/` | Trained QC discriminator, Isolation Forest, and forecast models (`.pt2`, `.onnx`, `meta.json`) |
| `eval/` | `eval_qc.py`, `eval_forecast.py`, `run_all.py`, `report.py`, `netguard.py`, `smoke*.py`, JSON outputs |
| `tests/` | Unit, leakage, grounding, schema, QC, and end-to-end tests (`pytest`) |

---

## 4. Database Schema (`backend/db.py`)

Designed for SQLite (MVP, WAL mode, foreign keys ON) with `ddl("postgres")` compatibility:
- `stations` — `station_id` (PK), `name`, `lat`, `lon`, `district`, `state`, `level_kind` (`depth` or `elevation`), `unit`, `cadence_s`, `meta`, `created_at`
- `readings_raw` — **Append-only** (`readings_raw_no_update` / `readings_raw_no_delete` triggers). Stores `batch_id`, `source`, `station_id`, `ts`, `ts_original`, `value_original`, `value_m`, `unit_original`, `discharge`, `rainfall_mm`, `payload`, `ingested_at`.
- `readings_clean` — `(station_id, ts)` PK; stores `value_raw_m`, `value_clean_m`, `label`, `provisional`, `confidence`, `repaired`, `updated_at`.
- `qc_events` — Per-layer / classification audit trail (`station_id`, `ts`, `layer`, `label`, `provisional`, `confidence`, `why`).
- `forecasts` — `station_id`, `issued_at`, `horizon` (`7d`/`1m`/`6m`), `target_ts`, `yhat`, `lo`, `hi`, `model`.
- `alerts` — `station_id`, `ts`, `alert_type`, `severity`, `message`, `status`, `qc_event_id`, `created_at`.
- `alert_state` — Persisted per-station state machine (`last_day`, `triggers`) so replays and restarts behave identically.
- `users` — `username`, `role` (`POLICYMAKER`, `RESEARCHER`, `WATER_MANAGER`, `FIELD_OFFICER`, `ADMIN`), `password_hash`.
- `tickets` — `alert_id`, `state` (`ALERT` → `DECISION_SUPPORT` → `FIELD_IMPLEMENTATION` → `GEO_TAGGED_OFFICER_REPORT` → `OUTCOME`), `assignee_id`, `notes` (JSON).
- `officer_reports` — `ticket_id`, `user_id`, `lat`, `lon`, `ts`, `notes`, `photo_path`.
- `audit_log` — `ts`, `actor`, `action`, `entity`, `entity_id`, `details`.

---

## 5. Key Subsystem Details

### 5.1 Ingestion (`backend/ingest/`)
- Accepts multipart files (`/upload`), JSON payloads (`/ingest`), WebSocket frames (`/ws/stream`), and simulated time-accelerated streams (`/replay`).
- `mapper.py` auto-detects timestamp columns, water-level columns, units, and `level_kind` (depth vs elevation), normalizing to meters and UTC ISO-8601.

### 5.2 Quality Control & Discriminator (`backend/qc/`)
- **L1 (`rules.py`)**, **L2 (`stats.py`)**, **L3 (`iforest.py`)** produce per-reading anomalies and features.
- **Evidence fusion (`features.py`, `pipeline.py`)** incorporates spatial neighbours (within `NEIGHBOR_RADIUS_KM`) and rainfall.
- **Discriminator (`discriminator.py`)** classifies readings into 6 classes: `NORMAL`, `SENSOR_SPIKE`, `SENSOR_FLATLINE`, `SENSOR_DRIFT`, `GAP`, `TRUE_DEPLETION`.
  - **Key rule:** A reading cannot become `TRUE_DEPLETION` without neighbour or rainfall-deficit corroboration; uncorroborated depletion defaults to `SENSOR_DRIFT` by design.
- **Causal repair (`repair.py`)** produces `value_clean_m` without future leakage.

### 5.3 Analytics (`backend/analytics/`)
- Water Table Fluctuation (WTF) and Rainfall Infiltration Factor (RIF) recharge calculations.
- Rolling 30-day Theil-Sen slopes (`theil_sen_rolling`), rainfall lag estimation, and a **stage-of-extraction proxy** (rolling 12-month decline/recharge ratio).
- **Important:** `backend/analytics/norms.json` has `"_verified": false` because the GEC-2015 report PDF failed to download; specific-yield and infiltration values are placeholders.

### 5.4 Forecasting (`backend/forecast/`)
- **6 models:** `persistence`, `seasonal_mean`, `xgboost`, `random_forest`, `gru`, `hybrid_xgb_gru`.
- **Horizons:** `7d`, `1m`, `6m` with split-conformal 90% prediction intervals calibrated on dev split.
- Leakage-safe chronological splits with 182-day embargo.
- PyTorch GRU / hybrid corrector exported as `torch.export` (`.pt2`) and `.onnx` (no `torch.jit.trace` in installed torch 2.16); live inference runs via ONNX Runtime.
- `_best_models()` selects the per-horizon model with lowest blind-holdout RMSE from `eval/forecast_report.json`.

### 5.5 Alert Engine (`backend/alerts/engine.py`)
- Operates strictly on `validated_daily()` (only confirmed `NORMAL` and `TRUE_DEPLETION` readings; provisional, gaps, and sensor faults are excluded).
- **5 triggers:**
  1. `depth`: current depth vs station's own season-specific historical percentiles (`P85` / `P95` / `P99`, requiring ≥ 365 days history).
  2. `decline`: 30-day Theil-Sen slope (`0.01` / `0.03` / `0.06` m/day, doubled during monsoon months 6–10; seasonal-anomaly based after 1 year).
  3. `forecast`: 1m/6m forecast crossing `P85` / `P95` / `P99`.
  4. `stage`: stage-of-extraction proxy (`Semi-critical` / `Critical` / `Over-exploited`).
  5. `depletion`: confirmed `TRUE_DEPLETION` readings from QC discriminator.
- **False-alarm controls:** 3-day persistence, hysteresis bands, 7-day cooldown, deduplication (one `OPEN` alert per `station × trigger`), monsoon threshold multiplier, and monsoon surge-day suppression (`|daily change| > 0.3 m/day`).

### 5.6 Grounded RAG (`backend/rag/`)
- **Corpus:** Policy PDFs cached in `data/policy_docs/` (9 of 14 downloaded; 5 failed due to TLS/cert issues—see `LIMITATIONS.md`). SHA-256 deduplication skips duplicate PDFs.
- **Chunking & Indexing:** PyMuPDF section-aware chunking (`chunking.py`), `e5` embeddings + FAISS + BM25 with Reciprocal Rank Fusion (RRF), and cross-encoder reranking (`cross-encoder/mmarco-mMiniLMv2-L12-H384-v1`).
- **Generation & Verification:** Deterministic query built from structured `State` dataclass (never raw user free text). Ollama (`qwen2.5:3b` by default) is constrained via JSON schema (`S1..Sk` source labels). Code attaches `[doc, page]` citations and runs a word-overlap verifier; if Ollama is unavailable, an extractive fallback is used.

### 5.7 Governance & RBAC (`backend/governance/`)
- **Roles:** `POLICYMAKER`, `RESEARCHER`, `WATER_MANAGER`, `FIELD_OFFICER`, `ADMIN`.
- **Ticket State Machine:**
  `ALERT` → `DECISION_SUPPORT` (requires cited recommendations or explicit no-grounded result) → `FIELD_IMPLEMENTATION` (assigned to a `FIELD_OFFICER`) → `GEO_TAGGED_OFFICER_REPORT` (assigned officer submits GPS + timestamp + notes + optional photo; computes distance to station) → `OUTCOME` (requires ≥ 14 days of post-report QC-validated readings; compares pre-alert vs post-report Theil-Sen slope against `EFFECT_M_PER_DAY = 0.005`).

### 5.8 FastAPI Endpoints (`backend/api/main.py`)
- **Auth:** `POST /auth/login`, `POST /auth/users`, `GET /auth/me`
- **Ingestion & Replay:** `POST /upload`, `POST /ingest`, `WS /ws/stream`, `POST /replay`, `GET /replay/{rid}`, `DELETE /replay/{rid}`
- **Live Events:** `WS /ws/events`
- **Data & Monitoring:** `GET /health`, `GET /map`, `GET /stations`, `GET /stations/{station_id}/series`, `GET /stations/{station_id}/qc_events`, `GET /alerts`, `GET /alerts/counts`, `GET /forecasts/{station_id}`, `GET /metrics`, `GET /norms`
- **Governance:** `GET /tickets`, `GET /users/officers`, `POST /tickets/{tid}/decision_support`, `POST /tickets/{tid}/assign`, `POST /tickets/{tid}/report`, `POST /tickets/{tid}/close`, `GET /tickets/{tid}/outcome`, `GET /audit`
- **i18n & Export:** `POST /translate`, `GET /export/{station_id}.csv`, `GET /export/{station_id}.pdf`

### 5.9 Frontend (`frontend/`)
- React 18 + Vite + Leaflet (`leaflet.markercluster`) + Recharts.
- Role-based dashboards: `Policymaker.jsx`, `Researcher.jsx`, `WaterManager.jsx`, `FieldOfficer.jsx` (with `ADMIN` able to switch between all 4).
- `NormsNotice.jsx` displays the unverified-norms banner.
- `PipelineTimeline.jsx` renders live 9-step WebSocket progress.
- `FieldOfficer.jsx` + `public/manifest.webmanifest` + `public/sw.js` support GPS capture and offline report queuing.

---

## 6. Evaluation Summary (`EVAL_REPORT.md`)

> **Caveat:** All time-series metrics are on **synthetic data** (`backend/qc/synth.py` + fault injector). Policy corpus is real.

- **QC Discriminator (held-out unseen fault types, 37,944 confirmed decisions):**
  - Macro-F1: **0.7952** (`NORMAL` F1/P/R: 0.819 / 0.953; `GAP`: 1.000 / 1.000; `SENSOR_FLATLINE`: 1.000 / 0.868; `SENSOR_SPIKE`: 1.000 / 0.626; `TRUE_DEPLETION`: 0.871 / 0.652; `SENSOR_DRIFT`: 0.553 / 0.374).
  - Ablation (raw vs QC-validated): median depletion detection latency improved from **11.0 days** (raw) to **3.0 days** (QC-validated), with 3/3 depletion recall.
- **Forecasting (blind holdout, split 2021-10-11, 182 d embargo, test from 2023-11-16):**
  - Best 7d RMSE: `hybrid_xgb_gru` (0.430 m, skill 0.307 vs persistence) & `random_forest` (0.433 m, skill 0.296).
  - Best 1m RMSE: `random_forest` (0.767 m, skill 0.783).
  - Best 6m RMSE: `random_forest` (1.122 m, skill 0.936).
- **Grounded RAG (`qwen2.5:3b`, 12 structured-state queries):**
  - 12/12 grounded, **100.0%** (55/55) served lines carried valid `[doc, page]` citations, 3 LLM lines rejected by verifier, off-topic refusal rate 1.0, median latency 7,292 ms.
- **End-to-End Latency (Network OFF, non-loopback sockets blocked, 5 files × 6 stations × 420 days × 6-hourly ≈ 10k rows):**
  - Median **11.17 s**, p95 **15.25 s** (within 60 s budget); startup preload 7.06 s.

---

## 7. Known Limitations (`LIMITATIONS.md`)

1. **Synthetic data only:** No real DWLR series evaluated; rainfall response lag is 0 days on synthetic data.
2. **Unverified norms:** `backend/analytics/norms.json` (`_verified: false`) uses placeholder specific-yield / infiltration values; `stage_of_extraction` is a rolling 12-month proxy.
3. **Weakest areas:** `SENSOR_DRIFT` QC recall (0.37 overall, 0.43 on offsets ≥ 0.1 m); 7-day forecast skill vs persistence (0.04–0.31); stage-proxy forecast skill; first-year alert false alarms before 365 days of history exist.
4. **Missing external data:** No ET, temperature, soil (NBSS layer), land-use, or demand data.
5. **RAG corpus gaps:** 5 of 14 policy PDFs failed automated download (`gec2015`, `nagpur_brochure`, `saoner_amp_2024`, `mh_gw_act_note`, `mh_wl_bulletin_aug2025`); `gec2015.pdf` on disk is a duplicate of `nagpur_naquim_2021.pdf` (skipped by SHA-256).
6. **Bhashini live API untested** (no credentials); offline `mr`/`hi` templates work for alerts, free text falls back to English.

---

## 8. Commands to Run & Verify (`run.ps1`)

```powershell
.\run.ps1 setup        # pip install -r requirements.txt + create DB
.\run.ps1 train        # train QC discriminator + forecast models (fixed seeds)
.\run.ps1 rag-fetch    # download policy PDFs -> data/policy_docs
.\run.ps1 rag-index    # chunk + embed + build FAISS/BM25 index
.\run.ps1 run          # start FastAPI backend on :8000
.\run.ps1 frontend     # start React/Vite frontend on :5173
.\run.ps1 test         # run pytest suite
.\run.ps1 smoke        # one-line pass/fail smoke checks per module
.\run.ps1 eval         # run full eval suite -> eval/eval_summary.json + EVAL_REPORT.md
```
