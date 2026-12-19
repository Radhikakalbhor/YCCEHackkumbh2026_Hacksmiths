# NeerSetu — groundwater DWLR monitoring, QC and decision support

Ingest any DWLR file or stream → QC (rules, statistics, Isolation Forest) → **fault-vs-depletion discriminator** →
recharge/extraction analytics → 6-model forecasts (7 d / 1 m / 6 m) → alerts (QC-validated data only) → grounded,
cited recommendations (local RAG + LLM) → Marathi/Hindi alerts → governance tickets with data-driven outcomes.
Design: `Architechture.md`. Results: `EVAL_REPORT.md` (**synthetic data**). Caveats: `LIMITATIONS.md`.

## Quick start (Windows, `.venv`)
```powershell
.\run.ps1 setup        # pip install -r requirements.txt + create DB
.\run.ps1 train        # QC discriminator + forecast models (fixed seeds)
.\run.ps1 rag-fetch    # cache policy PDFs → data/policy_docs (SOURCES.md)
.\run.ps1 rag-index    # chunk + embed + FAISS/BM25 index
ollama pull qwen2.5:3b # optional local LLM (extractive fallback without it)
$env:NEERSETU_NEW_PASSWORD="..."; python -m backend.governance.auth create-user admin ADMIN
.\run.ps1 run          # API on :8000 (preloads all models)
.\run.ps1 frontend     # React app on :5173
.\run.ps1 test         # all tests        .\run.ps1 smoke   # one-line pass/fail per module
.\run.ps1 eval         # full evaluation → eval/eval_summary.json + EVAL_REPORT.md
```
Linux/Docker: `docker compose up` (Makefile targets mirror run.ps1).

## Layout (§6)
| path | what |
|---|---|
| `backend/ingest` | schema mapper (unit/timestamp/column auto-detect), upload/POST/WS, replay simulator |
| `backend/qc` | L1/L2/L3 QC, evidence features, discriminator, fault injector, causal repair |
| `backend/analytics` | WTF + RIF recharge, Theil-Sen slopes, rain lag, stage-of-extraction **proxy**, risk rules |
| `backend/forecast` | leakage-safe features/splits, 6 models, conformal intervals, ONNX export |
| `backend/alerts` | Watch/Warning/Critical with persistence, hysteresis, cooldown, dedup, monsoon awareness |
| `backend/rag` | corpus fetch, PyMuPDF chunking, e5 + FAISS/BM25 + reranker, citation verifier |
| `backend/i18n` | Bhashini client (3 s), cache, mr/hi templates, offline-English fallback |
| `backend/governance` | JWT RBAC (4 roles + ADMIN), ticket state machine, audit log |
| `backend/rainwater` | Rainwater harvesting calculator, CGWB/BIS recommender, GIS, analytics bridge, governance |
| `backend/api` | FastAPI app + 9-step async orchestrator + `/weather/*` + `/rainwater/*` routers |
| `frontend` | Role dashboards, Rainwater Harvesting Planner, Leaflet map, 3D Explorer, trend charts, officer PWA |
| `eval`, `tests` | evaluation suite (network-off latency), unit/e2e tests |

## API essentials
`POST /upload` (multipart file) · `POST /ingest` (JSON) · `WS /ws/stream` · `POST /replay` (speed = data-s per s) ·
`WS /ws/events` (pipeline steps, alerts) · `POST /auth/login` · `GET /map` · `GET /stations/{id}/series` ·
`GET /alerts?lang=mr` · ticket transitions `POST /tickets/{id}/{decision_support|assign|report|close}` ·
`GET /export/{id}.csv|.pdf` · Rainwater Planner `POST /rainwater/{calculate|assessments|interventions}` &
`GET /rainwater/{layers|nearby-stations|interventions/{id}/performance}` (see [docs/RAINWATER_HARVESTING.md](docs/RAINWATER_HARVESTING.md)) ·
AI LSTM Prediction `GET /forecast/lstm/{status|stations|metrics|predict|history}` & `POST /forecast/lstm/train` (see [docs/LSTM_FORECASTING.md](docs/LSTM_FORECASTING.md)).

## Configuration (env)
`NEERSETU_DB`, `NEERSETU_JWT_SECRET`, `NEERSETU_LLM` (default qwen2.5:3b), `OLLAMA_URL`,
`BHASHINI_USER_ID`/`BHASHINI_API_KEY` (or `BHASHINI_INFERENCE_URL`/`_KEY`), `NEERSETU_RAG_TOP_N`,
`NEERSETU_REQUIRE_AUTH_INGEST=1` to require a JWT on ingestion.

## Honesty notes
All reported metrics are on simulated data. Specific-yield / infiltration norms are **unverified placeholders**
(GEC-2015 PDF unavailable) and are flagged in the UI and PDF briefs. The stage of extraction is a proxy.
Rainwater harvesting calculations tag all values (`measured`/`reference`/`estimated`/`simulated`), omit monthly charts or
structure dimensions when real inputs are absent, and report pre/post DWLR changes strictly as associations (`Attribution not established`).
