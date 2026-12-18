"""Initial NeerSetu PostgreSQL schema (migrated from SQLite).

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-18
"""
from __future__ import annotations

from alembic import op

revision = "0001_initial_schema"
down_revision = None
branch_labels = None
depends_on = None

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS stations (
  station_id TEXT PRIMARY KEY,
  name TEXT,
  lat DOUBLE PRECISION,
  lon DOUBLE PRECISION,
  district TEXT,
  state TEXT,
  level_kind TEXT NOT NULL DEFAULT 'depth',
  unit TEXT NOT NULL DEFAULT 'm',
  cadence_s INTEGER,
  meta TEXT,
  created_at TEXT NOT NULL,
  resolution TEXT NOT NULL DEFAULT 'timestamp'
);

CREATE TABLE IF NOT EXISTS readings_raw (
  id BIGSERIAL PRIMARY KEY,
  batch_id TEXT NOT NULL,
  source TEXT NOT NULL,
  station_id TEXT NOT NULL,
  ts TEXT,
  ts_original TEXT,
  value_original DOUBLE PRECISION,
  value_m DOUBLE PRECISION,
  unit_original TEXT,
  discharge DOUBLE PRECISION,
  rainfall_mm DOUBLE PRECISION,
  payload TEXT,
  ingested_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_raw_station_ts ON readings_raw(station_id, ts);

CREATE TABLE IF NOT EXISTS readings_clean (
  station_id TEXT NOT NULL,
  ts TEXT NOT NULL,
  value_raw_m DOUBLE PRECISION,
  value_clean_m DOUBLE PRECISION,
  label TEXT NOT NULL,
  provisional BOOLEAN NOT NULL,
  confidence DOUBLE PRECISION,
  repaired BOOLEAN NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (station_id, ts)
);

CREATE TABLE IF NOT EXISTS readings_seasonal_raw (
  id BIGSERIAL PRIMARY KEY,
  batch_id TEXT NOT NULL,
  source TEXT NOT NULL,
  station_id TEXT NOT NULL,
  year INTEGER NOT NULL,
  season TEXT NOT NULL,
  period_start TEXT,
  period_end TEXT,
  value_original DOUBLE PRECISION,
  value_m DOUBLE PRECISION,
  unit_original TEXT,
  status_original TEXT,
  quality_flag TEXT NOT NULL,
  key_original TEXT,
  ingested_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_sraw_station ON readings_seasonal_raw(station_id, year, season);

CREATE TABLE IF NOT EXISTS readings_seasonal_clean (
  station_id TEXT NOT NULL,
  year INTEGER NOT NULL,
  season TEXT NOT NULL,
  period_start TEXT,
  period_end TEXT,
  value_raw_m DOUBLE PRECISION,
  value_clean_m DOUBLE PRECISION,
  quality_flag TEXT NOT NULL,
  label TEXT NOT NULL,
  usable BOOLEAN NOT NULL,
  reason TEXT,
  method TEXT NOT NULL,
  raw_id INTEGER,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (station_id, year, season)
);

CREATE TABLE IF NOT EXISTS qc_events (
  id BIGSERIAL PRIMARY KEY,
  station_id TEXT NOT NULL,
  ts TEXT NOT NULL,
  layer TEXT NOT NULL,
  label TEXT NOT NULL,
  provisional BOOLEAN NOT NULL,
  confidence DOUBLE PRECISION,
  why TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_qc_station_ts ON qc_events(station_id, ts);

CREATE TABLE IF NOT EXISTS forecasts (
  id BIGSERIAL PRIMARY KEY,
  station_id TEXT NOT NULL,
  issued_at TEXT NOT NULL,
  horizon TEXT NOT NULL,
  target_ts TEXT NOT NULL,
  yhat DOUBLE PRECISION,
  lo DOUBLE PRECISION,
  hi DOUBLE PRECISION,
  model TEXT
);

CREATE TABLE IF NOT EXISTS alerts (
  id BIGSERIAL PRIMARY KEY,
  station_id TEXT NOT NULL,
  ts TEXT NOT NULL,
  alert_type TEXT NOT NULL,
  severity TEXT NOT NULL,
  message TEXT,
  status TEXT NOT NULL DEFAULT 'OPEN',
  qc_event_id INTEGER REFERENCES qc_events(id),
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_alerts_station ON alerts(station_id, status);
CREATE INDEX IF NOT EXISTS ix_alerts_qc ON alerts(qc_event_id);

CREATE TABLE IF NOT EXISTS alert_state (
  station_id TEXT PRIMARY KEY,
  state TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS station_analytics (
  station_id TEXT PRIMARY KEY,
  resolution TEXT NOT NULL,
  risk TEXT,
  risk_score DOUBLE PRECISION,
  payload TEXT NOT NULL,
  computed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
  id BIGSERIAL PRIMARY KEY,
  username TEXT NOT NULL UNIQUE,
  role TEXT NOT NULL CHECK (role IN ('POLICYMAKER','RESEARCHER','WATER_MANAGER','FIELD_OFFICER','ADMIN')),
  password_hash TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tickets (
  id BIGSERIAL PRIMARY KEY,
  alert_id INTEGER REFERENCES alerts(id),
  state TEXT NOT NULL CHECK (state IN ('ALERT','DECISION_SUPPORT','FIELD_IMPLEMENTATION','GEO_TAGGED_OFFICER_REPORT','OUTCOME')),
  assignee_id INTEGER REFERENCES users(id),
  notes TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS officer_reports (
  id BIGSERIAL PRIMARY KEY,
  ticket_id INTEGER NOT NULL REFERENCES tickets(id),
  user_id INTEGER REFERENCES users(id),
  lat DOUBLE PRECISION NOT NULL,
  lon DOUBLE PRECISION NOT NULL,
  ts TEXT NOT NULL,
  notes TEXT,
  photo_path TEXT
);

CREATE TABLE IF NOT EXISTS audit_log (
  id BIGSERIAL PRIMARY KEY,
  ts TEXT NOT NULL,
  actor TEXT,
  action TEXT NOT NULL,
  entity TEXT,
  entity_id TEXT,
  details TEXT
);

CREATE TABLE IF NOT EXISTS translation_cache (
  key TEXT PRIMARY KEY,
  lang TEXT NOT NULL,
  src TEXT NOT NULL,
  dst TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE OR REPLACE FUNCTION neersetu_immutable_raw()
RETURNS TRIGGER AS $$
BEGIN
  RAISE EXCEPTION '% is immutable', TG_TABLE_NAME;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS readings_raw_no_update ON readings_raw;
CREATE TRIGGER readings_raw_no_update
  BEFORE UPDATE ON readings_raw
  FOR EACH ROW EXECUTE FUNCTION neersetu_immutable_raw();

DROP TRIGGER IF EXISTS readings_raw_no_delete ON readings_raw;
CREATE TRIGGER readings_raw_no_delete
  BEFORE DELETE ON readings_raw
  FOR EACH ROW EXECUTE FUNCTION neersetu_immutable_raw();

DROP TRIGGER IF EXISTS readings_seasonal_raw_no_update ON readings_seasonal_raw;
CREATE TRIGGER readings_seasonal_raw_no_update
  BEFORE UPDATE ON readings_seasonal_raw
  FOR EACH ROW EXECUTE FUNCTION neersetu_immutable_raw();

DROP TRIGGER IF EXISTS readings_seasonal_raw_no_delete ON readings_seasonal_raw;
CREATE TRIGGER readings_seasonal_raw_no_delete
  BEFORE DELETE ON readings_seasonal_raw
  FOR EACH ROW EXECUTE FUNCTION neersetu_immutable_raw();
"""


def upgrade() -> None:
    op.execute(SCHEMA_SQL)


def downgrade() -> None:
    op.execute(
        """
        DROP TRIGGER IF EXISTS readings_seasonal_raw_no_delete ON readings_seasonal_raw;
        DROP TRIGGER IF EXISTS readings_seasonal_raw_no_update ON readings_seasonal_raw;
        DROP TRIGGER IF EXISTS readings_raw_no_delete ON readings_raw;
        DROP TRIGGER IF EXISTS readings_raw_no_update ON readings_raw;
        DROP FUNCTION IF EXISTS neersetu_immutable_raw();
        DROP TABLE IF EXISTS translation_cache, audit_log, officer_reports, tickets, users,
          station_analytics, alert_state, alerts, forecasts, qc_events,
          readings_seasonal_clean, readings_seasonal_raw, readings_clean, readings_raw, stations;
        """
    )
