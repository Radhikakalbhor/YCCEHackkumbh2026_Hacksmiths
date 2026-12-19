import assert from 'node:assert/strict'
import test from 'node:test'
import {
  hasPermission,
  parseMonthlyList,
  suitabilityBadgeClass,
  validateCalculatorInputs,
} from './rainwaterUtils.js'

test('rainwater client validation rejects invalid rainfall, area, coeff and unpaired coords', () => {
  assert.deepEqual(
    validateCalculatorInputs({ annual_rainfall_mm: '900', roof_area_m2: '100', runoff_coefficient: '', first_flush_loss_fraction: '0.1', lat: '', lon: '', monthly_rainfall_text: '' }),
    {},
  )
  const badRain = validateCalculatorInputs({ annual_rainfall_mm: '-5', roof_area_m2: '100' })
  assert.ok(badRain.annual_rainfall_mm)

  const badArea = validateCalculatorInputs({ annual_rainfall_mm: '800', roof_area_m2: '0' })
  assert.ok(badArea.roof_area_m2)

  const badCoeff = validateCalculatorInputs({ annual_rainfall_mm: '800', roof_area_m2: '100', runoff_coefficient: '1.5' })
  assert.ok(badCoeff.runoff_coefficient)

  const unpaired = validateCalculatorInputs({ annual_rainfall_mm: '800', roof_area_m2: '100', lat: '21.14', lon: '' })
  assert.ok(unpaired.coords)
})

test('parseMonthlyList enforces exactly 12 non-negative finite numbers', () => {
  assert.equal(parseMonthlyList('').values, null)
  assert.ok(parseMonthlyList('10,20,30').error)
  assert.ok(parseMonthlyList('10,20,30,40,50,60,70,80,90,100,-1,12').error)
  const ok = parseMonthlyList('10,12,15,20,35,180,290,260,140,25,8,5')
  assert.equal(ok.error, null)
  assert.equal(ok.values.length, 12)
})

test('role permission helper and suitability badge classes', () => {
  assert.equal(hasPermission({ role: 'POLICYMAKER', permissions: ['view_rainwater'] }, 'calculate_rainwater'), false)
  assert.equal(hasPermission({ role: 'WATER_MANAGER', permissions: ['calculate_rainwater'] }, 'calculate_rainwater'), true)
  assert.equal(hasPermission({ role: 'ADMIN', permissions: [] }, 'calculate_rainwater'), true)
  assert.equal(suitabilityBadgeClass('High'), 'Low')
  assert.equal(suitabilityBadgeClass('Not recommended'), 'Critical')
})
