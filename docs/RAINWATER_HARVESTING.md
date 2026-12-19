# Rainwater Harvesting & Recharge Planner (NeerSetu)

## 1. Overview & Architecture
The **Rainwater Harvesting & Recharge Planner** extends NeerSetu across six cohesive layers without modifying existing DWLR QC, forecast, alert, or analytics pipelines:

| Layer | File(s) | Responsibility |
|---|---|---|
| Pure-Python Calculation | [backend/rainwater/calculator.py](file:///c:/Users/aagam/Desktop/YCCEHackkumbh2026_Hacksmiths/backend/rainwater/calculator.py), [config.py](file:///c:/Users/aagam/Desktop/YCCEHackkumbh2026_Hacksmiths/backend/rainwater/config.py), [norms.json](file:///c:/Users/aagam/Desktop/YCCEHackkumbh2026_Hacksmiths/backend/rainwater/norms.json) | Volume (`m³` & `litres`), non-overlapping water budget, demand & dry-period tank sizing (no web/DB imports). |
| Declarative Recommender | [backend/rainwater/recommender.py](file:///c:/Users/aagam/Desktop/YCCEHackkumbh2026_Hacksmiths/backend/rainwater/recommender.py), [rules_config.json](file:///c:/Users/aagam/Desktop/YCCEHackkumbh2026_Hacksmiths/backend/rainwater/rules_config.json) | Evaluates 6 structures (`rooftop_tank`, `recharge_pit`, `recharge_well`, `percolation_tank`, `farm_pond`, `check_dam`) citing CGWB / BIS / ICAR / MGNREGS rules. |
| Models, Store & API | [models.py](file:///c:/Users/aagam/Desktop/YCCEHackkumbh2026_Hacksmiths/backend/rainwater/models.py), [schemas.py](file:///c:/Users/aagam/Desktop/YCCEHackkumbh2026_Hacksmiths/backend/rainwater/schemas.py), [store.py](file:///c:/Users/aagam/Desktop/YCCEHackkumbh2026_Hacksmiths/backend/rainwater/store.py), [rainwater_api.py](file:///c:/Users/aagam/Desktop/YCCEHackkumbh2026_Hacksmiths/backend/api/rainwater_api.py) | SQLAlchemy 2.0 ORM + Pydantic v2 strict 422 validation + RBAC-enforced `/rainwater/*` endpoints + verified media uploads (`<= 5 MB`, magic-byte checked). |
| Alembic Migration | [0006_rainwater_tables.py](file:///c:/Users/aagam/Desktop/YCCEHackkumbh2026_Hacksmiths/alembic/versions/0006_rainwater_tables.py) | Creates all 8 `rainwater_*` tables + nullable `source_type` / `rainwater_intervention_id` columns on `tickets` (supports `upgrade()` and `downgrade()`). |
| GIS Layers | [backend/rainwater/gis.py](file:///c:/Users/aagam/Desktop/YCCEHackkumbh2026_Hacksmiths/backend/rainwater/gis.py), [StationMap.jsx](file:///c:/Users/aagam/Desktop/YCCEHackkumbh2026_Hacksmiths/frontend/src/map/StationMap.jsx) | GeoJSON endpoints and Leaflet toggleable overlays (`dwlr_stations`, `rainfall_distribution`, `candidate_locations`, `recommended_structures`, `suitability_levels`, `interventions`). |
| Analytics Bridge | [backend/rainwater/analytics.py](file:///c:/Users/aagam/Desktop/YCCEHackkumbh2026_Hacksmiths/backend/rainwater/analytics.py) | Reuses `validated_daily()`, `theil_sen()`, and `spearman()` over equal-length pre/post windows around `install_date`. |
| Governance Bridge | [backend/rainwater/governance.py](file:///c:/Users/aagam/Desktop/YCCEHackkumbh2026_Hacksmiths/backend/rainwater/governance.py), [workflow.py](file:///c:/Users/aagam/Desktop/YCCEHackkumbh2026_Hacksmiths/backend/governance/workflow.py) | Opens 5-state tickets for interventions, detects officer GPS mismatches (`> 500 m`), and logs full `audit_log` trail. |
| React UI | [RainwaterPlanner.jsx](file:///c:/Users/aagam/Desktop/YCCEHackkumbh2026_Hacksmiths/frontend/src/pages/RainwaterPlanner.jsx), `frontend/src/components/rainwater/*`, [App.jsx](file:///c:/Users/aagam/Desktop/YCCEHackkumbh2026_Hacksmiths/frontend/src/App.jsx) | Navigation item `"Rainwater Harvesting & Recharge Planner"`, inline-validated calculator, budget/monthly charts, GIS map, interventions & performance UI. |

---

## 2. Formulas, Conservation & Assumptions
- **Gross Harvestable Volume:**
  $$V_{\text{m}^3} = \frac{R_{\text{mm}} \times A_{\text{m}^2} \times C}{1000}, \quad V_{\text{litres}} = V_{\text{m}^3} \times 1000$$
  where $R_{\text{mm}} \ge 0$, $A_{\text{m}^2} > 0$, $0 < C \le 1$ (all `NaN`, `±inf`, and booleans rejected).
- **Runoff Coefficients (`backend/rainwater/norms.json`):**
  - Reference BIS IS 15797:2008 / CGWB (2007) defaults: `rcc_concrete = 0.85`, `gi_sheet = 0.90`, `tiled = 0.75`, `asbestos_sheet = 0.80`, `brick_pavement = 0.60`, `unpaved_open = 0.20`.
  - Every response reports `origin: "reference_default" | "user_override"` and source citation; unknown roof types without an override raise `ValidationError` (`422`).
- **Non-Overlapping Water Budget (No Double Counting):**
  $$\text{Harvestable} = \text{Stored} + \text{Recharge} + \text{Losses}, \quad f_{\text{stored}} + f_{\text{recharge}} + f_{\text{losses}} = 1.0$$
  - Default adjustable assumptions: `first_flush_loss_fraction = 0.10`, `recharge_capture_efficiency = 0.85` (uncaptured `0.15` goes explicitly into overflow/spill losses).
  - `standalone_recharge_potential_m3` (if `0%` stored) is computed separately and explicitly warned not to be summed with `stored_m3`.
- **Conditional Outputs (Never Fabricated):**
  - **Monthly & seasonal collection:** computed only from a validated 12-month distribution (`±2%` of annual sum); otherwise `"not available"`.
  - **Household demand & dry-period tank size:** computed only when `household_population`, `per_capita_demand_lpcd`, and `dry_period_days` are supplied; otherwise `null` + `inputs_missing`.
  - **Structure dimensions:** returned as `null` with explanation unless structure-specific engineering inputs exist.

---

## 3. Data Sources & Provenance Tags
Every displayed metric carries one of four provenance tags:
- `measured`: Direct sensor / gauge / field observations (`stations`, `readings_clean`, `readings_raw.rainfall_mm`, officer reports & uploaded media, `actual` costs).
- `reference`: Cited published norms (`BIS IS 15797:2008`, `CGWB Manual 2007`, IMD/Open-Meteo 1991–2020 normals when backfilled).
- `estimated`: Formula calculations, screening structure suitability ratings, INR 2024 cost screening ranges, and pre-construction budgets.
- `simulated`: Explicitly marked synthetic data (not used as measurements).

**Unavailable Layers (Handled Honestly, Never Invented):**
- **Soil permeability GIS layer:** Disabled/marked `Unavailable` (`NBSS soil layer not loaded`). User may enter site soil manually.
- **DEM / Slope raster & Water quality dataset:** Not present locally; omitted inputs reduce screening confidence and populate `inputs_missing`.

---

## 4. API Reference (`/rainwater/*`, JWT Required)
| Endpoint | Permission | Description |
|---|---|---|
| `GET /rainwater/meta` | `view_rainwater` | Roof types, defaults, disclaimer, provenance tags |
| `POST /rainwater/calculate` | `calculate_rainwater` | Stateless volume calculation + 6 structure recommendations |
| `POST /rainwater/assessments` | `manage_rainwater_assessments` | Persist site assessment & recommendations (`201`) |
| `GET /rainwater/assessments` / `/{id}` | `view_rainwater` | List or retrieve persisted assessments |
| `GET /rainwater/assessments/{id}/recommendations` | `view_rainwater` | Screening recommendations for an assessment |
| `POST /rainwater/interventions` | `manage_rainwater_interventions` | Create intervention + auto-link DWLR stations within radius |
| `GET /rainwater/interventions` / `/{id}` | `view_rainwater` / `view_rainwater_tasks` | List or retrieve intervention details |
| `PATCH /rainwater/interventions/{id}` | `manage_rainwater_interventions` | Update intervention status, install date, coords, or budget |
| `POST /rainwater/interventions/{id}/stations/link` | `manage_rainwater_interventions` | Link nearest radius stations or explicit `station_id` |
| `POST /rainwater/interventions/{id}/progress` | `log_intervention_progress` / `manage_*` | Log `%` complete + optional GPS (flags `> 500 m` mismatch) |
| `POST /rainwater/interventions/{id}/media` | `upload_intervention_media` / `manage_*` | Upload JPEG/PNG/WebP/PDF (`<= 5 MB`, magic-byte validated) |
| `GET /rainwater/interventions/{id}/media/{media_id}` | `view_rainwater` / `view_rainwater_tasks` | Serve stored evidence file |
| `POST /rainwater/interventions/{id}/costs` | `manage_rainwater_interventions` | Record `estimated` or `actual` INR cost item |
| `POST /rainwater/interventions/{id}/observations` | `log_intervention_observation` / `manage_*` | Record post-installation field observation |
| `GET /rainwater/interventions/{id}/performance` | `view_rainwater_analytics` / `view_rainwater` | Equal-window pre/post QC-valid DWLR & rainfall analytics |
| `GET /rainwater/layers` / `GET /rainwater/nearby-stations` | `view_rainwater` | GeoJSON layers + nearby Haversine station list |
| `POST /rainwater/interventions/{id}/ticket` | `create_rainwater_ticket` | Open/reuse 5-state governance ticket |
| `GET /rainwater/audit` | `view_rainwater_analytics` / `manage_*` / `manage_users` | Filtered RWH + ticket audit trail (`who, what, when`) |

---

## 5. Role Permissions Matrix
- `POLICYMAKER`: `view_rainwater`, `view_rainwater_outcomes` (read-only dashboards & evidence).
- `RESEARCHER`: `view_rainwater`, `calculate_rainwater`, `view_rainwater_analytics` (can run stateless calculator & analytics; cannot mutate assessments/interventions/tickets).
- `WATER_MANAGER`: full assessment, intervention, cost, analytics, ticket creation, and ticket assignment/closure permissions.
- `FIELD_OFFICER`: `view_rainwater`, `view_rainwater_tasks`, `log_intervention_progress`, `upload_intervention_media`, `log_intervention_observation`, plus existing `submit_report` for assigned tickets.
- `ADMIN`: all permissions.

---

## 6. Conservative Design Decisions & Limitations
- Placed under `backend/rainwater/` (matching sibling packages `backend/analytics`, `backend/weather`) rather than creating a top-level `services/` folder, while keeping `calculator.py` and `recommender.py` 100% pure Python (zero FastAPI/DB imports).
- Dual DB parity: Alembic `0006_rainwater_tables` targets PostgreSQL and SQLite (`upgrade` + `downgrade` verified on isolated SQLite), while `backend/db.py:init_db()` ensures identical tables on local SQLite development.
- **Groundwater Analytics Guardrail:** Equal pre/post windows require `>= 14` QC-validated readings per side and `>= 30` days recommended span. Results always use `"associated with"` (never `"caused by"`) and default to `"Attribution not established"`.
- **Scientific Disclaimer:** Screening recommendations and INR 2024 cost ranges are preliminary benchmarks only; final site selection and structural design require qualified hydrogeological and engineering verification.

---

## 7. End-to-End Demo Workflow
1. Sign in as `WATER_MANAGER` (or `ADMIN`) and open **Rainwater Harvesting & Recharge Planner**.
2. Enter roof area (`140 m²`), annual rainfall (`980 mm`), Nagpur coordinates (`21.1458, 79.0882`), and optional hydrogeology (`moderate` soil, `9.5 m bgl`), then click **Save Assessment & Run GIS Lookup**.
3. Review non-overlapping water budget (`Stored + Recharge + Losses`), honest `Monthly chart unavailable` state (or provide 12 real monthly values), and 6 CGWB/BIS structure cards; click **Plan Filter-Filled Recharge Pit** to create an intervention and auto-link nearby DWLR stations within `25 km`.
4. Open a governance ticket (`Open Implementation Governance Ticket`), move through Decision Support (`Water management`), assign a `FIELD_OFFICER`, have the officer log progress/media/geo-tagged completion report (`Field tasks` PWA), record `actual` cost and post-installation observations, and review the equal-window Pre/Post DWLR Response chart & limitations panel.
