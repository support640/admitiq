"""Epic referrals and integration cursor.

Revision ID: 0002_epic_referrals
Revises: 0001_initial_schema
Create Date: 2026-01-22 00:00:00.000000
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0002_epic_referrals"
down_revision = "0001_initial_schema"
branch_labels = None
depends_on = None


def _index_exists(insp, table: str, name: str) -> bool:
    return name in {idx["name"] for idx in insp.get_indexes(table)}


def _unique_exists(insp, table: str, name: str) -> bool:
    return name in {uc["name"] for uc in insp.get_unique_constraints(table)}


def upgrade() -> None:
    conn = op.get_bind()
    insp = sa.inspect(conn)
    tables = set(insp.get_table_names())

    if "referrals" not in tables:
        op.create_table(
            "referrals",
            sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
            sa.Column("source_system", sa.String, nullable=False),
            sa.Column("source_id", sa.String, nullable=False),
            sa.Column("org_id", sa.Integer, nullable=True),
            sa.Column("status", sa.String, nullable=True),
            sa.Column("intent", sa.String, nullable=True),
            sa.Column("authored_on", sa.String, nullable=True),
            sa.Column("patient_reference", sa.String, nullable=True),
            sa.Column("requester_reference", sa.String, nullable=True),
            sa.Column("last_updated", sa.String, nullable=True),
            sa.Column("raw_json", sa.Text, nullable=False),
            sa.Column("created_at", sa.Integer, nullable=False),
            sa.Column("updated_at", sa.Integer, nullable=False),
        )

    if "integration_cursors" not in tables:
        op.create_table(
            "integration_cursors",
            sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
            sa.Column("integration_name", sa.String, nullable=False, unique=True),
            sa.Column("last_run_at", sa.Integer, nullable=True),
            sa.Column("last_success_at", sa.Integer, nullable=True),
            sa.Column("high_water_mark", sa.String, nullable=True),
            sa.Column("items_fetched", sa.Integer, nullable=True),
            sa.Column("items_new", sa.Integer, nullable=True),
            sa.Column("items_updated", sa.Integer, nullable=True),
            sa.Column("last_error", sa.Text, nullable=True),
        )

    insp = sa.inspect(conn)

    if "referrals" in insp.get_table_names() and not _unique_exists(insp, "referrals", "uq_referrals_source"):
        op.create_unique_constraint(
            "uq_referrals_source",
            "referrals",
            ["source_system", "source_id"],
        )

    index_specs = [
        ("ix_referrals_source_system", "referrals", ["source_system"]),
        ("ix_referrals_source_id", "referrals", ["source_id"]),
        ("ix_referrals_org_id", "referrals", ["org_id"]),
        ("ix_referrals_last_updated", "referrals", ["last_updated"]),
        ("ix_integration_cursors_integration_name", "integration_cursors", ["integration_name"]),
    ]
    for name, table, cols in index_specs:
        if table in insp.get_table_names() and not _index_exists(insp, table, name):
            op.create_index(name, table, cols)


def downgrade() -> None:
    # Down migration intentionally left minimal. Use database backups for rollback.
    pass
