"""Strict Pydantic v2 request/response schemas for Rainwater Harvesting APIs."""
from __future__ import annotations

import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ProvenanceType = Literal["measured", "reference", "estimated", "simulated"]
InterventionStatus = Literal["planned", "approved", "in_progress", "completed", "monitoring", "cancelled"]
CostKind = Literal["estimated", "actual"]


def _check_finite(v: float | None, name: str) -> float | None:
    if v is None:
        return None
    if not math.isfinite(v):
        raise ValueError(f"{name} must be finite (NaN/Inf rejected)")
    return v


class CalculateRequest(BaseModel):
    """Stateless rainwater calculation & structure screening request (explicit units)."""

    model_config = ConfigDict(extra="forbid")

    annual_rainfall_mm: float = Field(..., ge=0.0, le=15000.0, description="Annual rainfall depth (mm/year)")
    roof_area_m2: float = Field(..., gt=0.0, le=1_000_000.0, description="Catchment roof area (m2)")
    roof_type: str = Field(default="rcc_concrete", min_length=1, max_length=64)
    runoff_coefficient: float | None = Field(default=None, gt=0.0, le=1.0, description="Runoff coefficient C in (0, 1]")
    rainfall_provenance: ProvenanceType = "estimated"
    area_provenance: ProvenanceType = "measured"
    first_flush_loss_fraction: float | None = Field(default=None, ge=0.0, lt=1.0)
    monthly_rainfall_mm: list[float] | None = Field(default=None, min_length=12, max_length=12)
    household_population: float | None = Field(default=None, gt=0.0, le=100_000.0)
    per_capita_demand_lpcd: float | None = Field(default=None, gt=0.0, le=2000.0, description="Litres per capita per day")
    dry_period_days: float | None = Field(default=None, gt=0.0, le=366.0)
    storage_fraction_override: float | None = Field(default=None, ge=0.0, le=1.0)
    recharge_fraction_override: float | None = Field(default=None, ge=0.0, le=1.0)
    recharge_capture_efficiency: float | None = Field(default=None, ge=0.0, le=1.0)
    enable_storage: bool = True
    enable_recharge: bool = True

    # Optional site context for screening recommendations
    soil_type: str | None = Field(default=None, max_length=64)
    soil_infiltration_mm_per_hr: float | None = Field(default=None, ge=0.0, le=1000.0)
    slope_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    geology_aquifer: str | None = Field(default=None, max_length=64)
    open_land_area_m2: float | None = Field(default=None, ge=0.0, le=10_000_000.0)
    groundwater_depth_m_bgl: float | None = Field(default=None, ge=0.0, le=500.0)
    water_quality: str | None = Field(default=None, max_length=64)
    channel_width_m: float | None = Field(default=None, ge=1.0, le=100.0)
    catchment_area_ha: float | None = Field(default=None, ge=0.5, le=50000.0)
    include_recommendations: bool = True

    @field_validator(
        "annual_rainfall_mm", "roof_area_m2", "runoff_coefficient", "first_flush_loss_fraction",
        "household_population", "per_capita_demand_lpcd", "dry_period_days",
        "storage_fraction_override", "recharge_fraction_override", "recharge_capture_efficiency",
        "soil_infiltration_mm_per_hr", "slope_pct", "open_land_area_m2", "groundwater_depth_m_bgl",
        "channel_width_m", "catchment_area_ha",
    )
    @classmethod
    def _finite_scalar(cls, v, info):
        return _check_finite(v, info.field_name)

    @field_validator("monthly_rainfall_mm")
    @classmethod
    def _finite_monthly(cls, v):
        if v is None:
            return None
        for idx, x in enumerate(v, start=1):
            if not math.isfinite(x) or x < 0.0:
                raise ValueError(f"monthly_rainfall_mm[{idx}] must be finite and >= 0")
        return v


class AssessmentCreate(CalculateRequest):
    """Persisted rainwater assessment including geographic context (explicit GPS optional)."""

    state: str = Field(..., min_length=1, max_length=120)
    district: str = Field(..., min_length=1, max_length=120)
    location_name: str | None = Field(default=None, max_length=200)
    lat: float | None = Field(default=None, ge=-90.0, le=90.0, description="Latitude (WGS84 decimal degrees)")
    lon: float | None = Field(default=None, ge=-180.0, le=180.0, description="Longitude (WGS84 decimal degrees)")

    @field_validator("state", "district")
    @classmethod
    def _non_blank(cls, v: str, info):
        s = v.strip()
        if not s:
            raise ValueError(f"{info.field_name} must not be blank")
        return s

    @field_validator("lat", "lon")
    @classmethod
    def _finite_coord(cls, v, info):
        return _check_finite(v, info.field_name)

    @model_validator(mode="after")
    def _pair_coords(self):
        if (self.lat is None) != (self.lon is None):
            raise ValueError("lat and lon must both be provided together or both omitted (coordinates are never guessed)")
        return self


class InterventionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    assessment_id: int | None = Field(default=None, ge=1)
    recommendation_id: int | None = Field(default=None, ge=1)
    structure_type: str = Field(..., min_length=1, max_length=64)
    title: str = Field(..., min_length=1, max_length=200)
    state: str | None = Field(default=None, max_length=120)
    district: str | None = Field(default=None, max_length=120)
    lat: float | None = Field(default=None, ge=-90.0, le=90.0)
    lon: float | None = Field(default=None, ge=-180.0, le=180.0)
    install_date: str | None = Field(default=None, max_length=40)
    status: InterventionStatus = "planned"
    estimated_cost_inr: float | None = Field(default=None, ge=0.0)
    search_radius_km: float = Field(default=25.0, gt=0.0, le=250.0)

    @field_validator("lat", "lon", "estimated_cost_inr", "search_radius_km")
    @classmethod
    def _finite_vals(cls, v, info):
        return _check_finite(v, info.field_name)

    @model_validator(mode="after")
    def _pair_coords(self):
        if (self.lat is None) != (self.lon is None):
            raise ValueError("lat and lon must both be provided together or both omitted")
        return self


class InterventionUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=200)
    install_date: str | None = Field(default=None, max_length=40)
    status: InterventionStatus | None = None
    estimated_cost_inr: float | None = Field(default=None, ge=0.0)
    lat: float | None = Field(default=None, ge=-90.0, le=90.0)
    lon: float | None = Field(default=None, ge=-180.0, le=180.0)

    @field_validator("lat", "lon", "estimated_cost_inr")
    @classmethod
    def _finite_vals(cls, v, info):
        return _check_finite(v, info.field_name)

    @model_validator(mode="after")
    def _pair_coords(self):
        if (self.lat is None) != (self.lon is None):
            raise ValueError("lat and lon must both be provided together or both omitted")
        return self


class ProgressCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    milestone_status: InterventionStatus = "in_progress"
    pct_complete: float = Field(..., ge=0.0, le=100.0)
    notes: str | None = Field(default=None, max_length=2000)
    lat: float | None = Field(default=None, ge=-90.0, le=90.0)
    lon: float | None = Field(default=None, ge=-180.0, le=180.0)

    @field_validator("pct_complete", "lat", "lon")
    @classmethod
    def _finite_vals(cls, v, info):
        return _check_finite(v, info.field_name)

    @model_validator(mode="after")
    def _pair_coords(self):
        if (self.lat is None) != (self.lon is None):
            raise ValueError("lat and lon must both be provided together or both omitted")
        return self


class CostCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cost_kind: CostKind
    amount_inr: float = Field(..., gt=0.0, le=1_000_000_000.0)
    category: str | None = Field(default="civil_work", max_length=64)
    source_or_reference: str | None = Field(default=None, max_length=300)
    notes: str | None = Field(default=None, max_length=1000)

    @field_validator("amount_inr")
    @classmethod
    def _finite_amt(cls, v):
        return _check_finite(v, "amount_inr")


class ObservationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    observed_at: str | None = Field(default=None, max_length=40)
    water_level_m_bgl: float | None = Field(default=None, ge=0.0, le=500.0)
    storage_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    functional_status: Literal["operational", "partially_operational", "silted_needs_maintenance", "dry", "damaged"]
    water_quality_note: str | None = Field(default=None, max_length=500)
    notes: str | None = Field(default=None, max_length=2000)
    provenance: ProvenanceType = "measured"

    @field_validator("water_level_m_bgl", "storage_pct")
    @classmethod
    def _finite_obs(cls, v, info):
        return _check_finite(v, info.field_name)
