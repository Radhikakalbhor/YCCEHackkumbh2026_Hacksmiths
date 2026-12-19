"""Add Rainwater Harvesting & Recharge Planner tables and optional ticket linkage columns.

Revision ID: 0006_rainwater_tables
Revises: 0005_drop_vidarbha_duplicate
Create Date: 2026-12-19
"""
from __future__ import annotations

from alembic import op
from sqlalchemy import text

from backend.rainwater.models import rainwater_ddl

revision = "0006_rainwater_tables"
down_revision = "0005_drop_vidarbha_duplicate"
branch_labels = None
depends_on = None

_DROP_TABLES = (
    "rainwater_intervention_observations",
    "rainwater_intervention_costs",
    "rainwater_intervention_media",
    "rainwater_intervention_progress",
    "rainwater_intervention_stations",
    "rainwater_interventions",
    "rainwater_recommendations",
    "rainwater_assessments",
)


def _exec_script(bind, sql: str) -> None:
    for stmt in [s.strip() for s in sql.split(";") if s.strip()]:
        bind.exec_driver_sql(stmt)


def _column_exists(bind, table: str, column: str) -> bool:
    if bind.dialect.name == "sqlite":
        rows = bind.exec_driver_sql(f"PRAGMA table_info({table})").fetchall()
        return any(r[1] == column for r in rows)
    row = bind.execute(
        text("SELECT 1 FROM information_schema.columns WHERE table_name = :t AND column_name = :c"),
        {"t": table, "c": column},
    ).fetchone()
    return row is not None


def upgrade() -> None:
    bind = op.get_bind()
    dialect = "sqlite" if bind.dialect.name == "sqlite" else "postgres"
    _exec_script(bind, rainwater_ddl(dialect))
    if not _column_exists(bind, "tickets", "source_type"):
        bind.exec_driver_sql("ALTER TABLE tickets ADD COLUMN source_type TEXT NOT NULL DEFAULT 'alert'")
    if not _column_exists(bind, "tickets", "rainwater_intervention_id"):
        bind.exec_driver_sql("ALTER TABLE tickets ADD COLUMN rainwater_intervention_id INTEGER")


def downgrade() -> None:
    bind = op.get_bind()
    if _column_exists(bind, "tickets", "rainwater_intervention_id"):
        bind.exec_driver_sql("ALTER TABLE tickets DROP COLUMN rainwater_intervention_id")
    if _column_exists(bind, "tickets", "source_type"):
        bind.exec_driver_sql("ALTER TABLE tickets DROP COLUMN source_type")
    for tbl in _DROP_TABLES:
        bind.exec_driver_sql(f"DROP TABLE IF EXISTS {tbl}")
