// Pure helpers for the 3D explorer (no DOM, no map): tested with `node --test`.
// Coordinates are taken from the API as-is; a well without a valid lat/lon is EXCLUDED, never defaulted.

export const RISK_RANK = { 'Insufficient data': 0, Low: 1, Moderate: 2, High: 3, Critical: 4 }
export const DATA_SOURCES = ['ALL', 'ACTUAL', 'SIMULATED']

export function sourceOf(well) {
  return well?.source === 'SIMULATED' ? 'SIMULATED' : 'ACTUAL'
}

const num = (v) => (v === null || v === undefined || v === '' || typeof v === 'boolean' ? NaN : Number(v))

export function validCoord(lat, lon) {
  const a = num(lat), b = num(lon)
  return Number.isFinite(a) && Number.isFinite(b) && a >= -90 && a <= 90 && b >= -180 && b <= 180
}

export function normRisk(risk) {
  return risk && Object.prototype.hasOwnProperty.call(RISK_RANK, risk) ? risk : 'Insufficient data'
}

// Split stations into plottable wells and wells without coordinates; optional riskFilter (Set) and sourceFilter ('ALL'|'ACTUAL'|'SIMULATED').
export function splitWells(stations, riskFilter, sourceFilter = 'ALL') {
  const plotted = [], missing = []
  for (const s of stations || []) {
    const src = sourceOf(s)
    if (sourceFilter && sourceFilter !== 'ALL' && src !== sourceFilter) continue
    if (!validCoord(s.lat, s.lon)) { missing.push({ ...s, source: src }); continue }
    const risk = normRisk(s.risk)
    if (riskFilter && !riskFilter.has(risk)) continue
    plotted.push({ ...s, source: src, risk, lat: Number(s.lat), lon: Number(s.lon) })
  }
  return { plotted, missing }
}

export function toGeoJSON(wells) {
  return {
    type: 'FeatureCollection',
    features: wells.map((w) => {
      const risk = normRisk(w.risk)
      const src = sourceOf(w)
      return {
        type: 'Feature',
        geometry: { type: 'Point', coordinates: [w.lon, w.lat] },
        properties: {
          id: w.station_id,
          risk,
          rank: RISK_RANK[risk] ?? 0,
          qc: w.qc_flags > 0 ? 1 : 0,
          alerts: w.open_alerts ?? 0,
          source: src,
          sim: src === 'SIMULATED' ? 1 : 0,
        },
      }
    }),
  }
}

export function boundsOf(wells) {
  if (!wells.length) return null
  let w = 180, s = 90, e = -180, n = -90
  for (const p of wells) { w = Math.min(w, p.lon); e = Math.max(e, p.lon); s = Math.min(s, p.lat); n = Math.max(n, p.lat) }
  return [[w, s], [e, n]]
}

// Latest reading with a value from /stations/{id}/series, with its period label. null when there is none.
export function latestReading(series) {
  if (!series) return null
  if (series.resolution === 'seasonal') {
    const rows = (series.seasonal || []).filter((r) => r.value_raw_m != null)
    const r = rows[rows.length - 1]
    return r ? { depth: r.value_raw_m, period: { year: r.year, season: r.season }, label: r.label, reason: r.reason, usable: !!r.usable } : null
  }
  const rows = (series.clean || []).filter((r) => r.value_raw_m != null)
  const r = rows[rows.length - 1]
  return r ? { depth: r.value_raw_m, period: { ts: r.ts }, label: r.label, reason: null, usable: r.value_clean_m != null } : null
}
