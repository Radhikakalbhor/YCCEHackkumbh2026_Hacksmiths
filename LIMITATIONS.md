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

## Data
- **No ET, temperature, soil, land-use or demand data.** The feature builder uses `et_mm` and `temp_c` columns, and
  `static` layers, when they are supplied, but none exist in the synthetic training data.
- **Rainfall response lag untested on real data.** The lag estimator returns 0 days on synthetic series because the
  generator's recharge store reacts on the same day. It needs validation on real DWLR and rainfall data (IMD, GPM
  IMERG or CHIRPS; see §10).
- **All training and evaluation uses synthetic series** (seeds are logged in `models/forecast/meta.json` and
  `eval/*_report.json`).

## Policy corpus (RAG)
- **5 of 14 documents failed to download.** These were attempted with plain curl, curl with SSL verification off,
  and the Wayback Machine:
  - `gec2015`: GEC-2015 report. TLS handshake failure (curl exit 35); Wayback returned no PDF.
  - `nagpur_brochure`: Ground Water Information, Nagpur. Same failure.
  - `saoner_amp_2024`: Saoner block plan. Same failure.
  - `mh_gw_act_note`: Maharashtra GW Act English note. Certificate error, then non-PDF content; Wayback had no PDF.
  - `mh_wl_bulletin_aug2025`: Maharashtra water-level bulletin. Same as above.

  To fix: download each in a browser, save it as `data/policy_docs/<doc_id>.pdf`, then run `run.ps1 rag-index`.
- **Not automated:** Jal Shakti Abhiyan materials, other GSDA reports and CGWB extraction/NOC guidelines.
- **No LLM installed.** Ollama is not on this machine, so answers use the extractive path (top chunks plus
  `[doc, page]` citations). Grounded LLM generation and its verifier need `ollama pull qwen2.5:3b` (set
  `NEERSETU_LLM=qwen2.5:3b`).

## Norms
- **`backend/analytics/norms.json` is NOT verified** (`"_verified": false`). The GEC-2015 report did not download,
  so the specific-yield and rainfall-infiltration values are still placeholders with a TODO. The *Detailed
  Guidelines for GEC-2015* (`gec2015_guidelines`) is indexed and should contain the norm tables: verify against
  it or the report before citing any recharge or stage figure.
