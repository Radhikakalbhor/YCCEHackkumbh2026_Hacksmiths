import React from 'react'
import { Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import ProvenanceTag from './ProvenanceTag.jsx'
import { suitabilityBadgeClass } from './rainwaterUtils.js'

export default function ResultAndRecCards({
  result,
  recommendations,
  savedAssessmentId,
  canCreateIntervention,
  onCreateIntervention,
}) {
  if (!result) return null
  const calc = result.calculation || result
  const ann = calc.annual_harvestable || {}
  const budget = calc.water_budget || {}
  const rech = calc.recharge_potential_separate || {}
  const sizing = calc.storage_sizing || {}
  const demand = calc.household_demand || {}
  const savings = calc.demand_savings || {}
  const ms = calc.monthly_and_seasonal || {}
  const coeff = calc.inputs?.runoff_coefficient || {}
  const recs = recommendations || result.recommendations?.recommendations || []

  const budgetChartData = [
    { component: 'Stored', volume_m3: Number(budget.stored_m3 || 0) },
    { component: 'Recharge', volume_m3: Number(budget.recharge_m3 || 0) },
    { component: 'Losses', volume_m3: Number(budget.losses_m3 || 0) },
  ]

  return (
    <div className="rw-stack">
      <div className="card">
        <div className="card-head">
          <h2>Harvesting Yield &amp; Non-Overlapping Water Budget</h2>
          <ProvenanceTag type={ann.provenance || 'estimated'} />
          {coeff.origin && <ProvenanceTag type={coeff.provenance || 'reference'} extra={`C=${coeff.value} (${coeff.origin})`} />}
        </div>

        <div className="kpis">
          <div className="kpi">
            <div className="kpi-label">Annual gross harvestable</div>
            <div className="kpi-val">{Number(ann.volume_m3 || 0).toFixed(2)} m³</div>
            <div className="muted">{Number(ann.volume_litres || 0).toLocaleString()} L · <ProvenanceTag type={ann.provenance} /></div>
          </div>
          <div className="kpi">
            <div className="kpi-label">Net usable after first-flush</div>
            <div className="kpi-val">{Number(ann.net_after_first_flush_m3 || 0).toFixed(2)} m³</div>
            <div className="muted">Loss frac {(calc.inputs?.first_flush_loss_fraction?.value ?? 0.1).toFixed(2)} · <ProvenanceTag type="estimated" /></div>
          </div>
          <div className="kpi">
            <div className="kpi-label">Budget: Stored + Recharge + Losses</div>
            <div className="kpi-val">
              {Number(budget.stored_m3 || 0).toFixed(1)} + {Number(budget.recharge_m3 || 0).toFixed(1)} + {Number(budget.losses_m3 || 0).toFixed(1)} m³
            </div>
            <div className="muted">Sum = {Number(budget.harvestable_m3 || 0).toFixed(2)} m³ (no double counting)</div>
          </div>
          <div className="kpi">
            <div className="kpi-label">Separate recharge potential</div>
            <div className="kpi-val">{Number(rech.standalone_recharge_potential_m3 || 0).toFixed(2)} m³</div>
            <div className="muted">If 0% stored · do not add to stored · <ProvenanceTag type="estimated" /></div>
          </div>
          <div className="kpi">
            <div className="kpi-label">Recommended storage tank</div>
            <div className="kpi-val">{sizing.available ? `${sizing.recommended_tank_m3} m³` : 'Not sized'}</div>
            <div className="muted">{sizing.available ? `${Number(sizing.recommended_tank_litres).toLocaleString()} L` : `Missing: ${(sizing.inputs_missing || []).join(', ')}`}</div>
          </div>
          <div className="kpi">
            <div className="kpi-label">Household demand coverage</div>
            <div className="kpi-val">{savings.available ? `${savings.demand_coverage_pct}%` : 'Unavailable'}</div>
            <div className="muted">{demand.available ? `${demand.annual_demand_m3} m³/yr demand` : 'Needs population & LPCD'}</div>
          </div>
        </div>

        <div className="grid-even" style={{ marginTop: 14 }}>
          <div>
            <h3 className="h3">Water Budget Partition (m³)</h3>
            <div style={{ height: 190 }}>
              <ResponsiveContainer>
                <BarChart data={budgetChartData}>
                  <CartesianGrid strokeDasharray="2 4" vertical={false} />
                  <XAxis dataKey="component" fontSize={12} />
                  <YAxis fontSize={12} unit=" m³" />
                  <Tooltip formatter={(v) => `${Number(v).toFixed(2)} m³`} />
                  <Bar dataKey="volume_m3" name="Volume (m³)" fill="#0369a1" />
                </BarChart>
              </ResponsiveContainer>
            </div>
          </div>
          <div>
            <h3 className="h3">Monthly &amp; Seasonal Collection</h3>
            {ms.available && Array.isArray(ms.months) ? (
              <div style={{ height: 190 }}>
                <ResponsiveContainer>
                  <BarChart data={ms.months}>
                    <CartesianGrid strokeDasharray="2 4" vertical={false} />
                    <XAxis dataKey="label" fontSize={11} />
                    <YAxis fontSize={11} unit=" m³" />
                    <Tooltip />
                    <Legend />
                    <Bar dataKey="net_usable_m3" name="Net usable (m³)" fill="#15803d" />
                  </BarChart>
                </ResponsiveContainer>
              </div>
            ) : (
              <div className="empty">
                <b>Monthly chart unavailable:</b> {ms.reason || 'Supply a real 12-month rainfall distribution to view monthly/seasonal volumes.'}
              </div>
            )}
          </div>
        </div>

        <details style={{ marginTop: 10 }}>
          <summary style={{ cursor: 'pointer', fontSize: 12 }} className="muted">Stated formula &amp; assumptions</summary>
          <ul className="reasons" style={{ marginTop: 6 }}>
            {(calc.assumptions || []).map((a, i) => <li key={i}>{a}</li>)}
          </ul>
        </details>
      </div>

      <div className="card">
        <div className="card-head">
          <h2>Structure Screening Recommendations (CGWB / BIS Rules)</h2>
          <ProvenanceTag type="estimated" extra="Screening-level" />
        </div>
        <div className="notice" style={{ marginBottom: 12 }}>
          All recommendations are screening-level only and require site inspection, percolation testing, water-quality verification, and sign-off by a qualified engineer or hydrogeologist.
        </div>
        <div className="rw-rec-grid">
          {recs.map((rec) => (
            <article key={rec.structure} className="card" style={{ padding: 12 }}>
              <div className="row" style={{ justifyContent: 'space-between', marginBottom: 6 }}>
                <strong>{rec.label}</strong>
                <span className={`badge ${suitabilityBadgeClass(rec.suitability)}`}>{rec.suitability}</span>
              </div>
              <div className="row muted" style={{ marginBottom: 6 }}>
                <span>Confidence: <b>{Math.round(Number(rec.confidence || 0) * 100)}%</b></span>
                <ProvenanceTag type={rec.provenance || 'estimated'} />
              </div>
              <ul className="reasons" style={{ marginBottom: 8 }}>
                {(rec.reasons || []).map((r, idx) => <li key={idx}>{r}</li>)}
              </ul>
              {Array.isArray(rec.inputs_missing) && rec.inputs_missing.length > 0 && (
                <div className="notice" style={{ marginBottom: 8, fontSize: 12 }}>
                  <b>Missing inputs (not guessed):</b> {rec.inputs_missing.join(', ')}
                </div>
              )}
              <div className="muted" style={{ fontSize: 12, marginBottom: 4 }}>
                <b>Dimensions:</b>{' '}
                {rec.suggested_dimensions
                  ? Object.entries(rec.suggested_dimensions).filter(([k]) => k !== 'assumptions').map(([k, v]) => `${k}: ${v}`).join(' · ')
                  : 'null (engineering inputs missing)'}
              </div>
              {rec.cost_range && (
                <div className="muted" style={{ fontSize: 12, marginBottom: 6 }}>
                  <b>Cost band ({rec.cost_range.currency} {rec.cost_range.year}):</b>{' '}
                  ₹{Number(rec.cost_range.min).toLocaleString()} – ₹{Number(rec.cost_range.max).toLocaleString()}{' '}
                  <ProvenanceTag type={rec.cost_range.provenance || 'estimated'} />
                </div>
              )}
              <div className="muted" style={{ fontSize: 11, marginBottom: 8 }}>
                Basis: {(rec.basis || []).join('; ')}
              </div>
              {canCreateIntervention && savedAssessmentId && rec.suitability !== 'Not recommended' && (
                <button
                  type="button"
                  onClick={() => onCreateIntervention(rec)}
                >
                  Plan {rec.label}
                </button>
              )}
            </article>
          ))}
        </div>
      </div>
    </div>
  )
}
