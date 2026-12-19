// Pure helper functions for Rainwater Harvesting UI validation, permissions, and formatting.

export const PROVENANCE_LABELS = {
  measured: { label: 'Measured', desc: 'Direct field/sensor observation' },
  reference: { label: 'Reference', desc: 'Published BIS / CGWB benchmark' },
  estimated: { label: 'Estimated', desc: 'Computed formula + explicit assumptions' },
  simulated: { label: 'Simulated', desc: 'Synthetic scenario data' },
  unavailable: { label: 'Unavailable', desc: 'Underlying data not loaded' },
}

export function hasPermission(me, perm) {
  if (!me) return false
  if (me.role === 'ADMIN') return true
  if (Array.isArray(me.permissions)) return me.permissions.includes(perm)
  return false
}

export function parseMonthlyList(raw) {
  if (!raw || !String(raw).trim()) return { values: null, error: null }
  const parts = String(raw).split(',').map((s) => s.trim()).filter((s) => s.length > 0)
  if (parts.length !== 12) {
    return { values: null, error: `Expected 12 comma-separated monthly values (Jan–Dec), found ${parts.length}.` }
  }
  const nums = parts.map(Number)
  if (nums.some((n) => !Number.isFinite(n) || n < 0)) {
    return { values: null, error: 'All 12 monthly rainfall values must be finite numbers >= 0.' }
  }
  return { values: nums, error: null }
}

export function validateCalculatorInputs(form) {
  const errors = {}
  const rain = Number(form.annual_rainfall_mm)
  const area = Number(form.roof_area_m2)
  if (form.annual_rainfall_mm === '' || !Number.isFinite(rain) || rain < 0) {
    errors.annual_rainfall_mm = 'Rainfall (mm/yr) must be a finite number >= 0.'
  }
  if (form.roof_area_m2 === '' || !Number.isFinite(area) || area <= 0) {
    errors.roof_area_m2 = 'Roof area (m2) must be a finite number > 0.'
  }
  if (form.runoff_coefficient !== '' && form.runoff_coefficient != null) {
    const c = Number(form.runoff_coefficient)
    if (!Number.isFinite(c) || c <= 0 || c > 1) {
      errors.runoff_coefficient = 'Runoff coefficient C must satisfy 0 < C <= 1.'
    }
  }
  if (form.first_flush_loss_fraction !== '' && form.first_flush_loss_fraction != null) {
    const l = Number(form.first_flush_loss_fraction)
    if (!Number.isFinite(l) || l < 0 || l >= 1) {
      errors.first_flush_loss_fraction = 'Loss fraction must satisfy 0 <= loss < 1.'
    }
  }
  const hasLat = form.lat !== '' && form.lat != null
  const hasLon = form.lon !== '' && form.lon != null
  if (hasLat !== hasLon) {
    errors.coords = 'Provide both Latitude and Longitude together, or leave both blank.'
  } else if (hasLat) {
    const la = Number(form.lat), lo = Number(form.lon)
    if (!Number.isFinite(la) || la < -90 || la > 90 || !Number.isFinite(lo) || lo < -180 || lo > 180) {
      errors.coords = 'Coordinates out of valid WGS84 range (lat -90..90, lon -180..180).'
    }
  }
  const mRes = parseMonthlyList(form.monthly_rainfall_text)
  if (mRes.error) errors.monthly_rainfall_text = mRes.error
  return errors
}

export function suitabilityBadgeClass(suitability) {
  if (suitability === 'High') return 'Low'        // green ok token in NeerSetu badges
  if (suitability === 'Medium') return 'Moderate' // amber/info
  if (suitability === 'Low') return 'High'        // orange warning
  return 'Critical'                               // Not recommended -> red
}
