# NeerSetu evaluation report

> **Data provenance:** ALL RESULTS ON SYNTHETIC DATA (backend/qc/synth.py + fault injector). No real DWLR series were available; policy corpus is real (cached PDFs).
> Generated 2026-12-18T12:38:49.188211+00:00 · commit `97c8249` · seeds {"qc_eval": [903, 904], "ablation": 5150, "surge": 6160, "latency": [7001, 7002, 7003, 7004, 7005], "grounding": 8080, "forecast_data": 2024, "forecast_model": 0}
> Hardware: Windows-11-10.0.26300-SP0, 16 CPUs, Python 3.14.2. Reproduce: `.\run.ps1 eval`.

All numbers below are **synthetic** (simulated aquifers + injected faults). They measure the method, not field performance, and must not be quoted as real-world accuracy.

## 1. QC discriminator (held-out fault types and magnitudes) — synthetic

Macro-F1 **0.7907** on 37944 confirmed decisions. Training used spike, flatline, linear drift, gap and linear depletion; evaluation uses *unseen* noise bursts, exponential drift, step offsets, jittered flatlines and accelerating depletion.

| class | precision | recall | recall (detectable only¹) | support |
|---|---|---|---|---|
| NORMAL | 0.816 | 0.957 | 0.957 | 23475 |
| SENSOR_SPIKE | 1.000 | 0.626 | 0.656 | 350 |
| SENSOR_FLATLINE | 1.000 | 0.868 | 0.868 | 726 |
| SENSOR_DRIFT | 0.523 | 0.373 | 0.433 | 5311 |
| GAP | 1.000 | 1.000 | 1.000 | 562 |
| TRUE_DEPLETION | 0.889 | 0.618 | 0.618 | 7520 |

¹ sensor-fault readings whose injected offset is ≥ 0.1 m; below that a fault is indistinguishable from noise.

Recall by injected fault type: depletion_exp 0.6178, exp_drift 0.3752, flatline_jitter 0.8678, gap 1.0, noise_burst 0.6257, step 0.3673

### Held-out confusion matrix (rows = true, cols = predicted) — synthetic

| true \\ pred | NORMAL | SENSOR_SPIKE | SENSOR_FLATLINE | SENSOR_DRIFT | GAP | TRUE_DEPLETION |
|---|---|---|---|---|---|---|
| NORMAL | 22458 | 0 | 0 | 618 | 0 | 399 |
| SENSOR_SPIKE | 124 | 219 | 0 | 7 | 0 | 0 |
| SENSOR_FLATLINE | 96 | 0 | 630 | 0 | 0 | 0 |
| SENSOR_DRIFT | 3151 | 0 | 0 | 1981 | 0 | 179 |
| GAP | 0 | 0 | 0 | 0 | 562 | 0 |
| TRUE_DEPLETION | 1693 | 0 | 0 | 1181 | 0 | 4646 |

### Fault-to-depletion confusion audit (SPIKE / FLATLINE / DRIFT / GAP predicted as TRUE_DEPLETION)

| stage | faults as TRUE_DEPLETION | total faults | rate | SPIKE | FLATLINE | DRIFT | GAP |
|---|---:|---:|---:|---:|---:|---:|---:|
| Before confirmation & gates (provisional model) | 205 | 6949 | 2.95% | 3 | 0 | 202 | 0 |
| After confirmation window, before gates | 188 | 6949 | 2.71% | 3 | 0 | 185 | 0 |
| After confirmation window + corroboration & physical gates | 179 | 6949 | 2.58% | 0 | 0 | 179 | 0 |

### QC ablation: raw pipeline vs QC-validated pipeline (same alert engine) — synthetic

| pipeline | alerts raised | false crises | false crises / station-month | depletion recall | median detection latency (days) |
|---|---|---|---|---|---|
| raw_no_qc | 40 | 34 | 0.16 | 1.0 (3/3) | 11.0 |
| qc_validated | 41 | 32 | 0.1509 | 1.0 (3/3) | 3.0 |

Median latency from depletion onset to the first *confirmed* TRUE_DEPLETION reading: -0.5 days. Rule: a fault can never become TRUE_DEPLETION without neighbour or rainfall-deficit corroboration.

## 2. Forecasts on the blind holdout (6 models × 3 horizons) — synthetic

Split 2021-10-11 | embargo 182 d | dev from 2022-04-11 | blind test from 2023-11-16. Intervals: split-conformal 90% calibrated on dev.

| model | horizon | RMSE (m) | MAE (m) | NSE | KGE | skill vs persistence | 90% coverage |
|---|---|---|---|---|---|---|---|
| persistence | 7d | 0.516 | 0.319 | 0.999 | 0.999 | 0.000 | 0.91 |
| persistence | 1m | 1.649 | 1.048 | 0.985 | 0.993 | 0.000 | 0.91 |
| persistence | 6m | 4.420 | 3.273 | 0.883 | 0.844 | 0.000 | 0.94 |
| seasonal_mean | 7d | 1.863 | 1.415 | 0.981 | 0.955 | -12.017 | 0.83 |
| seasonal_mean | 1m | 1.865 | 1.415 | 0.981 | 0.955 | -0.279 | 0.83 |
| seasonal_mean | 6m | 1.827 | 1.371 | 0.980 | 0.966 | 0.829 | 0.90 |
| xgboost | 7d | 0.504 | 0.346 | 0.999 | 0.989 | 0.048 | 0.88 |
| xgboost | 1m | 0.839 | 0.574 | 0.996 | 0.985 | 0.741 | 0.90 |
| xgboost | 6m | 1.236 | 0.968 | 0.991 | 0.993 | 0.922 | 0.81 |
| random_forest | 7d | 0.433 | 0.293 | 0.999 | 0.994 | 0.296 | 0.91 |
| random_forest | 1m | 0.767 | 0.530 | 0.997 | 0.989 | 0.783 | 0.90 |
| random_forest | 6m | 1.122 | 0.876 | 0.993 | 0.988 | 0.936 | 0.88 |
| gru | 7d | 0.507 | 0.345 | 0.999 | 0.990 | 0.037 | 0.85 |
| gru | 1m | 1.213 | 0.806 | 0.992 | 0.967 | 0.459 | 0.84 |
| gru | 6m | 1.383 | 1.046 | 0.989 | 0.985 | 0.902 | 0.84 |
| hybrid_xgb_gru | 7d | 0.430 | 0.289 | 0.999 | 0.995 | 0.307 | 0.90 |
| hybrid_xgb_gru | 1m | 0.859 | 0.606 | 0.996 | 0.991 | 0.729 | 0.92 |
| hybrid_xgb_gru | 6m | 2.318 | 1.526 | 0.968 | 0.938 | 0.725 | 0.74 |

Stage-of-extraction **proxy** forecast (RMSE in percentage points, skill vs persistence): persistence 7d 4.8/0.00, 1m 9.5/0.00, 6m 11.6/0.00; seasonal_mean 7d 10.3/-3.67, 1m 10.2/-0.15, 6m 10.1/0.24; xgboost 7d 4.6/0.07, 1m 8.4/0.22, 6m 8.9/0.41

## 3. Surge-day false alarms — synthetic

6 stations, 12 monsoon storm surges each, no faults and no depletion (every alert is false).

| thresholds | alerts raised | monsoon alerts | false alarms / station-month (monsoon) |
|---|---|---|---|
| monsoon_aware | 19 | 1 | 0.0244 |
| naive_thresholds | 19 | 1 | 0.0244 |

## 4. Grounding (real policy corpus, LLM qwen2.5:3b)

- 12 structured-state queries → statuses {'grounded': 12}
- **100.0%** of served recommendation lines carry a valid `[doc, page]` citation that points to a retrieved page (55/55)
- LLM lines rejected by the citation/support verifier: 3
- off-topic refusal rate: 1.0 · median RAG latency 7292 ms

## 5. End-to-end latency, network OFF

Non-loopback sockets blocked in-process (verified: True); local Ollama on loopback only, cached embeddings, Bhashini unreachable → offline-English fallback. 5 unseen files: 6 stations × 420 days × 6-hourly (≈10k rows), held-out faults + regional depletion.

**median 11.17 s · p95 15.25 s** (budget 60 s); startup preload 7.06 s (once).

| step | median s | p95 s |
|---|---|---|
| ingest | 0.721 | 0.756 |
| qc_layers | 1.285 | 1.336 |
| classification | 2.806 | 3.145 |
| analytics | 0.629 | 0.683 |
| forecast | 2.989 | 3.422 |
| risk_alerts | 1.238 | 1.386 |
| rag | 5.593 | 9.047 |
| translation | 0.001 | 0.001 |
| tickets_push | 0.003 | 0.009 |

## Known limitations

- **Unverified norms**: `backend/analytics/norms.json` is_verified=False. The GEC-2015 report PDF is unavailable, so specific-yield and rainfall-infiltration values are placeholders; recharge and stage figures are shown as unverified in the UI and PDF briefs.
- **Stage of extraction is a proxy** (rolling 12-month level-decline/recharge ratio), not the GEC assessment.
- **No ET, temperature, soil or land-use data**: those feature slots and the map's soil layer are empty.
- **Rainfall response lag untested on real data** (synthetic recharge reacts the same day → lag 0).
- **Low 7-day forecast skill** vs persistence; stage-proxy forecasts are weak.
- **All metrics are synthetic**; no real DWLR series were evaluated.
- **Policy documents that failed to download**: gec2015, nagpur_brochure, saoner_amp_2024, mh_gw_act_note, mh_wl_bulletin_aug2025 (see data/policy_docs/SOURCES.md).
- **No TorchScript**: torch 2.16 lacks jit.trace; GRU exported as torch.export (.pt2) + ONNX.
- **Bhashini** is untested against the live API (no credentials here); templates cover mr/hi offline.

