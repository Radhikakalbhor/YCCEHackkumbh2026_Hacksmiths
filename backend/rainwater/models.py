"""SQLAlchemy ORM models and portable DDL for Rainwater Harvesting & Recharge Planner."""
from __future__ import annotations

from sqlalchemy import (
    Boolean,
    Column,
    Float,
    ForeignKey,
    Integer,
    MetaData,
    String,
    Text,
)
from sqlalchemy.orm import DeclarativeBase, relationship


class RainwaterBase(DeclarativeBase):
    metadata = MetaData()


class RainwaterAssessment(RainwaterBase):
    __tablename__ = "rainwater_assessments"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, nullable=True)
    state = Column(String(120), nullable=False)
    district = Column(String(120), nullable=False)
    location_name = Column(String(200), nullable=True)
    lat = Column(Float, nullable=True)
    lon = Column(Float, nullable=True)
    roof_area_m2 = Column(Float, nullable=False)
    roof_type = Column(String(64), nullable=False)
    annual_rainfall_mm = Column(Float, nullable=False)
    rainfall_provenance = Column(String(32), nullable=False, default="estimated")
    runoff_coefficient = Column(Float, nullable=False)
    coefficient_origin = Column(String(32), nullable=False)
    soil_type = Column(String(64), nullable=True)
    soil_infiltration_mm_per_hr = Column(Float, nullable=True)
    slope_pct = Column(Float, nullable=True)
    geology_aquifer = Column(String(64), nullable=True)
    open_land_area_m2 = Column(Float, nullable=True)
    groundwater_depth_m_bgl = Column(Float, nullable=True)
    water_quality = Column(String(64), nullable=True)
    household_population = Column(Float, nullable=True)
    per_capita_demand_lpcd = Column(Float, nullable=True)
    dry_period_days = Column(Float, nullable=True)
    first_flush_loss_fraction = Column(Float, nullable=False, default=0.10)
    monthly_rainfall_json = Column(Text, nullable=True)
    calculation_json = Column(Text, nullable=False)
    created_at = Column(Text, nullable=False)

    recommendations = relationship("RecommendedStructure", back_populates="assessment", cascade="all, delete-orphan")


class RecommendedStructure(RainwaterBase):
    __tablename__ = "rainwater_recommendations"

    id = Column(Integer, primary_key=True, autoincrement=True)
    assessment_id = Column(Integer, ForeignKey("rainwater_assessments.id", ondelete="CASCADE"), nullable=False)
    structure = Column(String(64), nullable=False)
    label = Column(String(160), nullable=False)
    suitability = Column(String(32), nullable=False)
    confidence = Column(Float, nullable=False)
    reasons_json = Column(Text, nullable=False)
    basis_json = Column(Text, nullable=False)
    inputs_used_json = Column(Text, nullable=False)
    inputs_missing_json = Column(Text, nullable=False)
    dimensions_json = Column(Text, nullable=True)
    cost_range_json = Column(Text, nullable=False)
    disclaimer = Column(Text, nullable=False)
    provenance = Column(String(32), nullable=False, default="estimated")

    assessment = relationship("RainwaterAssessment", back_populates="recommendations")


class Intervention(RainwaterBase):
    __tablename__ = "rainwater_interventions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    assessment_id = Column(Integer, ForeignKey("rainwater_assessments.id", ondelete="SET NULL"), nullable=True)
    recommendation_id = Column(Integer, ForeignKey("rainwater_recommendations.id", ondelete="SET NULL"), nullable=True)
    structure_type = Column(String(64), nullable=False)
    title = Column(String(200), nullable=False)
    state = Column(String(120), nullable=True)
    district = Column(String(120), nullable=True)
    lat = Column(Float, nullable=True)
    lon = Column(Float, nullable=True)
    install_date = Column(Text, nullable=True)
    status = Column(String(32), nullable=False, default="planned")
    ticket_id = Column(Integer, nullable=True)
    estimated_cost_inr = Column(Float, nullable=True)
    created_by = Column(Integer, nullable=True)
    created_at = Column(Text, nullable=False)
    updated_at = Column(Text, nullable=False)


class InterventionStationLink(RainwaterBase):
    __tablename__ = "rainwater_intervention_stations"

    intervention_id = Column(Integer, ForeignKey("rainwater_interventions.id", ondelete="CASCADE"), primary_key=True)
    station_id = Column(String(128), primary_key=True)
    distance_km = Column(Float, nullable=True)
    link_method = Column(String(32), nullable=False, default="auto_radius")
    linked_at = Column(Text, nullable=False)


class InterventionProgress(RainwaterBase):
    __tablename__ = "rainwater_intervention_progress"

    id = Column(Integer, primary_key=True, autoincrement=True)
    intervention_id = Column(Integer, ForeignKey("rainwater_interventions.id", ondelete="CASCADE"), nullable=False)
    recorded_by = Column(Integer, nullable=True)
    milestone_status = Column(String(32), nullable=False)
    pct_complete = Column(Float, nullable=False)
    notes = Column(Text, nullable=True)
    lat = Column(Float, nullable=True)
    lon = Column(Float, nullable=True)
    distance_from_planned_m = Column(Float, nullable=True)
    location_mismatch = Column(Boolean, nullable=False, default=False)
    recorded_at = Column(Text, nullable=False)


class InterventionMedia(RainwaterBase):
    __tablename__ = "rainwater_intervention_media"

    id = Column(Integer, primary_key=True, autoincrement=True)
    intervention_id = Column(Integer, ForeignKey("rainwater_interventions.id", ondelete="CASCADE"), nullable=False)
    uploaded_by = Column(Integer, nullable=True)
    stored_path = Column(Text, nullable=False)
    media_type = Column(String(64), nullable=False)
    size_bytes = Column(Integer, nullable=False)
    sha256 = Column(String(64), nullable=False)
    caption = Column(Text, nullable=True)
    uploaded_at = Column(Text, nullable=False)


class InterventionCost(RainwaterBase):
    __tablename__ = "rainwater_intervention_costs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    intervention_id = Column(Integer, ForeignKey("rainwater_interventions.id", ondelete="CASCADE"), nullable=False)
    recorded_by = Column(Integer, nullable=True)
    cost_kind = Column(String(16), nullable=False)  # estimated | actual
    amount_inr = Column(Float, nullable=False)
    category = Column(String(64), nullable=True)
    source_or_reference = Column(Text, nullable=True)
    notes = Column(Text, nullable=True)
    recorded_at = Column(Text, nullable=False)


class InterventionObservation(RainwaterBase):
    __tablename__ = "rainwater_intervention_observations"

    id = Column(Integer, primary_key=True, autoincrement=True)
    intervention_id = Column(Integer, ForeignKey("rainwater_interventions.id", ondelete="CASCADE"), nullable=False)
    recorded_by = Column(Integer, nullable=True)
    observed_at = Column(Text, nullable=False)
    water_level_m_bgl = Column(Float, nullable=True)
    storage_pct = Column(Float, nullable=True)
    functional_status = Column(String(64), nullable=False)
    water_quality_note = Column(Text, nullable=True)
    notes = Column(Text, nullable=True)
    provenance = Column(String(32), nullable=False, default="measured")
    created_at = Column(Text, nullable=False)


RAINWATER_TABLES_SQL = """
CREATE TABLE IF NOT EXISTS rainwater_assessments (
  id {ID},
  user_id INTEGER REFERENCES users(id),
  state TEXT NOT NULL,
  district TEXT NOT NULL,
  location_name TEXT,
  lat DOUBLE PRECISION,
  lon DOUBLE PRECISION,
  roof_area_m2 DOUBLE PRECISION NOT NULL,
  roof_type TEXT NOT NULL,
  annual_rainfall_mm DOUBLE PRECISION NOT NULL,
  rainfall_provenance TEXT NOT NULL DEFAULT 'estimated',
  runoff_coefficient DOUBLE PRECISION NOT NULL,
  coefficient_origin TEXT NOT NULL,
  soil_type TEXT,
  soil_infiltration_mm_per_hr DOUBLE PRECISION,
  slope_pct DOUBLE PRECISION,
  geology_aquifer TEXT,
  open_land_area_m2 DOUBLE PRECISION,
  groundwater_depth_m_bgl DOUBLE PRECISION,
  water_quality TEXT,
  household_population DOUBLE PRECISION,
  per_capita_demand_lpcd DOUBLE PRECISION,
  dry_period_days DOUBLE PRECISION,
  first_flush_loss_fraction DOUBLE PRECISION NOT NULL DEFAULT 0.10,
  monthly_rainfall_json TEXT,
  calculation_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_rw_assess_dist ON rainwater_assessments(state, district);

CREATE TABLE IF NOT EXISTS rainwater_recommendations (
  id {ID},
  assessment_id INTEGER NOT NULL REFERENCES rainwater_assessments(id) ON DELETE CASCADE,
  structure TEXT NOT NULL,
  label TEXT NOT NULL,
  suitability TEXT NOT NULL,
  confidence DOUBLE PRECISION NOT NULL,
  reasons_json TEXT NOT NULL,
  basis_json TEXT NOT NULL,
  inputs_used_json TEXT NOT NULL,
  inputs_missing_json TEXT NOT NULL,
  dimensions_json TEXT,
  cost_range_json TEXT NOT NULL,
  disclaimer TEXT NOT NULL,
  provenance TEXT NOT NULL DEFAULT 'estimated'
);
CREATE INDEX IF NOT EXISTS ix_rw_rec_assess ON rainwater_recommendations(assessment_id);

CREATE TABLE IF NOT EXISTS rainwater_interventions (
  id {ID},
  assessment_id INTEGER REFERENCES rainwater_assessments(id) ON DELETE SET NULL,
  recommendation_id INTEGER REFERENCES rainwater_recommendations(id) ON DELETE SET NULL,
  structure_type TEXT NOT NULL,
  title TEXT NOT NULL,
  state TEXT,
  district TEXT,
  lat DOUBLE PRECISION,
  lon DOUBLE PRECISION,
  install_date TEXT,
  status TEXT NOT NULL DEFAULT 'planned',
  ticket_id INTEGER REFERENCES tickets(id) ON DELETE SET NULL,
  estimated_cost_inr DOUBLE PRECISION,
  created_by INTEGER REFERENCES users(id),
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_rw_interv_status ON rainwater_interventions(status);
CREATE INDEX IF NOT EXISTS ix_rw_interv_ticket ON rainwater_interventions(ticket_id);

CREATE TABLE IF NOT EXISTS rainwater_intervention_stations (
  intervention_id INTEGER NOT NULL REFERENCES rainwater_interventions(id) ON DELETE CASCADE,
  station_id TEXT NOT NULL REFERENCES stations(station_id) ON DELETE CASCADE,
  distance_km DOUBLE PRECISION,
  link_method TEXT NOT NULL DEFAULT 'auto_radius',
  linked_at TEXT NOT NULL,
  PRIMARY KEY (intervention_id, station_id)
);

CREATE TABLE IF NOT EXISTS rainwater_intervention_progress (
  id {ID},
  intervention_id INTEGER NOT NULL REFERENCES rainwater_interventions(id) ON DELETE CASCADE,
  recorded_by INTEGER REFERENCES users(id),
  milestone_status TEXT NOT NULL,
  pct_complete DOUBLE PRECISION NOT NULL,
  notes TEXT,
  lat DOUBLE PRECISION,
  lon DOUBLE PRECISION,
  distance_from_planned_m DOUBLE PRECISION,
  location_mismatch BOOLEAN NOT NULL DEFAULT FALSE,
  recorded_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_rw_prog_interv ON rainwater_intervention_progress(intervention_id);

CREATE TABLE IF NOT EXISTS rainwater_intervention_media (
  id {ID},
  intervention_id INTEGER NOT NULL REFERENCES rainwater_interventions(id) ON DELETE CASCADE,
  uploaded_by INTEGER REFERENCES users(id),
  stored_path TEXT NOT NULL,
  media_type TEXT NOT NULL,
  size_bytes INTEGER NOT NULL,
  sha256 TEXT NOT NULL,
  caption TEXT,
  uploaded_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_rw_media_interv ON rainwater_intervention_media(intervention_id);

CREATE TABLE IF NOT EXISTS rainwater_intervention_costs (
  id {ID},
  intervention_id INTEGER NOT NULL REFERENCES rainwater_interventions(id) ON DELETE CASCADE,
  recorded_by INTEGER REFERENCES users(id),
  cost_kind TEXT NOT NULL CHECK (cost_kind IN ('estimated', 'actual')),
  amount_inr DOUBLE PRECISION NOT NULL,
  category TEXT,
  source_or_reference TEXT,
  notes TEXT,
  recorded_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_rw_costs_interv ON rainwater_intervention_costs(intervention_id);

CREATE TABLE IF NOT EXISTS rainwater_intervention_observations (
  id {ID},
  intervention_id INTEGER NOT NULL REFERENCES rainwater_interventions(id) ON DELETE CASCADE,
  recorded_by INTEGER REFERENCES users(id),
  observed_at TEXT NOT NULL,
  water_level_m_bgl DOUBLE PRECISION,
  storage_pct DOUBLE PRECISION,
  functional_status TEXT NOT NULL,
  water_quality_note TEXT,
  notes TEXT,
  provenance TEXT NOT NULL DEFAULT 'measured',
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_rw_obs_interv ON rainwater_intervention_observations(intervention_id);
"""


def rainwater_ddl(dialect: str = "postgres") -> str:
    id_col = "INTEGER PRIMARY KEY AUTOINCREMENT" if dialect == "sqlite" else "BIGSERIAL PRIMARY KEY"
    return RAINWATER_TABLES_SQL.replace("{ID}", id_col)
