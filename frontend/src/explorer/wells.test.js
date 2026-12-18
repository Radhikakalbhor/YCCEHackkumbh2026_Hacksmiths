import { test } from 'node:test'
import assert from 'node:assert/strict'
import { boundsOf, splitWells, toGeoJSON } from './wells.js'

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
