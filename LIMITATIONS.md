# Known limitations

Status as of 2026-12-18. Each item names what is affected and how to close it.

## Models and export
- **No TorchScript.** The installed torch (2.16) has no `torch.jit.trace`, so the GRU and the hybrid corrector are
  exported as `torch.export` programs (`models/forecast/*.pt2`) and as ONNX (`*.onnx`). Live inference runs through
  ONNX Runtime.
- **Weak 7-day forecast skill.** On synthetic data, skill against persistence at 7 days is only 0.04–0.31 across
  models, compared with 0.73–0.99 at 1 and 6 months. Persistence is hard to beat over one week.
- **Weak stage-of-extraction forecasts.** The stage forecast targets a rolling 12-month *proxy* (§3.3). XGBoost
  skill is 0.07 at 7 days, 0.22 at 1 month and 0.41 at 6 months. Only persistence, seasonal mean and XGBoost are
  trained for this target.

## QC and alerts
- **Sensor drift is the weakest QC class.** On held-out fault types (synthetic), SENSOR_DRIFT precision is 0.55
  and recall 0.37 (0.43 on detectable offsets ≥ 0.1 m). Step offsets and the slow start of exponential drifts
  mostly read as NORMAL. A neighbour-divergence gate was tried and removed because it raised more false drifts
  than true ones.
- **Uncorroborated depletion becomes SENSOR_DRIFT by design.** A single station with no neighbours and no rainfall
  can never escalate to TRUE_DEPLETION. On the held-out QC evaluation (6,949 fault readings), 179 `SENSOR_DRIFT`
  readings (2.58%: 178 `exp_drift` when neighbours are hidden and dry-season `rain_anom < -0.2`, plus 1 `step`)
  still pass as `TRUE_DEPLETION`; `SENSOR_SPIKE`, `SENSOR_FLATLINE`, and `GAP` have 0.00% fault-to-depletion confusion.
- **No block-level CGWB assessment file in `data/`.** Daily stage of extraction is strictly a rolling 12-month
  `proxy` (`stage_is_proxy=True`); `cgwb_annual_assessment` reports `not loaded` until an assessment CSV is placed in `data/`.
- **PostgreSQL test without `DATABASE_URL`.** When `DATABASE_URL` is unset, `backend/db.py` falls back to local SQLite
  so all operational/pipeline tests run offline, except `tests/test_db.py::test_schema_and_immutability` which tests
  PostgreSQL `information_schema` and `psycopg.Error` directly.
- **First-year false alarms.** Until a station has a year of validated history, the decline trigger uses absolute
  thresholds, so normal pre-monsoon pumping drawdown can raise Watch/Warning alerts. This is most of the remaining
  false crises in the ablation (`EVAL_REPORT.md` §1).
- **Stage of extraction is a proxy** (rolling 12-month decline/recharge ratio), not the GEC assessment. It is
  labelled as a proxy in the API, the UI and the PDF briefs.

## Seasonal survey data (`data/raw/cleaned-atal-levels.csv`)
- **Seasonal resolution only.** The file has `year`, `season` (pre/post), `depth_m` and `status`, with no dates.
  Each reading is stored with a *nominal* CGWB season window (`config.SEASONS`: pre-monsoon Apr–May,
  post-monsoon Oct–Nov). These windows are not survey dates, and nothing is interpolated to daily or 6-hourly
  values. Charts use the survey year on the x-axis.
- **No station metadata.** There is no station code, block, district, latitude or longitude in this file or
  anywhere else in `data/`. Wells are keyed by `source_row`, the row index of the source table, as
  `cleaned-atal-levels-r<source_row>`. Each `source_row` has exactly 8 years × 2 seasons. 136 row numbers
  (1–5488) are absent.
  - All 5,352 wells therefore have no coordinates. The map shows a "no coordinates" notice and a station table;
    no markers are placed.
  - District, block and state breakdowns, and the RAG district context, are unavailable.
  - To fix: supply a station metadata file (`source_row`, lat, lon, block, district) to join.
- **The 6-hourly QC discriminator is not applied** to seasonal data. Cadence, gap, flatline and rate rules are
  meaningless at two readings a year, and the model was trained on 6-hourly features. Seasonal QC uses causal
  rules and statistics instead:
  - survey status mapped to a quality flag;
  - depth range 0–300 m;
  - robust z against the station's prior same-season values;
  - year-over-year jump.

  On this file it flags 2,517 outliers and 465 seasonal jumps among 54,467 measured readings. The thresholds are
  heuristics with no ground truth to validate them.
- **Status values** map to quality flags (`config.STATUS_FLAGS`): MISSING, DRY, CENSORED_DEEP (exceeds well
  depth), NEGATIVE and WELL_UNUSABLE. None are used for analytics, forecasts or alerts, but dry and
  beyond-depth surveys count toward the risk reasons.
- **Recharge is a lower bound.** The water-table fluctuation (WTF) method uses only the pre→post-monsoon rise
  (recession is unobservable from two readings a year), and Sy is the unverified `unknown` aquifer default.
- **Risk classes are heuristic.** They come from significant Theil–Sen decline rates of 0.1, 0.2 and 0.4 m/yr
  (≈ CGWB decadal bins of 1, 2 and 4 m per decade) plus extra points. 1,978 wells are "Insufficient data"
  (< 4 usable years in every season).
- **Seasonal forecasts** are pooled across wells (5,352 wells, ≤ 16 periods each).
  - Holdout (2021–22, embargoed): next season, random forest RMSE 8.74 m vs persistence 9.76 m (skill 0.10).
    Next year, no model beats persistence (RMSE 8.13 m), so persistence is served.
  - Intervals are pooled split-conformal, so they are wide for shallow wells and narrow for deep, volatile ones.
  - Wells with < 5 usable years are marked low-confidence.

## Integrations
- **Bhashini untested against the live API** (no `BHASHINI_*` credentials on this machine). The client follows the ULCA
  pipeline API with a 3 s timeout across 8 exposed languages (`en`, `mr`, `hi`, `gu`, `ta`, `te`, `bn`, `kn`).
  Marathi (`mr`) and Hindi (`hi`) alert templates work offline; `gu`/`ta`/`te`/`bn`/`kn` and free text fall back to
  English with an `"offline mode"` tag.
- **Map tiles need internet.** Station markers, clustering and the risk layer still render offline. There is no
  soil layer data (the NBSS layer is not loaded), so that toggle only shows a notice.

## Data
- **No ET, temperature, soil, land-use or demand data.** The feature builder uses `et_mm` and `temp_c` columns, and
  `static` layers, when they are supplied, but none exist in the synthetic training data.
- **Rainfall response lag untested on real data.** The lag estimator returns 0 days on synthetic series because the
  generator's recharge store reacts on the same day. It needs validation on real DWLR and rainfall data (IMD, GPM
  IMERG or CHIRPS; see §10).
- **All training and evaluation uses synthetic series** (seeds are logged in `models/forecast/meta.json` and
  `eval/*_report.json`).

## Policy corpus (RAG)
- **Automated `backend.rag.fetch` downloaded 3 of 14 documents** (`atal_bhujal_guidelines`, `mh_gw_act_2009`,
  `drought_manual_2016`) using normal TLS verification; all 9 `cgwb.gov.in` URLs timed out (`ConnectTimeout`) and
  `mh_gw_act_note` / `mh_wl_bulletin_aug2025` failed TLS certificate verification (`SSLError`).

  To fix: download each missing PDF in a browser, drop it into `data/policy_docs/manual/<doc_id>.pdf`, and run
  `python -m scripts.add_policy_pdf` (handles SHA-256 deduplication, manifest/SOURCES update, and RAG index rebuild).
- **Not automated:** Jal Shakti Abhiyan materials, other GSDA reports and CGWB extraction/NOC guidelines.
- **Small local LLM.** Generation uses Ollama `qwen2.5:3b` (override with `NEERSETU_LLM`). With free-form
  prompts it ignored the citation format, so output is constrained to a JSON schema with source labels
  (S1..Sk), and `[doc, page]` citations are attached in code. The verifier still rejects lines with too little
  word overlap with the cited text (typically 0–1 of 3–5 lines per answer). Answers take about 6–9 s on CPU.
  If Ollama is down, the extractive fallback is used.
- **`data/policy_docs/gec2015.pdf` is not GEC-2015.** It is a byte-identical copy of `nagpur_naquim_2021.pdf`.
  The indexer skips duplicates by SHA-256, so it is not cited under the GEC name. Replace it with the real
  report to enable the norms update.

## Norms
- **`backend/analytics/norms.json` is NOT verified** (`"_verified": false`). The GEC-2015 report did not download,
  so the specific-yield and rainfall-infiltration values are still placeholders with a TODO. The *Detailed
  Guidelines for GEC-2015* (`gec2015_guidelines`) is indexed and should contain the norm tables: verify against
  it or the report before citing any recharge or stage figure.

## Rainwater Harvesting & Recharge Planner
- **Unloaded GIS context layers.** No NBSS soil permeability raster, local DEM/slope raster, or groundwater-quality dataset ships in `data/`. Soil layers show `"Unavailable"`, omitted hydrology fields lower recommendation confidence and appear in `inputs_missing`, and structure dimensions return `null` until required engineering inputs are entered.
- **Screening cost ranges.** INR 2024 unit-rate bands in `backend/rainwater/rules_config.json` are screening-level benchmarks requiring local SOR estimation and qualified engineering verification; `actual` costs must be recorded per intervention.
- **Attribution limits.** Pre/post groundwater performance compares QC-validated readings over equal-length windows (`>= 14` days each), uses `"associated with"` (never `"caused by"`), and defaults to `"Attribution not established"` because nearby pumping and un-intervened control stations are unmeasured.
- **Migration verification environment.** Alembic `0006_rainwater_tables` (`upgrade` and `downgrade`) is verified against an isolated temporary SQLite database; running `alembic upgrade head` against PostgreSQL requires setting `DATABASE_URL`.
