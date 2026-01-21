"""Initial schema.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-01-21 00:00:00.000000
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0001_initial_schema"
down_revision = None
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

    if "organizations" not in tables:
        op.create_table(
            "organizations",
            sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
            sa.Column("name", sa.String, nullable=False, unique=True),
            sa.Column("status", sa.String, nullable=False, server_default="pending"),
            sa.Column("created_at", sa.Integer, nullable=False),
        )

    if "users" not in tables:
        op.create_table(
            "users",
            sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
            sa.Column("email", sa.String, nullable=False, unique=True),
            sa.Column("name", sa.String, nullable=False),
            sa.Column("password_hash", sa.String, nullable=True),
            sa.Column("org_id", sa.Integer, nullable=True),
            sa.Column("role", sa.String, nullable=False, server_default="reviewer"),
            sa.Column("status", sa.String, nullable=False, server_default="pending"),
            sa.Column("is_global_admin", sa.Integer, nullable=False, server_default="0"),
            sa.Column("failed_login_attempts", sa.Integer, nullable=False, server_default="0"),
            sa.Column("locked_until", sa.Integer, nullable=True),
            sa.Column("created_at", sa.Integer, nullable=False),
        )

    if "facilities" not in tables:
        op.create_table(
            "facilities",
            sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
            sa.Column("org_id", sa.Integer, nullable=False),
            sa.Column("name", sa.String, nullable=False),
            sa.Column("status", sa.String, nullable=False, server_default="active"),
            sa.Column("created_at", sa.Integer, nullable=False),
        )

    if "facility_settings" not in tables:
        op.create_table(
            "facility_settings",
            sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
            sa.Column("facility_id", sa.Integer, nullable=False),
            sa.Column("address", sa.String, nullable=True),
            sa.Column("max_oxygen_lpm_nc", sa.Float, nullable=True),
            sa.Column("max_miles", sa.Float, nullable=True),
            sa.Column("high_cost_threshold_monthly_usd", sa.Float, nullable=True),
            sa.Column("updated_at", sa.Integer, nullable=False),
        )

    if "user_facilities" not in tables:
        op.create_table(
            "user_facilities",
            sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
            sa.Column("user_id", sa.Integer, nullable=False),
            sa.Column("facility_id", sa.Integer, nullable=False),
        )

    if "reports" not in tables:
        op.create_table(
            "reports",
            sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
            sa.Column("user_email", sa.String, nullable=False),
            sa.Column("org_id", sa.Integer, nullable=True),
            sa.Column("facility_id", sa.Integer, nullable=True),
            sa.Column("created_at", sa.Integer, nullable=False),
            sa.Column("report_json", sa.Text, nullable=False),
            sa.Column("pdf_s3_bucket", sa.String, nullable=True),
            sa.Column("pdf_s3_key", sa.String, nullable=True),
            sa.Column("textract_job_id", sa.String, nullable=True),
            sa.Column("textract_status", sa.String, nullable=True),
            sa.Column("textract_error", sa.Text, nullable=True),
            sa.Column("decision_status", sa.String, nullable=True),
            sa.Column("decision_value", sa.String, nullable=True),
            sa.Column("decision_first_at", sa.Integer, nullable=True),
            sa.Column("decision_first_by", sa.String, nullable=True),
            sa.Column("decision_last_at", sa.Integer, nullable=True),
            sa.Column("decision_last_by", sa.String, nullable=True),
            sa.Column("decision_verified_at", sa.Integer, nullable=True),
            sa.Column("decision_verified_by", sa.String, nullable=True),
            sa.Column("decision_note", sa.Text, nullable=True),
        )

    if "audit_logs" not in tables:
        op.create_table(
            "audit_logs",
            sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
            sa.Column("user_email", sa.String, nullable=False),
            sa.Column("org_id", sa.Integer, nullable=True),
            sa.Column("action", sa.String, nullable=False),
            sa.Column("report_id", sa.Integer, nullable=True),
            sa.Column("ts", sa.Integer, nullable=False),
            sa.Column("meta", sa.Text, nullable=True),
        )

    if "analysis_jobs" not in tables:
        op.create_table(
            "analysis_jobs",
            sa.Column("id", sa.String, primary_key=True),
            sa.Column("user_email", sa.String, nullable=False),
            sa.Column("org_id", sa.Integer, nullable=True),
            sa.Column("status", sa.String, nullable=False),
            sa.Column("progress", sa.Integer, nullable=False, server_default="0"),
            sa.Column("message", sa.Text, nullable=True),
            sa.Column("result_json", sa.Text, nullable=True),
            sa.Column("error", sa.Text, nullable=True),
            sa.Column("created_at", sa.Integer, nullable=False),
            sa.Column("updated_at", sa.Integer, nullable=False),
        )

    if "report_textract_lines" not in tables:
        op.create_table(
            "report_textract_lines",
            sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
            sa.Column("report_id", sa.Integer, nullable=False),
            sa.Column("page_number", sa.Integer, nullable=False),
            sa.Column("text", sa.Text, nullable=False),
            sa.Column("bbox_json", sa.Text, nullable=False),
        )

    insp = sa.inspect(conn)

    if "user_facilities" in insp.get_table_names() and not _unique_exists(insp, "user_facilities", "uq_user_facilities_user_facility"):
        op.create_unique_constraint(
            "uq_user_facilities_user_facility",
            "user_facilities",
            ["user_id", "facility_id"],
        )

    index_specs = [
        ("ix_reports_user_email", "reports", ["user_email"]),
        ("ix_reports_org_id", "reports", ["org_id"]),
        ("ix_reports_facility_id", "reports", ["facility_id"]),
        ("ix_users_email", "users", ["email"]),
        ("ix_users_org_id", "users", ["org_id"]),
        ("ix_facilities_org_id", "facilities", ["org_id"]),
        ("ix_facility_settings_facility_id", "facility_settings", ["facility_id"]),
        ("ix_user_facilities_user_id", "user_facilities", ["user_id"]),
        ("ix_user_facilities_facility_id", "user_facilities", ["facility_id"]),
        ("ix_audit_logs_user_email", "audit_logs", ["user_email"]),
        ("ix_audit_logs_org_id", "audit_logs", ["org_id"]),
        ("ix_analysis_jobs_user_email", "analysis_jobs", ["user_email"]),
        ("ix_analysis_jobs_org_id", "analysis_jobs", ["org_id"]),
        ("ix_analysis_jobs_status", "analysis_jobs", ["status"]),
        ("idx_textract_lines_report_page", "report_textract_lines", ["report_id", "page_number"]),
    ]
    for name, table, cols in index_specs:
        if table in insp.get_table_names() and not _index_exists(insp, table, name):
            op.create_index(name, table, cols)


def downgrade() -> None:
    # Down migration intentionally left minimal. Use database backups for rollback.
    pass
