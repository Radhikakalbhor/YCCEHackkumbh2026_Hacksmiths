import React, { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Area,
  CartesianGrid,
  ComposedChart,
  Legend,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { api, fmt } from '../api.js'
import ProvenanceTag from '../components/rainwater/ProvenanceTag.jsx'

const ALERT_BADGE_CLS = {
  Critical: 'Critical',
  Warning: 'High',
  Watch: 'Moderate',
  Stable: 'Low',
}

export default function LstmDashboard({ me, onOpenRainwater }) {
  const [demoMode, setDemoMode] = useState(false)
  const [stationData, setStationData] = useState(null)
  const [district, setDistrict] = useState('')
  const [stationId, setStationId] = useState('')
  const [horizonDays, setHorizonDays] = useState(30)
  const [status, setStatus] = useState(null)
  const [metricsData, setMetricsData] = useState(null)
  const [pred, setPred] = useState(null)
  const [busyTrain, setBusyTrain] = useState(false)
  const [busyPred, setBusyPred] = useState(false)
  const [err, setErr] = useState('')
  const [notice, setNotice] = useState('')

  const canTrain = me?.role === 'ADMIN' || (me?.permissions || []).some((p) => p === 'run_pipeline' || p === 'view_metrics')

  const loadMeta = useCallback(async (isDemo) => {
    try {
      const [stRes, mRes, listRes] = await Promise.all([
        api(`/forecast/lstm/status?demo_mode=${isDemo}`).catch(() => null),
        api(`/forecast/lstm/metrics?demo_mode=${isDemo}`).catch(() => null),
        api('/forecast/lstm/stations?min_days=120').catch(() => null),
      ])
      setStatus(stRes)
      setMetricsData(mRes)
      setStationData(listRes)
      if (!isDemo && listRes?.stations?.length) {
        const firstElig = listRes.stations.find((s) => s.eligible) || listRes.stations[0]
        setStationId((prev) => prev || firstElig.station_id)
      }
    } catch (e) {
      setErr(String(e))
    }
  }, [])

  useEffect(() => {
    loadMeta(demoMode)
  }, [demoMode, loadMeta])

  const eligibleStations = useMemo(() => {
    const all = stationData?.stations || []
    return all.filter((s) => (!district || s.district === district))
  }, [stationData, district])

  const runPredict = useCallback(async () => {
    const targetSid = demoMode ? 'DEMO_SYNTH_01' : stationId
    if (!targetSid) return
    setBusyPred(true); setErr('')
    try {
      const qs = `?station_id=${encodeURIComponent(targetSid)}&horizon_days=${horizonDays}&demo_mode=${demoMode}`
      const res = await api(`/forecast/lstm/predict${qs}`)
      setPred(res)
    } catch (e) {
      setErr(String(e))
    } finally {
      setBusyPred(false)
    }
  }, [stationId, horizonDays, demoMode])

  useEffect(() => {
    if (status?.trained && (demoMode || stationId)) {
      runPredict()
    }
  }, [status?.trained, demoMode, stationId, horizonDays, runPredict])

  const handleTrain = async () => {
    setBusyTrain(true); setErr(''); setNotice('')
    try {
      const res = await api('/forecast/lstm/train', {
        method: 'POST',
        body: { demo_mode: demoMode, epochs: demoMode ? 18 : 20, horizon_days: 30, seq_len: 30 },
      })
      setNotice(
        `Trained ${demoMode ? 'DEMO (SIMULATED)' : 'REAL DWLR'} LSTM in ${res.meta?.train_seconds}s ` +
        `(${res.meta?.n_train_sequences} train / ${res.meta?.n_val_sequences} val / ${res.meta?.n_test_sequences} test sequences).`
      )
      await loadMeta(demoMode)
      await runPredict()
    } catch (e) {
      setErr(String(e))
    } finally {
      setBusyTrain(false)
    }
  }

  // Merge history + forecast into one continuous chart series
  const trendChart = useMemo(() => {
    if (!pred?.available) return []
    const hist = (pred.history || []).map((h) => ({
      date: h.date,
      observed_depth_m: h.observed_depth_m,
      rainfall_mm: h.rainfall_mm,
      predicted_depth_m: null,
      lo_90_m: null,
      hi_90_m: null,
    }))
    if (hist.length > 0) {
      const last = hist[hist.length - 1]
      last.predicted_depth_m = last.observed_depth_m
      last.lo_90_m = last.observed_depth_m
      last.hi_90_m = last.observed_depth_m
    }
    const fc = (pred.forecast || []).map((f) => ({
      date: f.date,
      observed_depth_m: null,
      rainfall_mm: null,
      predicted_depth_m: f.predicted_depth_m,
      band_range: [f.lo_90_m, f.hi_90_m],
      lo_90_m: f.lo_90_m,
      hi_90_m: f.hi_90_m,
    }))
    return [...hist, ...fc]
  }, [pred])

  const hKey = horizonDays <= 1 ? '1d' : horizonDays <= 7 ? '7d' : horizonDays <= 14 ? '14d' : '30d'
  const activeMetrics = metricsData?.metrics?.[hKey] || metricsData?.metrics?.['7d'] || null

  return (
    <div className="rw-stack">
      <div className="info">
        <b>PyTorch Multivariate LSTM Forecasting:</b> Chronological 70/15/15 split with train-only scaling and split-conformal 90% uncertainty intervals.
        {demoMode ? (
          <> Currently viewing <ProvenanceTag type="simulated" extra="DEMO MODE — NOT REAL MEASUREMENTS" /></>
        ) : (
          <> Trained on QC-validated DWLR stations <ProvenanceTag type="measured" /> (optional weather covariates from <span className="mono">weather_recent</span>).</>
        )}
      </div>

      {err && <div className="notice" style={{ borderColor: 'var(--crit)', color: 'var(--crit)' }} role="alert">{err}</div>}
      {notice && <div className="info" role="status">{notice}</div>}

      {/* Filter & Training Controls */}
      <div className="card">
        <div className="card-head">
          <h2>Model Controls &amp; Station Selection</h2>
          <span className="sp" />
          <div className="rw-pill-toggle" role="group" aria-label="Data source mode">
            <button type="button" aria-pressed={!demoMode} onClick={() => { setDemoMode(false); setPred(null) }}>Real DWLR</button>
            <button type="button" aria-pressed={demoMode} onClick={() => { setDemoMode(true); setPred(null) }}>Demo (SIM)</button>
          </div>
          {canTrain && (
            <button type="button" className="primary" disabled={busyTrain} onClick={handleTrain}>
              {busyTrain ? 'Training LSTM…' : (status?.trained ? 'Retrain LSTM' : 'Train LSTM Model')}
            </button>
          )}
        </div>

        <div className="rw-form-grid">
          <label className="field">
            District filter
            <select value={district} disabled={demoMode} onChange={(e) => { setDistrict(e.target.value); setStationId('') }}>
              <option value="">All districts ({stationData?.districts?.length || 0})</option>
              {(stationData?.districts || []).map((d) => <option key={d} value={d}>{d}</option>)}
            </select>
          </label>

          <label className="field">
            Monitoring station
            <select
              value={demoMode ? 'DEMO_SYNTH_01' : stationId}
              disabled={demoMode}
              onChange={(e) => setStationId(e.target.value)}
            >
              {demoMode && <option value="DEMO_SYNTH_01">DEMO_SYNTH_01 (Synthetic)</option>}
              {!demoMode && eligibleStations.map((s) => (
                <option key={s.station_id} value={s.station_id}>
                  {s.station_id} — {s.district} ({s.valid_readings} pts{s.eligible ? '' : ', insufficient'})
                </option>
              ))}
            </select>
          </label>

          <label className="field">
            Prediction horizon
            <select value={horizonDays} onChange={(e) => setHorizonDays(Number(e.target.value))}>
              <option value={7}>7 days ahead</option>
              <option value={14}>14 days ahead</option>
              <option value={30}>30 days ahead</option>
            </select>
          </label>

          <div className="row" style={{ alignItems: 'flex-end' }}>
            <button type="button" disabled={busyPred || !status?.trained} onClick={runPredict}>
              {busyPred ? 'Predicting…' : 'Refresh Prediction'}
            </button>
          </div>
        </div>
      </div>

      {!status?.trained && (
        <div className="card">
          <div className="empty">
            No {demoMode ? 'demo' : 'real-data'} LSTM model is trained yet. {canTrain ? 'Click "Train LSTM Model" above to train and evaluate against the Persistence baseline.' : 'Ask an ADMIN, RESEARCHER, or WATER_MANAGER to train the model.'}
          </div>
        </div>
      )}

      {pred && !pred.available && (
        <div className="card">
          <div className="empty"><b>Reliable forecast unavailable:</b> {pred.reason}</div>
        </div>
      )}

      {pred?.available && (
        <>
          <div className="kpis">
            <div className="kpi">
              <div className="kpi-label">Current observed depth</div>
              <div className="kpi-val">{fmt(pred.current_observed_depth_m, 2)} m</div>
              <div className="muted">as of {pred.as_of_date} · <ProvenanceTag type={pred.provenance} /></div>
            </div>
            <div className="kpi">
              <div className="kpi-label">Predicted depth (+{pred.horizon_days}d)</div>
              <div className="kpi-val">{fmt(pred.predicted_depth_m, 2)} m</div>
              <div className="muted">Δ {pred.projected_change_m >= 0 ? '+' : ''}{fmt(pred.projected_change_m, 2)} m · <ProvenanceTag type={pred.prediction_provenance} /></div>
            </div>
            <div className="kpi">
              <div className="kpi-label">Groundwater decline alert</div>
              <div className="kpi-val"><span className={`badge ${ALERT_BADGE_CLS[pred.decline_alert] || 'Moderate'}`}>{pred.decline_alert}</span></div>
              <div className="muted">{pred.rainwater_context?.stress_level}</div>
            </div>
            <div className="kpi">
              <div className="kpi-label">Model accuracy ({hKey} held-out test)</div>
              <div className="kpi-val">R² {activeMetrics?.lstm?.r2 ?? '—'}</div>
              <div className="muted">RMSE {activeMetrics?.lstm?.rmse ?? '—'} m · MAE {activeMetrics?.lstm?.mae ?? '—'} m</div>
            </div>
          </div>

          <div className="card">
            <div className="card-head">
              <h2>Historical Trend &amp; Future LSTM Forecast ({pred.horizon_days}d + 90% Interval)</h2>
              <ProvenanceTag type={pred.prediction_provenance} />
            </div>
            <div style={{ height: 270 }}>
              <ResponsiveContainer>
                <ComposedChart data={trendChart} margin={{ top: 8, right: 16, left: 0, bottom: 0 }}>
                  <CartesianGrid strokeDasharray="3 3" vertical={false} />
                  <XAxis dataKey="date" fontSize={11} minTickGap={24} />
                  <YAxis reversed fontSize={11} unit=" m" width={54} domain={['auto', 'auto']} />
                  <Tooltip />
                  <Legend />
                  <Area type="monotone" dataKey="band_range" name="90% conformal band" fill="#93c5fd" stroke="none" fillOpacity={0.35} />
                  <Line type="monotone" dataKey="observed_depth_m" name="Observed depth (m bgl)" stroke="#0f172a" dot={false} strokeWidth={2} />
                  <Line type="monotone" dataKey="predicted_depth_m" name="LSTM predicted (m bgl)" stroke="#0369a1" dot={false} strokeWidth={2} strokeDasharray="5 4" />
                </ComposedChart>
              </ResponsiveContainer>
            </div>
          </div>

          <div className="grid-even">
            <div className="card">
              <div className="card-head">
                <h2>Actual vs Predicted (Held-out Test Set)</h2>
                <ProvenanceTag type={pred.provenance} />
              </div>
              {pred.test_comparison?.length ? (
                <div style={{ height: 220 }}>
                  <ResponsiveContainer>
                    <LineChart data={pred.test_comparison}>
                      <CartesianGrid strokeDasharray="3 3" vertical={false} />
                      <XAxis dataKey="origin_date" fontSize={10} minTickGap={24} />
                      <YAxis reversed fontSize={11} unit=" m" width={50} domain={['auto', 'auto']} />
                      <Tooltip />
                      <Legend />
                      <Line type="monotone" dataKey="actual_depth_m" name="Actual (+7d)" stroke="#15803d" dot={false} strokeWidth={2} />
                      <Line type="monotone" dataKey="predicted_depth_m" name="LSTM (+7d)" stroke="#0369a1" dot={false} strokeWidth={2} />
                      <Line type="monotone" dataKey="persistence_depth_m" name="Persistence baseline" stroke="#94a3b8" dot={false} strokeDasharray="4 4" />
                    </LineChart>
                  </ResponsiveContainer>
                </div>
              ) : (
                <div className="empty">No held-out test comparison samples stored for this station.</div>
              )}
            </div>

            <div className="card">
              <div className="card-head">
                <h2>LSTM vs Persistence Baseline (Test Metrics)</h2>
                <ProvenanceTag type={metricsData?.provenance || 'measured'} />
              </div>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Horizon</th>
                      <th className="num">LSTM MAE (m)</th>
                      <th className="num">LSTM RMSE (m)</th>
                      <th className="num">LSTM R²</th>
                      <th className="num">Baseline RMSE</th>
                      <th className="num">Skill</th>
                    </tr>
                  </thead>
                  <tbody>
                    {Object.entries(metricsData?.metrics || {}).map(([hz, v]) => (
                      <tr key={hz}>
                        <td><b>{hz}</b></td>
                        <td className="num">{fmt(v.lstm?.mae, 3)}</td>
                        <td className="num">{fmt(v.lstm?.rmse, 3)}</td>
                        <td className="num">{fmt(v.lstm?.r2, 3)}</td>
                        <td className="num muted">{fmt(v.persistence?.rmse, 3)}</td>
                        <td className="num">{fmt(v.lstm?.skill_vs_persistence, 3)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <p className="muted" style={{ marginTop: 6 }}>
                Architecture: {metricsData?.architecture?.num_layers}-layer LSTM (hidden={metricsData?.architecture?.hidden_size}, dropout={metricsData?.architecture?.dropout}), {metricsData?.n_train_sequences} train / {metricsData?.n_val_sequences} val / {metricsData?.n_test_sequences} test sequences.
              </p>
            </div>
          </div>

          <div className="card">
            <div className="card-head">
              <h2>Rainwater Harvesting &amp; Recharge Integration</h2>
              <span className={`badge ${ALERT_BADGE_CLS[pred.decline_alert] || 'Moderate'}`}>{pred.rainwater_context?.stress_level}</span>
            </div>
            <p style={{ marginTop: 0 }}>{pred.rainwater_context?.recommendation}</p>
            <p className="muted">{pred.rainwater_context?.calculator_note}</p>
            {pred.rainwater_context?.linked_interventions?.length > 0 ? (
              <div className="row" style={{ flexWrap: 'wrap', gap: 8, marginBottom: 10 }}>
                <span className="muted">Linked interventions:</span>
                {pred.rainwater_context.linked_interventions.map((iv) => (
                  <span key={iv.id} className="chip">#{iv.id} {iv.title} ({iv.status})</span>
                ))}
              </div>
            ) : (
              <p className="muted">No rainwater interventions currently linked to {pred.station_id}.</p>
            )}
            {onOpenRainwater && (
              <button type="button" className="primary" onClick={onOpenRainwater}>
                Open Formula-Based Rainwater Harvesting Planner
              </button>
            )}
          </div>
        </>
      )}
    </div>
  )
}
