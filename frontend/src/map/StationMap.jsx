import React, { useEffect, useRef, useState } from 'react'
import L from 'leaflet'
import 'leaflet.markercluster'
import { RISK_COLORS, RISK_ORDER } from '../api.js'

// Stations with TRUE coordinates only, coloured by risk and clustered (worst risk wins). Layer toggles: risk,
// rainfall (30 d), soil. Stations without coordinates are never placed; the caller lists them instead.
export default function StationMap({ data, onSelect }) {
  const el = useRef(null), map = useRef(null), layers = useRef({})
  const [show, setShow] = useState({ risk: true, rainfall: false, soil: false })
  const pts = (data || []).filter((d) => d.has_coords)

  useEffect(() => {
    if (!pts.length) return
    if (!map.current) {
      map.current = L.map(el.current, { preferCanvas: true }).setView([21.1, 79.0], 6)
      L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
        attribution: '© OpenStreetMap', maxZoom: 18,
      }).addTo(map.current)      // tiles need network; markers still render offline
    }
    Object.values(layers.current).forEach((l) => map.current.removeLayer(l))
    layers.current = {}
    if (show.risk) {
      const worst = ['Insufficient data', 'Low', 'Moderate', 'High', 'Critical']
      const cl = L.markerClusterGroup({
        iconCreateFunction: (c) => {
          const w = c.getAllChildMarkers().reduce((m, k) => Math.max(m, worst.indexOf(k.options.risk)), 0)
          return L.divIcon({ html: `<div style="background:${RISK_COLORS[worst[w]] || '#64748b'};color:#fff;border-radius:50%;width:32px;height:32px;line-height:32px;text-align:center;font:600 12px system-ui">${c.getChildCount()}</div>`, className: '' })
        },
      })
      pts.forEach((d) => {
        const m = L.circleMarker([d.lat, d.lon], { radius: 8, color: '#fff', weight: 1, fillOpacity: 0.9, fillColor: RISK_COLORS[d.risk] || '#64748b', risk: d.risk })
        m.bindTooltip(`${d.station_id} · ${d.risk} · ${d.open_alerts} open alert(s)`)
        m.on('click', () => onSelect && onSelect(d.station_id))
        cl.addLayer(m)
      })
      layers.current.risk = cl.addTo(map.current)
    }
    if (show.rainfall) {
      const g = L.layerGroup(pts.filter((d) => d.rain_30d != null).map((d) =>
        L.circle([d.lat, d.lon], { radius: 500 + 20 * d.rain_30d, color: '#0369a1', weight: 0, fillOpacity: 0.25 })
          .bindTooltip(`${d.station_id}: ${Number(d.rain_30d).toFixed(0)} mm / 30 d`)))
      layers.current.rainfall = g.addTo(map.current)
    }
    if (!map.current._fitted) { map.current.fitBounds(L.latLngBounds(pts.map((d) => [d.lat, d.lon])).pad(0.2)); map.current._fitted = true }
  }, [data, show])

  if (!pts.length) return null
  return (
    <div>
      <div className="row" style={{ marginBottom: 6, fontSize: 13 }}>
        {['risk', 'rainfall', 'soil'].map((k) => (
          <label key={k}><input type="checkbox" checked={show[k]} onChange={(e) => setShow({ ...show, [k]: e.target.checked })} /> {k}</label>
        ))}
        {show.soil && <span className="muted">soil layer: no soil data loaded (NBSS layer not available)</span>}
        <span className="sp" style={{ flex: 1 }} />
        {RISK_ORDER.map((k) => <span key={k} className={`badge ${k === 'Insufficient data' ? 'Insufficient' : k}`}>{k}</span>)}
      </div>
      <div id="map" ref={el} role="region" aria-label="Station risk map" />
    </div>
  )
}
