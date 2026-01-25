from sqlalchemy import Column, Integer, String, Text, Float
from sqlalchemy.orm import declarative_base

Base = declarative_base()


class Report(Base):
    __tablename__ = "reports"
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_email = Column(String, nullable=False, index=True)
    org_id = Column(Integer, nullable=True, index=True)
    facility_id = Column(Integer, nullable=True, index=True)
    created_at = Column(Integer, nullable=False)
    report_json = Column(Text, nullable=False)
    pdf_s3_bucket = Column(String, nullable=True)
    pdf_s3_key = Column(String, nullable=True)
    textract_job_id = Column(String, nullable=True)
    textract_status = Column(String, nullable=True)
    textract_error = Column(Text, nullable=True)
    decision_status = Column(String, nullable=True)
    decision_value = Column(String, nullable=True)
    decision_first_at = Column(Integer, nullable=True)
    decision_first_by = Column(String, nullable=True)
    decision_last_at = Column(Integer, nullable=True)
    decision_last_by = Column(String, nullable=True)
    decision_verified_at = Column(Integer, nullable=True)
    decision_verified_by = Column(String, nullable=True)
    decision_note = Column(Text, nullable=True)


class Facility(Base):
    __tablename__ = "facilities"
    id = Column(Integer, primary_key=True, autoincrement=True)
    org_id = Column(Integer, nullable=False, index=True)
    name = Column(String, nullable=False)
    status = Column(String, nullable=False, default="active")
    created_at = Column(Integer, nullable=False)


class FacilitySettings(Base):
    __tablename__ = "facility_settings"
    id = Column(Integer, primary_key=True, autoincrement=True)
    facility_id = Column(Integer, nullable=False, index=True)
    address = Column(String, nullable=True)
    max_oxygen_lpm_nc = Column(Float, nullable=True)
    max_miles = Column(Float, nullable=True)
    high_cost_threshold_monthly_usd = Column(Float, nullable=True)
    updated_at = Column(Integer, nullable=False)


class UserFacility(Base):
    __tablename__ = "user_facilities"
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, nullable=False, index=True)
    facility_id = Column(Integer, nullable=False, index=True)


class Organization(Base):
    __tablename__ = "organizations"
    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String, nullable=False, unique=True)
    status = Column(String, nullable=False, default="pending")
    created_at = Column(Integer, nullable=False)


class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True, autoincrement=True)
    email = Column(String, nullable=False, unique=True, index=True)
    name = Column(String, nullable=False)
    password_hash = Column(String, nullable=True)
    org_id = Column(Integer, nullable=True, index=True)
    role = Column(String, nullable=False, default="reviewer")
    status = Column(String, nullable=False, default="pending")
    is_global_admin = Column(Integer, nullable=False, default=0)
    failed_login_attempts = Column(Integer, nullable=False, default=0)
    locked_until = Column(Integer, nullable=True)
    created_at = Column(Integer, nullable=False)


class AuditLog(Base):
    __tablename__ = "audit_logs"
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_email = Column(String, nullable=False, index=True)
    org_id = Column(Integer, nullable=True, index=True)
    action = Column(String, nullable=False)
    report_id = Column(Integer, nullable=True)
    ts = Column(Integer, nullable=False)
    meta = Column(Text, nullable=True)


class AnalysisJob(Base):
    __tablename__ = "analysis_jobs"
    id = Column(String, primary_key=True)
    user_email = Column(String, nullable=False, index=True)
    org_id = Column(Integer, nullable=True, index=True)
    status = Column(String, nullable=False, index=True)
    progress = Column(Integer, nullable=False, default=0)
    message = Column(Text, nullable=True)
    result_json = Column(Text, nullable=True)
    error = Column(Text, nullable=True)
    created_at = Column(Integer, nullable=False)
    updated_at = Column(Integer, nullable=False)


class Referral(Base):
    __tablename__ = "referrals"
    id = Column(Integer, primary_key=True, autoincrement=True)
    source_system = Column(String, nullable=False, index=True)
    source_id = Column(String, nullable=False, index=True)
    org_id = Column(Integer, nullable=True, index=True)
    status = Column(String, nullable=True)
    intent = Column(String, nullable=True)
    authored_on = Column(String, nullable=True)
    patient_reference = Column(String, nullable=True)
    requester_reference = Column(String, nullable=True)
    last_updated = Column(String, nullable=True, index=True)
    raw_json = Column(Text, nullable=False)
    created_at = Column(Integer, nullable=False)
    updated_at = Column(Integer, nullable=False)


class IntegrationCursor(Base):
    __tablename__ = "integration_cursors"
    id = Column(Integer, primary_key=True, autoincrement=True)
    integration_name = Column(String, nullable=False, unique=True)
    last_run_at = Column(Integer, nullable=True)
    last_success_at = Column(Integer, nullable=True)
    high_water_mark = Column(String, nullable=True)
    items_fetched = Column(Integer, nullable=True)
    items_new = Column(Integer, nullable=True)
    items_updated = Column(Integer, nullable=True)
    last_error = Column(Text, nullable=True)
