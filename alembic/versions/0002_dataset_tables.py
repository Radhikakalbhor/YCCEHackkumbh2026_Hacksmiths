"""Add dedicated tables for the three imported CSV datasets.

Revision ID: 0002_dataset_tables
Revises: 0001_initial_schema
Create Date: 2026-12-18
"""
from __future__ import annotations

from alembic import op

revision = "0002_dataset_tables"
down_revision = "0001_initial_schema"
branch_labels = None
depends_on = None

SQL = """
CREATE TABLE IF NOT EXISTS atal_seasonal_levels (
  source_row INTEGER NOT NULL,
  year INTEGER NOT NULL,
  season TEXT NOT NULL,
  depth_m DOUBLE PRECISION,
  status TEXT NOT NULL,
  PRIMARY KEY (source_row, year, season)
);
CREATE INDEX IF NOT EXISTS ix_atal_year_season ON atal_seasonal_levels(year, season);
CREATE INDEX IF NOT EXISTS ix_atal_status ON atal_seasonal_levels(status);

CREATE TABLE IF NOT EXISTS vidarbha_stations (
  id BIGSERIAL PRIMARY KEY,
  station TEXT NOT NULL,
  agency TEXT NOT NULL,
  state TEXT NOT NULL,
  district_lgd_code INTEGER NOT NULL,
  district TEXT NOT NULL,
  tehsil TEXT,
  block TEXT,
  village TEXT,
  latitude DOUBLE PRECISION NOT NULL,
  longitude DOUBLE PRECISION NOT NULL,
  rl_msl DOUBLE PRECISION,
  basin TEXT,
  river TEXT,
  UNIQUE (station, district_lgd_code, latitude, longitude)
);
CREATE INDEX IF NOT EXISTS ix_vidarbha_stations_station ON vidarbha_stations(station);
CREATE INDEX IF NOT EXISTS ix_vidarbha_stations_district ON vidarbha_stations(district);

CREATE TABLE IF NOT EXISTS vidarbha_groundwater_6hourly (
  sl_no BIGINT PRIMARY KEY,
  station TEXT NOT NULL,
  agency TEXT NOT NULL,
  state_lgd_code INTEGER NOT NULL,
  state TEXT NOT NULL,
  district_lgd_code INTEGER NOT NULL,
  district TEXT NOT NULL,
  tehsil TEXT,
  block TEXT,
  village TEXT,
  river TEXT,
  basin TEXT,
  tributary TEXT,
  subtributary TEXT,
  subsubtributary TEXT,
  local_river TEXT,
  latitude DOUBLE PRECISION NOT NULL,
  longitude DOUBLE PRECISION NOT NULL,
  rl_msl DOUBLE PRECISION,
  acquired_at TIMESTAMPTZ NOT NULL,
  acquired_at_raw TEXT NOT NULL,
  groundwater_level_m DOUBLE PRECISION
);
CREATE INDEX IF NOT EXISTS ix_vidarbha_gw_station_time ON vidarbha_groundwater_6hourly(station, acquired_at);
CREATE INDEX IF NOT EXISTS ix_vidarbha_gw_district_time ON vidarbha_groundwater_6hourly(district, acquired_at);
CREATE INDEX IF NOT EXISTS ix_vidarbha_gw_time ON vidarbha_groundwater_6hourly(acquired_at);
"""


def upgrade() -> None:
    op.execute(SQL)


def downgrade() -> None:
    op.execute(
        """
        DROP TABLE IF EXISTS vidarbha_groundwater_6hourly, vidarbha_stations, atal_seasonal_levels;
        """
    )
