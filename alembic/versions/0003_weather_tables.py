"""Additive weather tables (weather_daily, weather_forecast, weather_season_agg, weather_station_cell,
climatology_normals, weather_indicators, weather_gw_analytics, weather_jobs).

Revision ID: 0003_weather_tables
Revises: 0002_dataset_tables
Create Date: 2026-12-19
"""
from __future__ import annotations

from alembic import op

revision = "0003_weather_tables"
down_revision = "0002_dataset_tables"
branch_labels = None
depends_on = None


def upgrade() -> None:
    from backend.weather.store import WEATHER_DDL
    op.execute(WEATHER_DDL)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS weather_jobs, weather_gw_analytics, weather_indicators, climatology_normals, "
               "weather_season_agg, weather_forecast, weather_daily, weather_station_cell")
