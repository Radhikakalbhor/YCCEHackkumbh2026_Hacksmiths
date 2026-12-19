import React, { useEffect, useRef, useState } from 'react'
import { api } from '../api.js'
import StationBrowser, { SummaryStrip } from '../components/StationBrowser.jsx'
import StationDetail from '../components/StationDetail.jsx'
import { AlertsTable } from '../components/Panels.jsx'
import CrisisResponsePanel from '../components/CrisisResponsePanel.jsx'
import QcValidationPanel from '../components/QcValidationPanel.jsx'
import RechargeExtractionPanel from '../components/RechargeExtractionPanel.jsx'
import { WeatherAnalytics, WeatherSummaryCard } from '../components/WeatherLazy.jsx'

// Risk overview, alert counts, intervention outcomes, PDF briefs.
export default function Policymaker({ me, lang }) {
  const [counts, setCounts] = useState([]), [outcomes, setOutcomes] = useState([]), [sel, setSel] = useState(null)
  const detailRef = useRef(null)
  const openStation = (id) => {
    setSel(id)
    if (id) requestAnimationFrame(() => detailRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' }))
  }
  useEffect(() => {
    api('/alerts/counts').then(setCounts).catch(() => {})
    api('/tickets').then(setOutcomes).catch(() => {})
  }, [])
  const byType = counts.filter((r) => r.status === 'OPEN').reduce((m, r) => { const k = `${r.alert_type}|${r.severity}`; m[k] = (m[k] || 0) + r.n; return m }, {})
  const done = outcomes.filter((t) => t.notes?.outcome)
  return (
    <>
      <SummaryStrip />
      <CrisisResponsePanel me={me} lang={lang} onSelectStation={openStation} />
      <QcValidationPanel onSelectStation={openStation} selectedStation={sel} />
      <RechargeExtractionPanel onSelectStation={openStation} />
      <WeatherSummaryCard />
      <div className="grid-even">
        <StationBrowser title="Risk overview" onSelect={setSel} selected={sel} />
        <div style={{ display: 'grid', gap: 16, alignContent: 'start' }}>
          <div className="card"><h2>Open alerts by trigger</h2>
            {Object.keys(byType).length === 0 ? <div className="empty">No open alerts.</div> :
              <table><thead><tr><th>trigger</th><th>severity</th><th className="num">open</th></tr></thead>
                <tbody>{Object.entries(byType).sort((a, b) => b[1] - a[1]).map(([k, n]) => { const [t, s] = k.split('|'); return <tr key={k}><td><span className="chip">{t}</span></td><td><span className={`badge ${s}`}>{s}</span></td><td className="num">{n.toLocaleString()}</td></tr> })}</tbody></table>}
            <p className="muted">District/block breakdown needs station metadata; stations without it are counted under "unassigned".</p>
          </div>
          <div ref={detailRef} style={{ scrollMarginTop: 16 }}>
            <StationDetail stationId={sel} csv={false} />
          </div>
        </div>
      </div>
      <div className="card"><h2>Intervention outcomes (data-driven)</h2>
        {done.length === 0 ? <div className="empty">No closed interventions yet: outcomes appear after an officer report and ≥14 days of post-intervention data.</div> :
          <div className="table-wrap"><table><thead><tr><th>ticket</th><th>station</th><th>intervention</th><th>verdict</th><th>slope before → after (cm/day)</th></tr></thead>
            <tbody>{done.map((t) => (
              <tr key={t.id}><td>{t.id}</td><td className="mono">{t.station_id}</td><td>{t.notes.implementation?.intervention}</td>
                <td>{t.notes.outcome.verdict}</td><td className="num">{t.notes.outcome.pre_slope_cm_per_day} → {t.notes.outcome.post_slope_cm_per_day}</td></tr>))}</tbody></table></div>}
      </div>
      <WeatherAnalytics />
      <div className="card"><h2>Alerts</h2><AlertsTable lang={lang} onSelect={setSel} /></div>
    </>
  )
}
