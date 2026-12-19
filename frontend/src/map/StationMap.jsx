import React, { useEffect, useRef, useState } from 'react'
import L from 'leaflet'
import 'leaflet.markercluster'
import { RISK_COLORS, RISK_ORDER } from '../api.js'

const SUIT_COLORS = {
  High: '#15803d',
  Medium: '#0369a1',
  Low: '#b45309',
  'Not recommended': '#b91c1c',
}

// Stations with TRUE coordinates only, coloured by risk and clustered (worst risk wins). Layer toggles: risk,
// rainfall (30 d), soil. When optional `rainwaterLayers` is supplied, adds toggleable RWH GeoJSON layers with
// provenance legends and honest Unavailable states. Stations without coordinates are never placed.
export default function StationMap({ data, onSelect, rainwaterLayers = null, nearbyCenter = null }) {
  const el = useRef(null), map = useRef(null), layers = useRef({})
  const [show, setShow] = useState({ risk: true, rainfall: false, soil: false })
  const [rwShow, setRwShow] = useState({
    dwlr_stations: true,
    rainfall_distribution: false,
    candidate_locations: true,
    recommended_structures: false,
    suitability_levels: true,
    interventions: true,
  })
  const pts = (data || []).filter((d) => d.has_coords)
  const rwMap = rainwaterLayers?.layers || null
  const rwAnyPoints = rwMap
    ? Object.values(rwMap).some((ly) => Array.isArray(ly?.features) && ly.features.length > 0)
    : false
  const hasAnyMapFeature = pts.length > 0 || rwAnyPoints || (nearbyCenter?.lat != null && nearbyCenter?.lon != null)

  useEffect(() => {
    if (!hasAnyMapFeature || !el.current) return
    if (!map.current) {
      map.current = L.map(el.current, { preferCanvas: true }).setView([21.1, 79.0], 6)
      L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
        attribution: '© OpenStreetMap', maxZoom: 18,
      }).addTo(map.current)      // tiles need network; markers still render offline
    }
    Object.values(layers.current).forEach((l) => map.current.removeLayer(l))
    layers.current = {}

    const boundsPts = []
    if (!rwMap) {
      if (show.risk && pts.length) {
        const worst = ['Insufficient data', 'Low', 'Moderate', 'High', 'Critical']
        const cl = L.markerClusterGroup({
          iconCreateFunction: (c) => {
            const w = c.getAllChildMarkers().reduce((m, k) => Math.max(m, worst.indexOf(k.options.risk)), 0)
            return L.divIcon({ html: `<div style="background:${RISK_COLORS[worst[w]] || '#64748b'};color:#fff;border-radius:50%;width:32px;height:32px;line-height:32px;text-align:center;font:600 12px system-ui">${c.getChildCount()}</div>`, className: '' })
          },
        })
        pts.forEach((d) => {
          boundsPts.push([d.lat, d.lon])
          const m = L.circleMarker([d.lat, d.lon], { radius: 8, color: '#fff', weight: 1, fillOpacity: 0.9, fillColor: RISK_COLORS[d.risk] || '#64748b', risk: d.risk })
          m.bindTooltip(`${d.station_id} · ${d.risk} · ${d.open_alerts} open alert(s)`)
          m.on('click', () => onSelect && onSelect(d.station_id))
          cl.addLayer(m)
        })
        layers.current.risk = cl.addTo(map.current)
      }
      if (show.rainfall && pts.length) {
        const g = L.layerGroup(pts.filter((d) => d.rain_30d != null).map((d) => {
          boundsPts.push([d.lat, d.lon])
          return L.circle([d.lat, d.lon], { radius: 500 + 20 * d.rain_30d, color: '#0369a1', weight: 0, fillOpacity: 0.25 })
            .bindTooltip(`${d.station_id}: ${Number(d.rain_30d).toFixed(0)} mm / 30 d`)
        }))
        layers.current.rainfall = g.addTo(map.current)
      }
    } else {
      const addGeo = (key, styleFn, tooltipFn) => {
        const ly = rwMap[key]
        if (!rwShow[key] || !ly?.available || !ly.features?.length) return
        const grp = L.layerGroup(ly.features.map((ft) => {
          const [lon, lat] = ft.geometry.coordinates
          boundsPts.push([lat, lon])
          const marker = L.circleMarker([lat, lon], styleFn(ft.properties))
          marker.bindTooltip(tooltipFn(ft.properties))
          if (ft.properties.station_id && onSelect) {
            marker.on('click', () => onSelect(ft.properties.station_id))
          }
          return marker
        }))
        layers.current[key] = grp.addTo(map.current)
      }

      addGeo(
        'dwlr_stations',
        (p) => ({ radius: 7, color: '#fff', weight: 1, fillOpacity: 0.9, fillColor: RISK_COLORS[p.risk] || '#0369a1' }),
        (p) => `${p.station_id} · ${p.risk || 'Monitoring'} (${p.provenance})`,
      )
      addGeo(
        'rainfall_distribution',
        (p) => ({ radius: 14, color: '#0369a1', weight: 1, fillOpacity: 0.22, fillColor: '#38bdf8' }),
        (p) => `${p.station_id}: ${Number(p.total_rainfall_mm || 0).toFixed(1)} mm (${p.provenance})`,
      )
      addGeo(
        'candidate_locations',
        () => ({ radius: 8, color: '#0f172a', weight: 2, fillOpacity: 0.85, fillColor: '#0284c7' }),
        (p) => `${p.location_name} · Roof ${p.roof_area_m2} m² · ${p.validation_note}`,
      )
      addGeo(
        'recommended_structures',
        (p) => ({ radius: 6, color: '#ffffff', weight: 1.5, fillOpacity: 0.9, fillColor: SUIT_COLORS[p.suitability] || '#64748b' }),
        (p) => `${p.label || p.structure} (${p.suitability}) · ${p.validation_note}`,
      )
      addGeo(
        'suitability_levels',
        (p) => ({ radius: 10, color: SUIT_COLORS[p.suitability] || '#64748b', weight: 2, fillOpacity: 0.35, fillColor: SUIT_COLORS[p.suitability] || '#64748b' }),
        (p) => `${p.location_name} · Top: ${p.top_structure} (${p.suitability}) · ${p.validation_note}`,
      )
      addGeo(
        'interventions',
        () => ({ radius: 8, color: '#14532d', weight: 2, fillOpacity: 0.95, fillColor: '#22c55e' }),
        (p) => `${p.title} (${p.structure_type}) · status: ${p.status} (${p.provenance})`,
      )

      if (nearbyCenter?.lat != null && nearbyCenter?.lon != null) {
        const radM = Number(nearbyCenter.radiusKm || 25) * 1000
        boundsPts.push([nearbyCenter.lat, nearbyCenter.lon])
        const cLayer = L.circle([nearbyCenter.lat, nearbyCenter.lon], {
          radius: radM, color: '#0369a1', weight: 1.5, dashArray: '4 4', fillOpacity: 0.05,
        }).bindTooltip(`Search radius: ${nearbyCenter.radiusKm || 25} km`)
        layers.current.nearbyCircle = cLayer.addTo(map.current)
      }
    }

    if (boundsPts.length && !map.current._fitted) {
      map.current.fitBounds(L.latLngBounds(boundsPts).pad(0.2))
      map.current._fitted = true
    }
  }, [data, show, rainwaterLayers, rwShow, nearbyCenter, hasAnyMapFeature])

  if (!hasAnyMapFeature) return null

  if (rwMap) {
    const rwKeys = [
      ['dwlr_stations', 'DWLR stations'],
      ['rainfall_distribution', 'Rainfall'],
      ['candidate_locations', 'Candidate sites'],
      ['recommended_structures', 'Structures'],
      ['suitability_levels', 'Suitability'],
      ['interventions', 'Interventions'],
    ]
    return (
      <div>
        <div className="row" style={{ marginBottom: 6, fontSize: 13, flexWrap: 'wrap', gap: 10 }}>
          {rwKeys.map(([k, label]) => {
            const ly = rwMap[k]
            const avail = Boolean(ly?.available)
            return (
              <label key={k} title={avail ? `${ly.source} (${ly.provenance})` : (ly?.reason || 'Unavailable')}>
                <input
                  type="checkbox"
                  disabled={!avail}
                  checked={avail && Boolean(rwShow[k])}
                  onChange={(e) => setRwShow({ ...rwShow, [k]: e.target.checked })}
                />{' '}
                {label}{' '}
                <span className="chip">{avail ? `${ly.count} · ${ly.provenance}` : 'Unavailable'}</span>
              </label>
            )
          })}
          {rwMap.soil_permeability && (
            <span className="muted" title={rwMap.soil_permeability.reason || ''}>
              Soil: Unavailable (NBSS layer not loaded)
            </span>
          )}
        </div>
        <div id="map" ref={el} role="region" aria-label="Rainwater harvesting GIS map" />
        <div className="row muted" style={{ marginTop: 6, fontSize: 12, flexWrap: 'wrap', gap: 8 }}>
          <span>{rainwaterLayers.disclaimer}</span>
          {Object.entries(SUIT_COLORS).map(([lbl, col]) => (
            <span key={lbl} className="chip" style={{ borderColor: col }}>{lbl}</span>
          ))}
        </div>
      </div>
    )
  }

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
