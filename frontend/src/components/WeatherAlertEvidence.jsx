import React from 'react'

// Evidence payload + data category for weather alerts (small; kept out of the lazy weather chunk).
export function WeatherAlertEvidence({ alert }) {
  let p = null
  try { p = JSON.parse(alert.message || '{}').params } catch { p = null }
  if (!p || !String(alert.alert_type).startsWith('weather_')) return null
  const skip = new Set(['station_id', 'severity'])
  return (
    <div className="muted" style={{ fontSize: 12 }}>
      <span className="chip cat-observed">observed (IMD gridded)</span> <span className="chip">proxy</span>{' '}
      {Object.entries(p).filter(([k]) => !skip.has(k) && k !== 'proxy').map(([k, v]) => `${k.replaceAll('_', ' ')}: ${Array.isArray(v) ? v.join(' / ') : v}`).join(' · ')}
    </div>
  )
}
