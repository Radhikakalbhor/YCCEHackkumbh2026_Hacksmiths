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
  can never escalate to TRUE_DEPLETION.
- **First-year false alarms.** Until a station has a year of validated history, the decline trigger uses absolute
  thresholds, so normal pre-monsoon pumping drawdown can raise Watch/Warning alerts. This is most of the remaining
  false crises in the ablation (`EVAL_REPORT.md` §1).
- **Stage of extraction is a proxy** (rolling 12-month decline/recharge ratio), not the GEC assessment. It is
  labelled as a proxy in the API, the UI and the PDF briefs.

## Integrations
- **Bhashini untested against the live API** (no credentials on this machine). The client follows the ULCA
  pipeline API, with a 3 s timeout. Marathi and Hindi alert templates work offline; free text falls back to English
  with an "offline mode" tag.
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
- **5 of 14 documents failed to download.** These were attempted with plain curl, curl with SSL verification off,
  and the Wayback Machine:
  - `gec2015`: GEC-2015 report. TLS handshake failure (curl exit 35); Wayback returned no PDF.
  - `nagpur_brochure`: Ground Water Information, Nagpur. Same failure.
  - `saoner_amp_2024`: Saoner block plan. Same failure.
  - `mh_gw_act_note`: Maharashtra GW Act English note. Certificate error, then non-PDF content; Wayback had no PDF.
  - `mh_wl_bulletin_aug2025`: Maharashtra water-level bulletin. Same as above.

  To fix: download each in a browser, save it as `data/policy_docs/<doc_id>.pdf`, then run `run.ps1 rag-index`.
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
