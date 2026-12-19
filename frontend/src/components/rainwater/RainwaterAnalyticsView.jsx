import React, { useState } from 'react'
import {
  Bar,
  CartesianGrid,
  ComposedChart,
  Legend,
  Line,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import ProvenanceTag from './ProvenanceTag.jsx'

// 1 TCM (Thousand Cubic Metres) = 1,000 m3
const toTcm = (m3) => (m3 == null ? '—' : (Number(m3) / 1000).toFixed(3))

function TankGaugeSvg({ fillPct, statusLabel, statusColor }) {
  const clamped = Math.max(0, Math.min(100, Number(fillPct || 0)))
  const waterH = Math.round((clamped / 100) * 86)
  const waterY = 114 - waterH
  // Slider marker position along 22..118 vertical track (top = high/safe, bottom = low/critical)
  const markerY = Math.round(112 - (clamped / 100) * 84)

  return (
    <svg
      viewBox="0 0 210 140"
      width="210"
      height="140"
      role="img"
      aria-label={`Rainwater vessel fill ${clamped.toFixed(0)}% (${statusLabel})`}
      style={{ display: 'block', maxWidth: '100%' }}
    >
      {/* Piping / collection frame */}
      <path d="M26 52 L26 20 L114 20 L114 52" fill="none" stroke="#f59e0b" strokeWidth="6" strokeLinecap="round" strokeLinejoin="round" />
      <rect x="67" y="16" width="6" height="58" rx="2" fill="#1e293b" />
      {/* Vessel cylinder body */}
      <rect x="34" y="34" width="72" height="86" rx="10" fill="#cbd5e1" opacity="0.55" />
      {waterH > 0 && (
        <rect x="34" y={waterY} width="72" height={waterH + 6} rx="8" fill="#38bdf8" opacity="0.88" />
      )}
      <ellipse cx="70" cy="36" rx="36" ry="8" fill="#94a3b8" opacity="0.6" />
      <ellipse cx="70" cy="126" rx="36" ry="5" fill="#94a3b8" opacity="0.25" />

      {/* Indicator track + slider */}
      <line x1="138" y1="24" x2="138" y2="116" stroke="#334155" strokeWidth="2.5" strokeLinecap="round" />
      <rect x="132" y={markerY - 5} width="12" height="10" rx="3" fill={statusColor} />
      <text x="148" y={markerY + 4} fontSize="10" fontWeight="600" fill="currentColor">
        {clamped.toFixed(0)}%
      </text>

      {/* Safe / Balanced / Low scale bar */}
      <rect x="184" y="24" width="6" height="30" rx="2" fill="#15803d" />
      <rect x="184" y="56" width="6" height="30" rx="2" fill="#f59e0b" />
      <rect x="184" y="88" width="6" height="28" rx="2" fill="#b91c1c" />
      <text x="180" y="36" fontSize="9" textAnchor="end" fill="#15803d">Surplus</text>
      <text x="180" y="73" fontSize="9" textAnchor="end" fill="#b45309">Moderate</text>
      <text x="180" y="108" fontSize="9" textAnchor="end" fill="#b91c1c">Deficit</text>
    </svg>
  )
}

export default function RainwaterAnalyticsView({
  result,
  assessment,
  canCalculate,
  onGoToPlan,
  onQuickCalculate,
}) {
  const [unitMode, setUnitMode] = useState('m3') // 'm3' | 'litres'
  const [openAcc, setOpenAcc] = useState({ runoff: true, stored: false, recharge: false })

  if (!result) {
    return (
      <div className="card">
        <div className="card-head">
          <h2>Rainwater Balance Analytics Overview</h2>
          <ProvenanceTag type="estimated" />
        </div>
        <div className="empty">
          No calculation loaded yet. Compute a site scenario or select a saved assessment to populate water-balance charts and vessel gauges.
        </div>
        <div className="row" style={{ marginTop: 12 }}>
          {canCalculate && (
            <button type="button" className="primary" onClick={onQuickCalculate}>
              Run Default Screening Calculation
            </button>
          )}
          <button type="button" onClick={onGoToPlan}>
            Open Inputs in Plan Tab
          </button>
        </div>
      </div>
    )
  }

  const calc = result.calculation || result
  const ann = calc.annual_harvestable || {}
  const budget = calc.water_budget || {}
  const rech = calc.recharge_potential_separate || {}
  const demand = calc.household_demand || {}
  const savings = calc.demand_savings || {}
  const sizing = calc.storage_sizing || {}
  const ms = calc.monthly_and_seasonal || {}
  const coeff = calc.inputs?.runoff_coefficient || {}
  const rainIn = calc.inputs?.annual_rainfall_mm || {}

  const grossM3 = Number(ann.volume_m3 || 0)
  const netM3 = Number(ann.net_after_first_flush_m3 || 0)
  const storedM3 = Number(budget.stored_m3 || 0)
  const rechargeM3 = Number(budget.recharge_m3 || 0)
  const lossesM3 = Number(budget.losses_m3 || 0)
  const standaloneRechM3 = Number(rech.standalone_recharge_potential_m3 || 0)

  const fmtVol = (m3) => (unitMode === 'litres' ? `${Math.round(Number(m3) * 1000).toLocaleString()} L` : `${Number(m3).toFixed(2)} m³`)

  // Chart 1: Non-overlapping water balance waterfall / flow stages (no fabricated time series)
  const balanceSeries = [
    { stage: 'Gross Runoff', value_m3: Number(grossM3.toFixed(2)) },
    { stage: 'Net Usable', value_m3: Number(netM3.toFixed(2)) },
    { stage: 'Stored', value_m3: Number(storedM3.toFixed(2)) },
    { stage: 'Recharge', value_m3: Number(rechargeM3.toFixed(2)) },
    { stage: 'Losses', value_m3: Number(lossesM3.toFixed(2)) },
  ]

  // Status & vessel gauge percentage
  const demandAvailable = Boolean(demand.available && Number(demand.annual_demand_m3) > 0)
  const utilPct = demandAvailable
    ? Number(savings.demand_coverage_pct || 0)
    : (grossM3 > 0 ? ((storedM3 + rechargeM3) / grossM3) * 100 : 0)

  const gaugeStatus = demandAvailable
    ? (utilPct >= 75 ? { label: 'HIGH COVERAGE', color: '#15803d', cls: 'Low' }
      : utilPct >= 35 ? { label: 'MODERATE COVERAGE', color: '#b45309', cls: 'Moderate' }
        : { label: 'LOW COVERAGE (DEFICIT)', color: '#b91c1c', cls: 'Critical' })
    : { label: 'CAPTURE EFFICIENCY', color: '#0369a1', cls: 'Moderate' }

  const toggle = (k) => setOpenAcc((prev) => ({ ...prev, [k]: !prev[k] }))

  return (
    <div className="rw-analytics-grid">
      {/* Left Column: Balance Trajectory + Rainfall/Collection */}
      <div className="rw-stack">
        <div className="card">
          <div className="card-head">
            <div>
              <div className="muted">Current usable rainwater balance</div>
              <div className="rw-hero-num">
                {fmtVol(netM3)} <span className="muted">({toTcm(netM3)} TCM)</span>
              </div>
            </div>
            <span className="sp" />
            <ProvenanceTag type="estimated" />
            {assessment && <span className="chip">{assessment.location_name || assessment.district}</span>}
          </div>
          <div style={{ height: 205 }}>
            <ResponsiveContainer>
              <ComposedChart data={balanceSeries} margin={{ top: 8, right: 12, left: 0, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" vertical={false} />
                <XAxis dataKey="stage" fontSize={11} />
                <YAxis fontSize={11} unit=" m³" width={54} />
                <Tooltip formatter={(v) => `${Number(v).toFixed(2)} m³`} />
                <Legend />
                <Bar dataKey="value_m3" name="Budget component (m³)" fill="#93c5fd" radius={[4, 4, 0, 0]} />
                <Line type="monotone" dataKey="value_m3" name="Allocation path" stroke="#0369a1" strokeWidth={2} dot={{ r: 4 }} />
              </ComposedChart>
            </ResponsiveContainer>
          </div>
          <div className="muted" style={{ marginTop: 4 }}>
            Conservation invariant: Harvestable ({fmtVol(grossM3)}) = Stored ({fmtVol(storedM3)}) + Recharge ({fmtVol(rechargeM3)}) + Losses ({fmtVol(lossesM3)}).
          </div>
        </div>

        <div className="card">
          <div className="card-head">
            <div>
              <div className="muted">Annual rainfall &amp; seasonal distribution</div>
              <div style={{ fontSize: 20, fontWeight: 600 }}>
                {Number(rainIn.value || 0).toLocaleString()} mm{' '}
                <span className="muted">({fmtVol(grossM3)} gross)</span>
              </div>
            </div>
            <span className="sp" />
            <div className="rw-pill-toggle" role="group" aria-label="Volume display unit">
              <button type="button" aria-pressed={unitMode === 'm3'} onClick={() => setUnitMode('m3')}>m³</button>
              <button type="button" aria-pressed={unitMode === 'litres'} onClick={() => setUnitMode('litres')}>Litres</button>
            </div>
            <ProvenanceTag type={rainIn.provenance || 'estimated'} />
          </div>

          {ms.available && Array.isArray(ms.months) ? (
            <div style={{ height: 215 }}>
              <ResponsiveContainer>
                <ComposedChart data={ms.months} margin={{ top: 8, right: 12, left: 0, bottom: 0 }}>
                  <CartesianGrid strokeDasharray="3 3" vertical={false} />
                  <XAxis dataKey="label" fontSize={11} />
                  <YAxis yAxisId="rain" fontSize={11} unit=" mm" width={50} />
                  <YAxis yAxisId="vol" orientation="right" fontSize={11} unit=" m³" width={52} />
                  <Tooltip />
                  <Legend />
                  <Bar yAxisId="rain" dataKey="rainfall_mm" name="Rainfall (mm)" fill="#60a5fa" radius={[3, 3, 0, 0]} />
                  <Line yAxisId="vol" type="monotone" dataKey="net_usable_m3" name="Net yield (m³)" stroke="#15803d" strokeWidth={2} />
                </ComposedChart>
              </ResponsiveContainer>
            </div>
          ) : (
            <div className="empty">
              <b>Monthly distribution not available:</b> {ms.reason || 'Supply a real 12-month rainfall array in the Plan tab to view monthly bars.'}
            </div>
          )}
        </div>
      </div>

      {/* Right Column: Vessel Status + Supply vs Demand + Expandable Accordion Summary */}
      <div className="card" style={{ display: 'grid', gap: 14, alignContent: 'start' }}>
        <div className="row" style={{ justifyContent: 'space-between', alignItems: 'flex-start' }}>
          <div>
            <h2 style={{ margin: '0 0 4px' }}>Supply, Storage &amp; Recharge Balance</h2>
            <div style={{ fontSize: 13 }}>
              Total Harvestable Potential: <b>{fmtVol(grossM3)}</b> ({toTcm(grossM3)} TCM){' '}
              <ProvenanceTag type="estimated" />
            </div>
            <div style={{ marginTop: 6 }}>
              <button type="button" className="primary" onClick={onGoToPlan}>
                Adjust Inputs &amp; Recommendations
              </button>
            </div>
          </div>
          <div className="row" style={{ gap: 18 }}>
            <div>
              <div className="muted">Net Usable Supply</div>
              <div style={{ fontSize: 16, fontWeight: 600, color: 'var(--warn)' }}>{fmtVol(netM3)}</div>
            </div>
            <div>
              <div className="muted">Annual Demand</div>
              <div style={{ fontSize: 16, fontWeight: 600 }}>
                {demandAvailable ? fmtVol(demand.annual_demand_m3) : 'Not provided'}
              </div>
            </div>
          </div>
        </div>

        <div className="rw-gauge-row">
          <div>
            <div style={{ fontSize: 13, marginBottom: 4 }}>
              Status: <span className={`badge ${gaugeStatus.cls}`}>{gaugeStatus.label} ({utilPct.toFixed(0)}%)</span>
            </div>
            <p className="muted" style={{ margin: 0 }}>
              {demandAvailable
                ? `Stored rainwater meets ${savings.demand_coverage_pct}% of annual household demand (${savings.days_of_demand_supplied} days/yr).`
                : 'Showing net capture efficiency (100% − loss fraction). Add population and LPCD in Plan tab for demand coverage.'}
            </p>
            <div style={{ marginTop: 8 }}>
              <ProvenanceTag type="estimated" extra={demandAvailable ? 'Demand & sizing' : 'Supply only'} />
            </div>
          </div>
          <TankGaugeSvg fillPct={utilPct} statusLabel={gaugeStatus.label} statusColor={gaugeStatus.color} />
        </div>

        {/* Expandable Accordion Breakdown matching Ekatvam-style KPI rows */}
        <div className="rw-acc-list">
          <div className="rw-acc">
            <button type="button" className="rw-acc-btn" aria-expanded={openAcc.runoff} onClick={() => toggle('runoff')}>
              <span>Total Harvestable Runoff: <b>{fmtVol(grossM3)}</b> ({toTcm(grossM3)} TCM)</span>
              <span>{openAcc.runoff ? '▲' : '▼'}</span>
            </button>
            {openAcc.runoff && (
              <div className="rw-acc-body muted">
                Formula: <code>V_m3 = R_mm × A_m2 × C / 1000</code> · Roof {calc.inputs?.roof_area_m2?.value} m² ·
                Coefficient <b>C = {coeff.value}</b> ({coeff.origin}: {coeff.source}). First-flush loss: {fmtVol(calc.water_budget?.losses_breakdown_m3?.first_flush_and_conveyance_m3 || 0)}.
              </div>
            )}
          </div>

          <div className="rw-acc">
            <button type="button" className="rw-acc-btn" aria-expanded={openAcc.stored} onClick={() => toggle('stored')}>
              <span>Total Allocated Storage &amp; Tank Sizing: <b>{fmtVol(storedM3)}</b></span>
              <span>{openAcc.stored ? '▲' : '▼'}</span>
            </button>
            {openAcc.stored && (
              <div className="rw-acc-body muted">
                {sizing.available
                  ? `Recommended dry-period tank capacity: ${sizing.recommended_tank_m3} m³ (${Number(sizing.recommended_tank_litres).toLocaleString()} L) using ${sizing.dry_period_days} dry days. ${sizing.method}`
                  : `Tank sizing not computed — missing: ${(sizing.inputs_missing || []).join(', ')}.`}
              </div>
            )}
          </div>

          <div className="rw-acc">
            <button type="button" className="rw-acc-btn" aria-expanded={openAcc.recharge} onClick={() => toggle('recharge')}>
              <span>Groundwater Recharge &amp; Separate Potential: <b>{fmtVol(rechargeM3)}</b></span>
              <span>{openAcc.recharge ? '▲' : '▼'}</span>
            </button>
            {openAcc.recharge && (
              <div className="rw-acc-body muted">
                Budget recharge allocated after storage: <b>{fmtVol(rechargeM3)}</b>. Separate upper-bound recharge potential (if 0% stored): <b>{fmtVol(standaloneRechM3)}</b> (never double-counted with stored water). Uncaptured overflow losses: {fmtVol(calc.water_budget?.losses_breakdown_m3?.uncaptured_spill_and_evaporation_m3 || 0)}.
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  )
}
