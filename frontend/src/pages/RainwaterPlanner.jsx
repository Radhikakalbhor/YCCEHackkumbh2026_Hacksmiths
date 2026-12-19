import React, { useCallback, useEffect, useState } from 'react'
import { api } from '../api.js'
import StationMap from '../map/StationMap.jsx'
import CalculatorForm, { INITIAL_FORM } from '../components/rainwater/CalculatorForm.jsx'
import ResultAndRecCards from '../components/rainwater/ResultAndRecCards.jsx'
import InterventionsSection from '../components/rainwater/InterventionsSection.jsx'
import ProvenanceTag from '../components/rainwater/ProvenanceTag.jsx'
import RainwaterAnalyticsView from '../components/rainwater/RainwaterAnalyticsView.jsx'
import { hasPermission } from '../components/rainwater/rainwaterUtils.js'

export default function RainwaterPlanner({ me }) {
  const [tab, setTab] = useState('analytics') // 'analytics' | 'plan' | 'gis' | 'archives'
  const [form, setForm] = useState(INITIAL_FORM)
  const [meta, setMeta] = useState(null)
  const [calcResult, setCalcResult] = useState(null)
  const [savedAssessment, setSavedAssessment] = useState(null)
  const [assessments, setAssessments] = useState(null)
  const [interventions, setInterventions] = useState(null)
  const [selectedIv, setSelectedIv] = useState(null)
  const [performance, setPerformance] = useState(null)
  const [layers, setLayers] = useState(null)
  const [radiusKm, setRadiusKm] = useState(25)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const [notice, setNotice] = useState('')

  const canCalculate = hasPermission(me, 'calculate_rainwater')
  const canSave = hasPermission(me, 'manage_rainwater_assessments')
  const canManageIv = hasPermission(me, 'manage_rainwater_interventions')
  const canProgress = hasPermission(me, 'log_intervention_progress')
  const canMedia = hasPermission(me, 'upload_intervention_media')
  const canObserve = hasPermission(me, 'log_intervention_observation')
  const canTicket = hasPermission(me, 'create_rainwater_ticket')

  const loadLayers = useCallback(async (latOverride, lonOverride) => {
    try {
      const qs = (latOverride != null && lonOverride != null)
        ? `?lat=${encodeURIComponent(latOverride)}&lon=${encodeURIComponent(lonOverride)}&radius_km=${radiusKm}`
        : `?radius_km=${radiusKm}`
      const lyRes = await api(`/rainwater/layers${qs}`).catch(() => null)
      setLayers(lyRes)
    } catch (e) {
      setErr(String(e))
    }
  }, [radiusKm])

  const loadAll = useCallback(async (latOverride, lonOverride, includeLayers = false) => {
    try {
      const [mRes, aRes, ivRes] = await Promise.all([
        api('/rainwater/meta').catch(() => null),
        api('/rainwater/assessments').catch(() => []),
        api('/rainwater/interventions').catch(() => []),
      ])
      setMeta(mRes)
      setAssessments(aRes)
      setInterventions(ivRes)
      if (includeLayers) {
        await loadLayers(latOverride, lonOverride)
      }
    } catch (e) {
      setErr(String(e))
    }
  }, [loadLayers])

  useEffect(() => {
    loadAll()
  }, [loadAll])

  // Lazy-fetch GeoJSON layers only when the user visits GIS or Archives tab (or changes radius there)
  useEffect(() => {
    if ((tab === 'gis' || tab === 'archives') && !layers) {
      loadLayers()
    }
  }, [tab, layers, loadLayers])

  // Auto-populate Analytics dashboard once when authorized and no calculation is loaded yet
  useEffect(() => {
    if (!calcResult && canCalculate && !busy) {
      api('/rainwater/calculate', {
        method: 'POST',
        body: {
          annual_rainfall_mm: Number(INITIAL_FORM.annual_rainfall_mm),
          rainfall_provenance: INITIAL_FORM.rainfall_provenance,
          roof_area_m2: Number(INITIAL_FORM.roof_area_m2),
          roof_type: INITIAL_FORM.roof_type,
          first_flush_loss_fraction: Number(INITIAL_FORM.first_flush_loss_fraction),
          include_recommendations: true,
        },
      }).then(setCalcResult).catch(() => {})
    }
  }, [calcResult, canCalculate, busy])

  const loadIntervention = async (id) => {
    try {
      setPerformance(null)
      const [iv, perf] = await Promise.all([
        api(`/rainwater/interventions/${id}`),
        api(`/rainwater/interventions/${id}/performance`).catch(() => null),
      ])
      setSelectedIv(iv)
      setPerformance(perf)
    } catch (e) {
      setErr(String(e))
    }
  }

  const runCalculate = async (payload) => {
    setBusy(true); setErr(''); setNotice('')
    try {
      const res = await api('/rainwater/calculate', { method: 'POST', body: payload })
      setCalcResult(res)
      setSavedAssessment(null)
    } catch (e) {
      setErr(String(e))
    } finally {
      setBusy(false)
    }
  }

  const runSaveAssessment = async (payload) => {
    setBusy(true); setErr(''); setNotice('')
    try {
      const res = await api('/rainwater/assessments', { method: 'POST', body: payload })
      setSavedAssessment(res)
      setCalcResult({ calculation: res.calculation, recommendations: { recommendations: res.recommendations } })
      setNotice(`Saved Assessment #${res.id} for ${res.district}, ${res.state}.`)
      await loadAll(res.lat, res.lon, true)
    } catch (e) {
      setErr(String(e))
    } finally {
      setBusy(false)
    }
  }

  const loadSavedAssessment = async (id) => {
    setErr(''); setNotice('')
    try {
      const res = await api(`/rainwater/assessments/${id}`)
      setSavedAssessment(res)
      setCalcResult({ calculation: res.calculation, recommendations: { recommendations: res.recommendations } })
      if (res.lat != null && res.lon != null) {
        await loadLayers(res.lat, res.lon)
      }
    } catch (e) {
      setErr(String(e))
    }
  }

  const handleCreateIntervention = async (rec) => {
    if (!savedAssessment) return
    setErr(''); setNotice('')
    try {
      const avgCost = rec.cost_range ? Math.round((Number(rec.cost_range.min) + Number(rec.cost_range.max)) / 2) : null
      const iv = await api('/rainwater/interventions', {
        method: 'POST',
        body: {
          assessment_id: savedAssessment.id,
          recommendation_id: rec.id || null,
          structure_type: rec.structure,
          title: `${rec.label} — ${savedAssessment.location_name || savedAssessment.district}`,
          estimated_cost_inr: avgCost,
          search_radius_km: radiusKm,
        },
      })
      setNotice(`Created Intervention #${iv.id} (${iv.stations?.length || 0} DWLR station(s) linked within ${radiusKm} km).`)
      await loadAll(iv.lat, iv.lon, true)
      await loadIntervention(iv.id)
    } catch (e) {
      setErr(String(e))
    }
  }

  const withRefresh = async (id, fn, msg) => {
    setErr(''); setNotice('')
    try {
      await fn()
      setNotice(msg)
      await loadAll()
      await loadIntervention(id)
    } catch (e) {
      setErr(String(e))
    }
  }

  const nearbyCenter = savedAssessment?.lat != null && savedAssessment?.lon != null
    ? { lat: savedAssessment.lat, lon: savedAssessment.lon, radiusKm }
    : (selectedIv?.lat != null && selectedIv?.lon != null ? { lat: selectedIv.lat, lon: selectedIv.lon, radiusKm } : null)

  return (
    <div className="rw-stack">
      <div className="info">
        <b>Screening &amp; Hydrological Provenance Notice:</b> Every metric carries a source badge
        (<ProvenanceTag type="measured" /> <ProvenanceTag type="reference" /> <ProvenanceTag type="estimated" />).
        Recommendations are rule-based screening outputs and groundwater analytics express association only (never causation).
      </div>

      {err && <div className="notice" style={{ borderColor: 'var(--crit)', color: 'var(--crit)' }} role="alert">{err}</div>}
      {notice && <div className="info" role="status">{notice}</div>}

      <div className="rw-tabs" role="tablist" aria-label="Rainwater Planner sections">
        {[
          ['analytics', 'Analytics'],
          ['plan', 'Plan & Recommendations'],
          ['gis', 'GIS & Groundwater'],
          ['archives', 'Interventions & Archives'],
        ].map(([k, label]) => (
          <button
            key={k}
            type="button"
            role="tab"
            aria-selected={tab === k}
            className="rw-tab"
            onClick={() => setTab(k)}
          >
            {label}
          </button>
        ))}
      </div>

      {tab === 'analytics' && (
        <RainwaterAnalyticsView
          result={calcResult}
          assessment={savedAssessment}
          canCalculate={canCalculate}
          onGoToPlan={() => setTab('plan')}
          onQuickCalculate={() => runCalculate({
            annual_rainfall_mm: Number(form.annual_rainfall_mm || 980),
            rainfall_provenance: form.rainfall_provenance || 'estimated',
            roof_area_m2: Number(form.roof_area_m2 || 120),
            roof_type: form.roof_type || 'rcc_concrete',
            include_recommendations: true,
          })}
        />
      )}

      {tab === 'plan' && (
        <>
          <CalculatorForm
            form={form}
            onChange={setForm}
            roofTypes={meta?.roof_types}
            canCalculate={canCalculate}
            canSave={canSave}
            busy={busy}
            onCalculate={runCalculate}
            onSaveAssessment={runSaveAssessment}
          />

          <ResultAndRecCards
            result={calcResult}
            recommendations={savedAssessment?.recommendations}
            savedAssessmentId={savedAssessment?.id}
            canCreateIntervention={canManageIv}
            onCreateIntervention={handleCreateIntervention}
          />
        </>
      )}

      {(tab === 'gis' || tab === 'archives') && (
        <div className="grid-even">
          <div className="card">
            <div className="card-head">
              <h2>Saved Site Assessments</h2>
              <span className="muted">{assessments ? `${assessments.length} record(s)` : 'Loading…'}</span>
            </div>
            {!assessments ? (
              <p className="muted">Loading assessments…</p>
            ) : assessments.length === 0 ? (
              <div className="empty">No saved assessments yet.</div>
            ) : (
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr><th>#</th><th>Location</th><th className="num">Roof m²</th><th className="num">Rain mm</th><th>Created</th></tr>
                  </thead>
                  <tbody>
                    {assessments.map((a) => (
                      <tr
                        key={a.id}
                        className="clickable"
                        aria-selected={savedAssessment?.id === a.id}
                        onClick={() => loadSavedAssessment(a.id)}
                      >
                        <td className="num">{a.id}</td>
                        <td><b>{a.location_name || a.district}</b> <span className="muted">{a.state}</span></td>
                        <td className="num">{Number(a.roof_area_m2).toFixed(1)}</td>
                        <td className="num">{Number(a.annual_rainfall_mm).toFixed(0)} <ProvenanceTag type={a.rainfall_provenance} /></td>
                        <td className="mono muted">{String(a.created_at).slice(0, 10)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          <div className="card">
            <div className="card-head">
              <h2>Rainwater GIS &amp; Nearby Stations</h2>
              <label className="row muted" style={{ fontSize: 12 }}>
                Radius (km):
                <input
                  type="number"
                  min="1"
                  max="250"
                  style={{ width: 70 }}
                  value={radiusKm}
                  onChange={(e) => setRadiusKm(Number(e.target.value) || 25)}
                />
              </label>
            </div>
            {!layers ? (
              <p className="muted">Loading GIS layers…</p>
            ) : (
              <>
                <StationMap rainwaterLayers={layers} nearbyCenter={nearbyCenter} />
                {Array.isArray(layers.nearby_stations) && layers.nearby_stations.length > 0 && (
                  <div className="muted" style={{ marginTop: 8, fontSize: 12 }}>
                    <b>Nearby DWLR stations within {layers.search_radius_km} km:</b>{' '}
                    {layers.nearby_stations.map((s) => `${s.station_id} (${s.distance_km} km)`).join(', ')}
                  </div>
                )}
              </>
            )}
          </div>
        </div>
      )}

      {tab === 'archives' && (
        <InterventionsSection
          interventions={interventions}
          selected={selectedIv}
          performance={performance}
          canManage={canManageIv}
          canProgress={canProgress}
          canMedia={canMedia}
          canObserve={canObserve}
          canTicket={canTicket}
          onSelect={loadIntervention}
          onOpenTicket={(id) => withRefresh(id, () => api(`/rainwater/interventions/${id}/ticket`, { method: 'POST' }), `Opened governance ticket for Intervention #${id}.`)}
          onAddProgress={(id, body) => withRefresh(id, () => api(`/rainwater/interventions/${id}/progress`, { method: 'POST', body }), `Progress saved for Intervention #${id}.`)}
          onUploadMedia={(id, fileObj) => {
            const f = new FormData(); f.append('file', fileObj)
            return withRefresh(id, () => api(`/rainwater/interventions/${id}/media`, { method: 'POST', form: f }), `Media uploaded to Intervention #${id}.`)
          }}
          onAddCost={(id, body) => withRefresh(id, () => api(`/rainwater/interventions/${id}/costs`, { method: 'POST', body }), `Cost recorded for Intervention #${id}.`)}
          onAddObservation={(id, body) => withRefresh(id, () => api(`/rainwater/interventions/${id}/observations`, { method: 'POST', body }), `Observation saved for Intervention #${id}.`)}
        />
      )}
    </div>
  )
}
