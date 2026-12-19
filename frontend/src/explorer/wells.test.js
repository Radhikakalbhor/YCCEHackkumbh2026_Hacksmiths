import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { boundsOf, sourceOf, splitWells, toGeoJSON } from './wells.js'

test('wells without valid coordinates are excluded, not defaulted', () => {
  const st = [
    { station_id: 'a', lat: 21.1, lon: 79.0, risk: 'High', qc_flags: 2 },
    { station_id: 'b', lat: null, lon: null, risk: 'Low' },
    { station_id: 'c', lat: 21.2, lon: undefined, risk: 'Low' },
    { station_id: 'd', lat: '', lon: '', risk: 'Low' },
    { station_id: 'e', lat: 95, lon: 79, risk: 'Low' },
    { station_id: 'f', lat: 'NaN', lon: 79, risk: 'Low' },
    { station_id: 'g', lat: '20.5', lon: '78.5', risk: 'Critical', qc_flags: 0 },
  ]
  const { plotted, missing } = splitWells(st)
  assert.deepEqual(plotted.map((w) => w.station_id), ['a', 'g'])
  assert.deepEqual(missing.map((w) => w.station_id), ['b', 'c', 'd', 'e', 'f'])
  assert.ok(plotted.every((w) => w.lat !== 0 && w.lon !== 0))
  const gj = toGeoJSON(plotted)
  assert.deepEqual(gj.features[0].geometry.coordinates, [79.0, 21.1])
  assert.equal(gj.features[0].properties.qc, 1)
  assert.deepEqual(boundsOf(plotted), [[78.5, 20.5], [79.0, 21.1]])
  assert.equal(boundsOf([]), null)
  assert.deepEqual(splitWells(st, new Set(['Critical'])).plotted.map((w) => w.station_id), ['g'])
})

test('all 10 severity filter combinations work accurately across all 5 categories', () => {
  const sample = [
    { station_id: 'c1', lat: 20.1, lon: 77.1, risk: 'Critical', qc_flags: 1 },
    { station_id: 'h1', lat: 20.2, lon: 77.2, risk: 'High', qc_flags: 0 },
    { station_id: 'm1', lat: 20.3, lon: 77.3, risk: 'Moderate', qc_flags: 0 },
    { station_id: 'l1', lat: 20.4, lon: 77.4, risk: 'Low', qc_flags: 0 },
    { station_id: 'i1', lat: 20.5, lon: 77.5, risk: null, qc_flags: 0 },
    { station_id: 'i2', lat: 20.6, lon: 77.6, risk: 'Insufficient data', qc_flags: 0 },
  ]

  const cases = [
    [['Critical'], ['c1']],
    [['High'], ['h1']],
    [['Moderate'], ['m1']],
    [['Low'], ['l1']],
    [['Insufficient data'], ['i1', 'i2']],
    [['Critical', 'High'], ['c1', 'h1']],
    [['High', 'Moderate'], ['h1', 'm1']],
    [['Critical', 'High', 'Moderate'], ['c1', 'h1', 'm1']],
    [['Critical', 'High', 'Moderate', 'Low', 'Insufficient data'], ['c1', 'h1', 'm1', 'l1', 'i1', 'i2']],
    [[], []],
  ]

  for (const [enabled, expectedIds] of cases) {
    const { plotted } = splitWells(sample, new Set(enabled))
    assert.deepEqual(plotted.map((w) => w.station_id), expectedIds)
    const gj = toGeoJSON(plotted)
    assert.equal(gj.features.length, expectedIds.length)
  }
})

test('demo simulated wells remain strictly separated from actual wells', () => {
  const demo = JSON.parse(readFileSync(new URL('./demo/nagpur_demo_wells.json', import.meta.url), 'utf8'))
  assert.ok(demo.length >= 8 && demo.length <= 12)
  assert.ok(demo.every((w) => sourceOf(w) === 'SIMULATED' && w.location_note === 'simulated location'))
  assert.ok(demo.some((w) => w.qc_status === 'SENSOR_SPIKE'))
  assert.ok(demo.some((w) => w.qc_status === 'SENSOR_DRIFT' || w.qc_status === 'SENSOR_FLATLINE'))
  assert.ok(demo.some((w) => w.qc_status === 'GAP'))
  assert.ok(demo.some((w) => w.qc_status === 'TRUE_DEPLETION' && w.risk === 'Critical'))

  const actual = [{ station_id: 'VID_1', lat: 21.12, lon: 79.08, risk: 'Low', qc_flags: 0 }]
  const combined = [...actual, ...demo]

  const onlyActual = splitWells(combined, null, 'ACTUAL')
  assert.deepEqual(onlyActual.plotted.map((w) => w.station_id), ['VID_1'])
  assert.ok(onlyActual.plotted.every((w) => w.source === 'ACTUAL'))

  const onlySim = splitWells(combined, null, 'SIMULATED')
  assert.equal(onlySim.plotted.length, demo.length)
  assert.ok(onlySim.plotted.every((w) => w.source === 'SIMULATED'))

  const all = splitWells(combined, null, 'ALL')
  assert.equal(all.plotted.length, demo.length + 1)
  const gj = toGeoJSON(all.plotted)
  assert.equal(gj.features.find((f) => f.properties.id === 'VID_1').properties.sim, 0)
  assert.equal(gj.features.find((f) => f.properties.id === 'SIM_NGP_10').properties.sim, 1)
})
