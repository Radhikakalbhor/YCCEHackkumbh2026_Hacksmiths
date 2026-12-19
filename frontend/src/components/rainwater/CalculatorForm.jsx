import React, { useMemo } from 'react'
import { parseMonthlyList, validateCalculatorInputs } from './rainwaterUtils.js'

export const INITIAL_FORM = {
  state: 'Maharashtra',
  district: 'Nagpur',
  location_name: '',
  lat: '',
  lon: '',
  annual_rainfall_mm: '980',
  rainfall_provenance: 'estimated',
  roof_area_m2: '120',
  roof_type: 'rcc_concrete',
  runoff_coefficient: '',
  first_flush_loss_fraction: '0.10',
  monthly_rainfall_text: '',
  household_population: '',
  per_capita_demand_lpcd: '',
  dry_period_days: '',
  soil_type: '',
  slope_pct: '',
  geology_aquifer: '',
  open_land_area_m2: '',
  groundwater_depth_m_bgl: '',
  water_quality: '',
}

const optNum = (v) => (v === '' || v == null ? null : Number(v))

export function buildPayload(form, includeLocation = false) {
  const monthly = parseMonthlyList(form.monthly_rainfall_text).values
  const base = {
    annual_rainfall_mm: Number(form.annual_rainfall_mm),
    rainfall_provenance: form.rainfall_provenance || 'estimated',
    roof_area_m2: Number(form.roof_area_m2),
    roof_type: form.roof_type,
    runoff_coefficient: optNum(form.runoff_coefficient),
    first_flush_loss_fraction: optNum(form.first_flush_loss_fraction),
    monthly_rainfall_mm: monthly,
    household_population: optNum(form.household_population),
    per_capita_demand_lpcd: optNum(form.per_capita_demand_lpcd),
    dry_period_days: optNum(form.dry_period_days),
    soil_type: form.soil_type || null,
    slope_pct: optNum(form.slope_pct),
    geology_aquifer: form.geology_aquifer || null,
    open_land_area_m2: optNum(form.open_land_area_m2),
    groundwater_depth_m_bgl: optNum(form.groundwater_depth_m_bgl),
    water_quality: form.water_quality || null,
    include_recommendations: true,
  }
  if (!includeLocation) return base
  return {
    ...base,
    state: form.state.trim() || 'Unspecified',
    district: form.district.trim() || 'Unspecified',
    location_name: form.location_name.trim() || null,
    lat: optNum(form.lat),
    lon: optNum(form.lon),
  }
}

export default function CalculatorForm({
  form,
  onChange,
  roofTypes,
  canCalculate,
  canSave,
  busy,
  onCalculate,
  onSaveAssessment,
}) {
  const errors = useMemo(() => validateCalculatorInputs(form), [form])
  const hasErrors = Object.keys(errors).length > 0
  const set = (k) => (e) => onChange({ ...form, [k]: e.target.value })

  return (
    <form className="card" onSubmit={(e) => { e.preventDefault(); if (!hasErrors && canCalculate) onCalculate(buildPayload(form, false)) }}>
      <div className="card-head">
        <h2>Site Calculator &amp; Screening Inputs</h2>
        <span className="muted">Required fields carry units; optional fields never guessed when blank.</span>
      </div>

      <div className="rw-form-grid">
        <label className="field">
          Annual rainfall (mm/year) *
          <input type="number" step="any" min="0" value={form.annual_rainfall_mm} onChange={set('annual_rainfall_mm')} required />
          {errors.annual_rainfall_mm && <span className="err" role="alert">{errors.annual_rainfall_mm}</span>}
        </label>

        <label className="field">
          Rainfall source tag
          <select value={form.rainfall_provenance} onChange={set('rainfall_provenance')}>
            <option value="estimated">estimated (user scalar)</option>
            <option value="measured">measured (local rain gauge)</option>
            <option value="reference">reference (IMD / CGWB normal)</option>
          </select>
        </label>

        <label className="field">
          Roof area (m²) *
          <input type="number" step="any" min="0.1" value={form.roof_area_m2} onChange={set('roof_area_m2')} required />
          {errors.roof_area_m2 && <span className="err" role="alert">{errors.roof_area_m2}</span>}
        </label>

        <label className="field">
          Roof surface type *
          <select value={form.roof_type} onChange={set('roof_type')}>
            {Object.entries(roofTypes || {}).map(([k, v]) => (
              <option key={k} value={k}>{v.label} (ref C={v.coefficient})</option>
            ))}
            {!Object.keys(roofTypes || {}).length && <option value="rcc_concrete">RCC concrete (ref C=0.85)</option>}
          </select>
        </label>

        <label className="field">
          Runoff coefficient override (0–1, optional)
          <input type="number" step="0.01" min="0.01" max="1" placeholder="Uses BIS/CGWB ref" value={form.runoff_coefficient} onChange={set('runoff_coefficient')} />
          {errors.runoff_coefficient && <span className="err" role="alert">{errors.runoff_coefficient}</span>}
        </label>

        <label className="field">
          First-flush / conveyance loss (0–0.99, optional)
          <input type="number" step="0.01" min="0" max="0.99" value={form.first_flush_loss_fraction} onChange={set('first_flush_loss_fraction')} />
          {errors.first_flush_loss_fraction && <span className="err" role="alert">{errors.first_flush_loss_fraction}</span>}
        </label>

        <label className="field">
          Household population (persons, optional)
          <input type="number" step="1" min="1" placeholder="Leave blank if unknown" value={form.household_population} onChange={set('household_population')} />
        </label>

        <label className="field">
          Per-capita demand (LPCD, optional)
          <input type="number" step="any" min="1" placeholder="e.g. 55 L/person/day" value={form.per_capita_demand_lpcd} onChange={set('per_capita_demand_lpcd')} />
        </label>

        <label className="field">
          Dry-spell period (days, optional)
          <input type="number" step="1" min="1" max="366" placeholder="For tank sizing" value={form.dry_period_days} onChange={set('dry_period_days')} />
        </label>
      </div>

      <details style={{ marginTop: 10 }}>
        <summary style={{ cursor: 'pointer', fontWeight: 600, fontSize: 13 }}>
          Site Coordinates &amp; Hydrogeology (Optional — missing fields reduce recommendation confidence)
        </summary>
        <div className="rw-form-grid" style={{ marginTop: 8 }}>
          <label className="field">State *<input value={form.state} onChange={set('state')} /></label>
          <label className="field">District *<input value={form.district} onChange={set('district')} /></label>
          <label className="field">Site / Ward name (optional)<input value={form.location_name} onChange={set('location_name')} placeholder="e.g. Hingna Panchayat Hall" /></label>
          <label className="field">Latitude (°N, optional)<input type="number" step="any" value={form.lat} onChange={set('lat')} placeholder="21.1458" /></label>
          <label className="field">Longitude (°E, optional)<input type="number" step="any" value={form.lon} onChange={set('lon')} placeholder="79.0882" /></label>
          <label className="field">Soil permeability (optional)
            <select value={form.soil_type} onChange={set('soil_type')}>
              <option value="">Not known (missing)</option>
              <option value="high">High (sandy / gravelly ≥25 mm/hr)</option>
              <option value="moderate">Moderate (loam 5–25 mm/hr)</option>
              <option value="low">Low (clay / black cotton &lt;5 mm/hr)</option>
            </select>
          </label>
          <label className="field">Terrain slope (%, optional)<input type="number" step="0.1" min="0" max="100" value={form.slope_pct} onChange={set('slope_pct')} placeholder="e.g. 2.5" /></label>
          <label className="field">Aquifer / Geology (optional)
            <select value={form.geology_aquifer} onChange={set('geology_aquifer')}>
              <option value="">Not known (missing)</option>
              <option value="alluvial">Alluvial</option>
              <option value="weathered_basalt">Weathered Basalt</option>
              <option value="fractured_hard_rock">Fractured Hard Rock</option>
              <option value="sedimentary">Sedimentary</option>
              <option value="clay_aquitard">Clay Aquitard</option>
              <option value="massive_unfractured_rock">Massive Unfractured Rock</option>
            </select>
          </label>
          <label className="field">Open land area (m², optional)<input type="number" step="any" min="0" value={form.open_land_area_m2} onChange={set('open_land_area_m2')} /></label>
          <label className="field">Groundwater depth (m bgl, optional)<input type="number" step="any" min="0" value={form.groundwater_depth_m_bgl} onChange={set('groundwater_depth_m_bgl')} /></label>
          <label className="field">Water quality (optional)
            <select value={form.water_quality} onChange={set('water_quality')}>
              <option value="">Untested (missing)</option>
              <option value="potable_safe">Tested potable-safe</option>
              <option value="acceptable_for_recharge">Acceptable for recharge</option>
              <option value="contaminated_or_saline">Contaminated / saline</option>
            </select>
          </label>
          <label className="field" style={{ gridColumn: '1 / -1' }}>
            Real 12-month rainfall distribution (mm Jan..Dec comma-separated, optional)
            <input value={form.monthly_rainfall_text} onChange={set('monthly_rainfall_text')} placeholder="e.g. 10,12,15,20,35,180,290,260,140,25,8,5" />
            {errors.monthly_rainfall_text && <span className="err" role="alert">{errors.monthly_rainfall_text}</span>}
          </label>
        </div>
        {errors.coords && <p className="err" role="alert">{errors.coords}</p>}
      </details>

      <div className="row" style={{ marginTop: 12 }}>
        {canCalculate ? (
          <button type="submit" className="primary" disabled={busy || hasErrors}>
            {busy ? 'Calculating…' : 'Calculate & Screen Structures'}
          </button>
        ) : (
          <span className="muted">View-only role: calculation &amp; assessment creation restricted.</span>
        )}
        {canSave && (
          <button
            type="button"
            disabled={busy || hasErrors || !form.state.trim() || !form.district.trim()}
            onClick={() => onSaveAssessment(buildPayload(form, true))}
          >
            Save Assessment &amp; Run GIS Lookup
          </button>
        )}
      </div>
    </form>
  )
}
