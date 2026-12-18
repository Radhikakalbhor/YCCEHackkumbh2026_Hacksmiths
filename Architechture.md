 SDG-04 Groundwater Crisis OS: Full Architecture and Workflow

## 1. What actually wins

| Rubric item | Pts | What it really tests |
|---|---|---|
| QC and anomaly discrimination | 25 | Sensor fault vs. real depletion, live |
| Forecasting and recharge rigor | 25 | Baselines vs. LSTM/hybrid, strict temporal holdouts, no leakage |
| Grounded interventions | 20 | Every recommendation cites a retrieved policy document |
| Governance and multilingual | 15 | Alert → Outcome loop, 4 role views, offline fallback |
| Systems, GIS UX, latency | 15 | Under 60 s, CSV/PDF export, smooth UI |

*Disqualifier traps to design against:*
- A fault flagged as an aquifer drop.
- Future leakage.
- Ungrounded LLM advice.
- Hardcoded demo files.
- A governance loop that doesn't persist.
- Exceeding the false-alarm cap on surge days.

## 2. System architecture


┌──────────────┐   ┌───────────────────────────────────────────────────────────┐
│ DATA SOURCES │   │                    BACKEND (FastAPI, async)               │
│ DWLR stream  │──▶️│ 1 Ingest ─▶️ 2 QC Engine ─▶️ 3 Fault/Depletion Classifier   │
│ (CSV/JSON/WS)│   │                │                    │                     │
│ IMD/ERA5/    │   │         clean + flagged        TRUE_DEPLETION only        │
│ MODIS/NBSS   │   │             series                   │                    │
│ Policy PDFs  │   │                ▼                     ▼                    │
└──────────────┘   │ 4 Analytics ─▶️ 5 Forecast ─▶️ 6 Risk + Alert Engine        │
                   │ (recharge,      (3 horizons)          │                   │
                   │  slope, SoE)                          ▼                   │
                   │                          7 RAG (retrieve + cite)          │
                   │                                       ▼                   │
                   │                          8 Translation (Bhashini→cache→EN)│
                   │                                       ▼                   │
                   │                          9 Governance workflow + tickets  │
                   └───────────────┬───────────────────────────────────────────┘
                                   │ WebSocket (live events) + REST
        ┌──────────────────────────▼──────────────────────────┐
        │ FRONTEND: 4 role dashboards, GIS map, trends,       │
        │ pipeline timeline, officer PWA, CSV/PDF export      │
        └─────────────────────────────────────────────────────┘
   Storage: PostgreSQL + PostGIS (or SQLite + DuckDB for MVP), FAISS/Chroma, model files on disk


*Recommended stack* (suited to a team of 4–5 at an intermediate level):
- *Backend:* Python, FastAPI, Pydantic, asyncio.
- *Data and ML:* pandas/Polars, scikit-learn, XGBoost, PyTorch (LSTM/GRU), statsmodels, ruptures.
- *Storage:* Postgres with PostGIS. SQLite is a valid fallback if time is short.
- *RAG:* PyMuPDF, bge-m3 or multilingual-e5 embeddings, FAISS or Chroma, BM25, and a local LLM (Qwen/Llama via Ollama) with an extractive fallback.
- *Frontend:* React + Vite, Leaflet or MapLibre, Recharts or ECharts, WebSockets. Streamlit is faster but costs you UX points.
- *Export:* ReportLab or WeasyPrint for PDF, plain CSV.
- *Ops:* Docker Compose, Makefile (make setup, make run, make eval).

## 3. Module-by-module design

### 3.1 Ingestion
- Accept three input paths: file upload (CSV/JSON), a POST /ingest endpoint, and a WebSocket stream.
- Include a *replay simulator* with a speed factor (for example, 6 hours of data per second). This is how you demo 6-hourly data in 60 seconds. It must replay any file the judges hand you, not just yours.
- Handle schema variation with flexible column mapping (timestamp, water_level, station_id, lat, lon, optionally discharge). Auto-detect units and timestamp formats.
- Store raw data immutably. Cleaned data goes into a separate table, so the QC ablation can compare both.

### 3.2 QC engine (25 points)
Run three layers in order:

| Layer | Checks |
|---|---|
| L1 Rule-based | Physical range (depth 0 to roughly 150 m); max plausible rate of change per 6 h; flatline (zero variance over N readings); missing or duplicate timestamps against the 6-hour cadence; out-of-order data; unit jumps |
| L2 Statistical | Hampel filter (rolling median/MAD); STL residual z-score; CUSUM or Page-Hinkley for drift; rolling variance collapse |
| L3 ML | Isolation Forest on window features; optionally an autoencoder |

*The discriminator is the heart of the system.* Don't just detect anomalies; classify them. Output one of NORMAL | SENSOR_SPIKE | SENSOR_FLATLINE | SENSOR_DRIFT | GAP | TRUE_DEPLETION.

| Signal | Sensor fault | Real depletion |
|---|---|---|
| Shape | 1–2 point excursion, then reverts | Persistent, smooth, continues in the same direction |
| Rate | Physically implausible (metres in hours) | Consistent with aquifer physics and past pumping drawdown |
| Autocorrelation | Breaks it | Preserves it |
| Neighbor stations | Uncorroborated | Correlated with nearby stations |
| Context | No rainfall deficit | Rain deficit, high ET, high extraction demand |
| Sensor history | Prior faults, flatlines | Healthy history |

Implementation: an *evidence-fusion* step. Compute features per candidate event (magnitude, reversion within k readings, persistence, slope consistency, neighbor correlation, rainfall anomaly, sensor health score). Feed them to a small gradient-boosted classifier, with hard rule gates on top. Use a *confirmation window*: hold a candidate for k readings before escalating to a crisis. Mark it provisional in the UI immediately, so judges see instant feedback.

*Training data: a fault-injection library* applied to clean historical series. Inject spikes, flatlines, linear and exponential drift, step offsets, dropout gaps, noise bursts, and *synthetic realistic depletion* (ramps with plausible drawdown slopes). Train on some fault types and magnitudes and hold out others, then report generalization. This is your defence against "judges inject something you haven't seen."

*Repair:* keep the raw value plus a flag. For modelling, impute causally (Kalman or state-space smoother, or linear interpolation using past data only). Never use future values to fill gaps.

*Cold-start handling:* the unseen station may have little history. Make the models *station-agnostic*: normalise per station using robust online stats, and use a global model plus station-level static features. Add a single-station fallback for when there are no neighbors.

### 3.3 Recharge and extraction analytics
- *Recharge (Water Table Fluctuation method):* R = Sy × Δh over the monsoon rise. Use specific-yield norms from the GEC-2015 methodology for Deccan basalt (verify exact values from the document). Cross-check with the rainfall infiltration factor method.
- *Daily and seasonal recharge index:* normalise recharge against rainfall and the station's historical range.
- *Water-table slope:* Theil-Sen over 7-day, 30-day, and 90-day windows. Remember that depth-to-water increasing means depletion.
- *Rainfall correlation:* lagged cross-correlation and rolling Spearman correlation, to estimate the response lag.
- *Stage of extraction (%):* (Gross annual extraction ÷ Net annual groundwater availability) × 100. CGWB categories are Safe (<70%), Semi-critical (70–90%), Critical (90–100%), and Over-exploited (>100%). For a daily or live version, use a rolling 12-month dynamic stage built from extraction-demand records, ET, and crop-area data, and label it as a proxy.
- *Aquifer risk classification:* combine stage, long-term trend, current depth percentile against the station's history, and slope into Low/Moderate/High/Critical. Use transparent rules or a small tree model, so you can explain it.

### 3.4 Forecasting engine (25 points)
*Targets:* GWL and stage of extraction at 7 days, 1 month, and 6 months.

*Features:*
- Lagged levels and rolling stats.
- Rainfall accumulations and SPI.
- ET and temperature.
- Seasonality (sin/cos of day of year).
- Neighbor-station levels.
- Static soil, land-use, and demand layers.

*Models:*
1. Persistence.
2. Seasonal mean (climatology).
3. XGBoost.
4. Random Forest.
5. LSTM/GRU, using a ~90-day encoder window with a direct multi-horizon head.
6. Hybrid: XGBoost plus an LSTM residual corrector, or an ensemble.

*Leakage rules (a disqualifier, so enforce them in code):*
- Split by time. Example: train 2015–2021, dev 2022–2023, blind 2024–25, adjusted to what data you get.
- Use a purged gap (embargo) at least as long as the horizon between train and test.
- Fit scalers and imputers on train only.
- Never feed actual future rainfall, ET, or temperature into the forecast. For 6-month forecasts, use climatology or the seasonal outlook instead.
- Use rolling-origin backtests, with no shuffling.
- Add an automated leakage test to CI (a unit test that asserts no feature timestamp exceeds the forecast origin).

*Metrics:* RMSE, MAE, NSE, KGE, and skill score against persistence, for each horizon. Add prediction intervals with conformal prediction or quantile regression.

*Live update:* pre-trained weights are loaded at startup. Each new reading triggers incremental feature updates and inference in under a second per horizon. Export to ONNX or TorchScript for CPU speed.

### 3.5 Alert engine and crisis logic
- *Triggers:* absolute depth threshold per station (for example, a percentile of historical pre-monsoon depth), sustained rate of decline, forecast threshold crossing within a horizon, and stage-of-extraction category.
- *Severity levels:* Watch, Warning, Critical.
- *Alerts fire only on QC-validated data.*
- *False-alarm control* (the checklist names a surge-day false-alarm cap): hysteresis, cooldown, deduplication, a persistence requirement, and monsoon-aware thresholds, since rapid rises and falls on surge days are normal. Measure and report false alarms per station-month.

### 3.6 Grounded RAG (20 points)
- *Corpus:* Atal Bhujal Yojana guidelines, CGWB NAQUIM and aquifer reports for Nagpur and Vidarbha, the Nagpur district groundwater brochure, the Maharashtra Groundwater (Development and Management) Act 2009, GSDA Maharashtra documents, the national drought management manual, Jal Shakti Abhiyan materials, and CGWB extraction guidelines. Download and cache all of them locally.
- *Pipeline:* parse PDFs, split into section-aware chunks (about 500–800 tokens, with overlap), attach metadata (document, page, region, intervention type, severity), and embed locally. Retrieve with hybrid search (BM25 plus dense) and rerank.
- *Query:* build it from the *structured state* (block, aquifer type, stage, slope, forecast, season, severity), not from free text. That is what makes the advice grounded in DWLR state.
- *Generation:* the LLM may only compose from retrieved chunks. Every recommendation must carry a [doc, page] citation, enforced by a verifier. If retrieval confidence is below a threshold, say "no grounded recommendation found" instead of improvising.
- *Fallback:* if the local LLM is slow or fails, return an extractive answer (top chunks plus citations).

### 3.7 Multilingual alerts
- Bhashini translation API (register for keys early), with a 3-second timeout.
- Cache translations, and pre-translate fixed alert templates in Marathi, Hindi, and a few more languages.
- On any failure, fall back to *offline English*, shown with a visible "offline mode" tag. Test with the network off.
- Keep numbers, station IDs, and citations out of translation, and substitute them back in afterward.

### 3.8 Governance workflow
State machine: ALERT → DECISION_SUPPORT → FIELD_IMPLEMENTATION → GEO_TAGGED_OFFICER_REPORT → OUTCOME

*Tables* (persisted): stations, readings_raw, readings_clean, qc_events, forecasts, alerts, tickets, officer_reports (with lat/lon, timestamp, notes, optional photo), audit_log, users.

*Roles (JWT-based RBAC), four dashboards:*

| Role | Sees |
|---|---|
| Policymaker | State/district risk map, alert counts, intervention outcomes, PDF briefs |
| Researcher | QC events, model metrics, raw vs clean data, CSV export |
| Water Manager | Station detail, forecasts, tickets, assignment |
| Field Officer | Mobile PWA: assigned tickets, GPS-tagged report submission |

*Outcome closure:* after an intervention, track the post-intervention water-level response and close the loop with data, not just a manual status flag.

### 3.9 Frontend and GIS
- Map with stations coloured by risk, with clustering and layer toggles (rainfall, soil, risk).
- Trend view: raw vs clean series, QC flags overlaid, forecast bands, and rainfall.
- *A live pipeline timeline panel* that shows each stage with elapsed seconds. This is excellent for judges.
- CSV and PDF export, where the PDF includes charts, alert details, and citations.

## 4. The 60-second latency budget

| Step | Budget |
|---|---|
| Ingest and parse | ~2 s |
| QC and classification | ~3 s |
| Analytics | ~2 s |
| 3 forecasts | ~5 s |
| Risk and alert | ~1 s |
| RAG retrieval and generation | ~15 s |
| Translation | ~3 s |
| Ticket creation and UI push | ~2 s |
| *Total* | *~33 s, leaving buffer* |

*Tactics:*
- Preload everything at startup (models, index, embeddings).
- Stream partial results to the UI over WebSocket as each step completes.
- Run RAG and forecasting in parallel after classification.
- Cache the embeddings and the local LLM's warm state.
- Keep an extractive fallback path ready.

## 5. Evaluation plan (feeds EVAL_REPORT.md)

1. *QC ablation:* raw pipeline vs. QC-validated pipeline. Report false crises triggered, fault precision/recall per fault type, true-depletion recall, and detection latency.
2. *Forecast table:* all six models × three horizons × RMSE/MAE/NSE/KGE, on the blind holdout.
3. *Surge-day false-alarm rate.*
4. *Grounding check:* percentage of recommendations with a valid citation.
5. *End-to-end latency:* median and p95 across repeated runs on unseen streams.
6. *Reproducibility:* fixed and logged seeds, one make eval command, hardware notes, and the freeze commit SHA.

## 6. Repo structure


/backend  /api  /ingest  /qc  /analytics  /forecast  /alerts  /rag  /i18n  /governance  /export
/frontend /src/{pages,components,map,charts}
/data     /raw  /processed  /policy_docs  (cached locally)
/models   (weights, cached)
/eval     eval_qc.py  eval_forecast.py  eval_latency.py
/tests    test_no_leakage.py  test_qc_faults.py  test_grounding.py
docker-compose.yml  Makefile  README.md  EVAL_REPORT.md


## 7. Suggested team split (5 people, 24 hours)

| Member | Owns |
|---|---|
| A | Data collection, QC engine, fault injector, discriminator |
| B | Analytics, forecasting models, leakage tests, eval tables |
| C | RAG corpus, retrieval, citations, Bhashini + offline fallback |
| D | FastAPI, DB, ingestion/replay, governance state machine, RBAC |
| E | Frontend, GIS, officer PWA, PDF/CSV export, demo script |

*Timeline:*
- *Hours 0–3:* lock the schema, set up the repo and Docker, gather data. Start the Bhashini registration. Build a synthetic generator as a placeholder.
- *Hours 3–10:* QC v1, baseline models, corpus ingestion, API skeleton, map skeleton.
- *Hours 10–17:* LSTM/hybrid, discriminator tuned on injected faults, RAG with citations, governance flow, role views.
- *Hours 17–21:* integration, latency tuning, fail-safes, exports.
- *Hours 21–23:* EVAL_REPORT.md, README, run the checklist, rehearse the demo on a file nobody has seen.
- *Hour 23:* freeze, tag the commit, no more changes.

## 8. Live stage demo script
1. Upload or stream the judges' unseen file. Show it appearing on the map.
2. The spike appears. The UI marks it SENSOR_SPIKE and shows *why* (reverted, uncorroborated, implausible rate). No alert fires.
3. The genuine depletion develops. It is classified TRUE_DEPLETION and the risk jumps.
4. All three forecasts update on screen.
5. The alert fires in English and Marathi/Hindi, with cited interventions.
6. A field ticket is auto-created. Show the officer's phone submitting a geo-tagged report.
7. Export the PDF brief.
8. Show the pipeline timer, which should be well under 60 s.

## 9. Pitfalls and judge Q&A prep
- *"Is this hardcoded?"* Run on a file you've never seen, and show the schema mapper.
- *"How do you know it's a fault, not depletion?"* Show the evidence-fusion features and the ablation numbers.
- *"Where's the leakage proof?"* Show the split diagram, the embargo, and the unit test.
- *"What if Bhashini is down?"* Cut the network and show the offline English fallback.
- *"What if the station has no neighbors or history?"* Show the single-station fallback.
- Be honest about the extraction proxy and any synthetic data. Label clearly what is real and what is simulated, and keep synthetic data out of the headline results.

## 10. Data caveats to check early
- Confirm what DWLR data the organizers provide, and what you can get from India-WRIS. Check data format and coverage.
- TRMM ended in 2019, so use GPM IMERG, CHIRPS, or IMD gridded data (via imdlib) for recent rainfall. ERA5 needs a CDS account, so download early. Cache everything locally, because the demo must not need live downloads.
- Verify all numeric norms (specific yield, infiltration factors, stage thresholds) against the GEC-2015 and CGWB documents before citing them.
