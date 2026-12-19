# AI Groundwater Prediction (Multivariate LSTM)

## 1. Architecture
Implemented in [backend/forecast/lstm.py](file:///c:/Users/aagam/Desktop/YCCEHackkumbh2026_Hacksmiths/backend/forecast/lstm.py) using **PyTorch** (matching the existing `gru` and `hybrid_corrector` neural models; no TensorFlow dependency added):

- **Input sequence:** `(batch, seq_len=30 days, n_features=9)`
  - `depth_m` (QC-validated daily groundwater depth, `m bgl`, causal forward-fill `limit=7`)
  - `rain_mm`, `tmax_c`, `tmin_c`, `et0_mm`, `soil_moisture_0_7cm` (from `readings_raw` / `weather_recent` when linked; NaN otherwise until train-only median imputation)
  - `sin_doy`, `cos_doy` (cyclic seasonality)
  - `intervention_active` (binary flag from `rainwater_interventions` after `install_date` when linked)
- **Encoder:** 2-layer stacked `nn.LSTM(hidden_size=48, num_layers=2, dropout=0.2, batch_first=True)`
- **Head:** `nn.Dropout(0.2)` → `nn.Linear(48, horizon_days=30)` predicting multi-step depth changes $\Delta(t+1 \dots t+H)$ anchored to `depth(t)`.
- **Loss & Optimizer:** `SmoothL1Loss` + `Adam(lr=2e-3, weight_decay=1e-5)` with gradient clipping (`1.0`). Best validation checkpoint is saved to `models/forecast/lstm/`.
- **Uncertainty:** Split-conformal 90% half-width calibrated strictly on **validation** residuals.

## 2. Leakage-Free Preprocessing & Evaluation
- Deduplicated, chronologically sorted `1D` daily series from QC-validated (`NORMAL`, `TRUE_DEPLETION`, `provisional=False`) readings only.
- Chronological **70% train / 15% validation / 15% test** split per station before fitting any median imputer or `StandardScaler`.
- Evaluated against the **Persistence baseline** ($\hat{y}_{t+h} = y_t$) using **MAE**, **RMSE**, **R²**, **NSE**, **KGE**, and **skill vs persistence**.

## 3. FastAPI Endpoints (`/forecast/lstm/*`, JWT Required)
| Endpoint | Auth / Role | Purpose |
|---|---|---|
| `GET /forecast/lstm/status?demo_mode=false` | `view_map` | Trained status, framework, architecture, sequence counts |
| `GET /forecast/lstm/stations?min_days=120` | `view_map` | Real districts/stations with valid observation counts & eligibility |
| `POST /forecast/lstm/train` | `ADMIN` / `WATER_MANAGER` / `RESEARCHER` | Train on real Supabase DWLR stations or explicit `demo_mode=true` |
| `GET /forecast/lstm/predict?station_id=...&horizon_days=30` | `view_map` | Current depth, forecast trajectory + 90% band, decline alert & RWH context |
| `GET /forecast/lstm/history?station_id=...` | `view_map` | Held-out test set actual vs predicted vs persistence |
| `GET /forecast/lstm/metrics?demo_mode=false` | `view_map` | Horizon metrics table & training curve |

## 4. Rainwater Harvesting Integration
[LstmDashboard.jsx](file:///c:/Users/aagam/Desktop/YCCEHackkumbh2026_Hacksmiths/frontend/src/pages/LstmDashboard.jsx) surfaces groundwater stress alerts (`Stable`, `Watch`, `Warning`, `Critical`), displays linked `rainwater_interventions`, and directs users to the **formula-based Rainwater Harvesting & Recharge Planner** (`V_m3 = R_mm × A_m2 × C / 1000`). LSTM never replaces the physical water-balance calculation.

## 5. Real Held-Out Evaluation Results (Supabase Vidarbha DWLR)
Trained on **`24` real stations** (`10,680` train / `1,246` val / `1,725` test sequences in `84.59 s`, PyTorch `2.14.0+cpu`):

| Horizon | LSTM MAE (m) | LSTM RMSE (m) | LSTM R² | Persistence RMSE (m) | Skill vs Persistence |
|---|---:|---:|---:|---:|---:|
| `1d` | `0.2327` | `0.7855` | `0.9765` | `0.7868` | `+0.0031` |
| `7d` | `0.8577` | `2.3370` | `0.7768` | `2.3607` | `+0.0199` |
| `14d` | `1.4334` | `3.3582` | `0.4990` | `3.4190` | `+0.0353` |
| `30d` | `2.7001` | `4.9575` | `-0.5903` | `5.0868` | `+0.0502` |

*Honesty note:* Positive skill vs Persistence at every horizon (`1d`–`30d`). At `30d`, negative `R²` (`-0.5903`, vs Persistence `-0.6743`) reflects sparse multi-year rainfall/extraction covariates — daily `weather_recent` currently covers only `2025-10-03` to `2025-12-31`. Extending daily weather history (`weather-backfill`) is the highest-leverage accuracy improvement.
