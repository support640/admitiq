import os
import sys
import time
import json
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from werkzeug.security import generate_password_hash

APP_ROOT = Path(__file__).resolve().parents[1]
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from models import Base, Organization, Facility, User, UserFacility, Report


def normalize_database_url(url: str) -> str:
    if not url:
        return ""
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql+psycopg2://", 1)
    return url


def get_engine():
    db_url = normalize_database_url(os.getenv("DATABASE_URL", ""))
    if not db_url:
        db_url = "sqlite:///reports.sqlite"
    return create_engine(db_url)


def ensure_user(session, email: str, name: str, password: str, org_id: int, role: str) -> User:
    user = session.execute(select(User).where(User.email == email)).scalar_one_or_none()
    if user:
        user.name = name
        user.org_id = org_id
        user.role = role
        user.status = "active"
        if password:
            user.password_hash = generate_password_hash(password)
        session.commit()
        return user
    user = User(
        email=email,
        name=name,
        password_hash=generate_password_hash(password) if password else None,
        org_id=org_id,
        role=role,
        status="active",
        is_global_admin=0,
        failed_login_attempts=0,
        locked_until=None,
        created_at=int(time.time()),
    )
    session.add(user)
    session.commit()
    session.refresh(user)
    return user


def ensure_facility(session, org_id: int, name: str, status: str = "active") -> Facility:
    facility = session.execute(
        select(Facility).where(Facility.org_id == org_id, Facility.name == name)
    ).scalar_one_or_none()
    if facility:
        facility.status = status
        session.commit()
        return facility
    facility = Facility(
        org_id=org_id,
        name=name,
        status=status,
        created_at=int(time.time()),
    )
    session.add(facility)
    session.commit()
    session.refresh(facility)
    return facility


def ensure_user_facility(session, user_id: int, facility_id: int) -> None:
    existing = session.execute(
        select(UserFacility).where(
            UserFacility.user_id == user_id,
            UserFacility.facility_id == facility_id,
        )
    ).scalar_one_or_none()
    if not existing:
        session.add(UserFacility(user_id=user_id, facility_id=facility_id))
        session.commit()


def seed_report(session, org_id: int, facility_id: int, email: str, payload: dict[str, Any]) -> Report:
    report = session.execute(
        select(Report).where(Report.org_id == org_id, Report.facility_id == facility_id)
    ).scalar_one_or_none()
    if report:
        return report
    report = Report(
        user_email=email,
        org_id=org_id,
        facility_id=facility_id,
        created_at=int(time.time()),
        report_json=json.dumps(payload),
    )
    session.add(report)
    session.commit()
    session.refresh(report)
    return report


def main() -> None:
    engine = get_engine()
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    org_name = os.getenv("DEMO_ORG_NAME", "Demo Health")
    reviewer_email = os.getenv("DEMO_REVIEWER_EMAIL", "reviewer@example.com")
    admin_email = os.getenv("DEMO_ADMIN_EMAIL", "admin@example.com")
    demo_password = os.getenv("DEMO_PASSWORD", "Password123!")

    with Session() as session:
        org = session.execute(select(Organization).where(Organization.name == org_name)).scalar_one_or_none()
        if not org:
            org = Organization(name=org_name, status="active", created_at=int(time.time()))
            session.add(org)
            session.commit()
            session.refresh(org)

        main_facility = ensure_facility(session, org.id, "Main Facility", status="active")
        north_facility = ensure_facility(session, org.id, "North Campus", status="active")

        admin_user = ensure_user(session, admin_email, "Demo Admin", demo_password, org.id, "admin")
        reviewer_user = ensure_user(session, reviewer_email, "Demo Reviewer", demo_password, org.id, "reviewer")
        viewer_user = ensure_user(session, "viewer@example.com", "Demo Viewer", demo_password, org.id, "viewer")

        for facility in (main_facility, north_facility):
            ensure_user_facility(session, admin_user.id, facility.id)
            ensure_user_facility(session, reviewer_user.id, facility.id)
            ensure_user_facility(session, viewer_user.id, facility.id)

        payload = {
            "patient_demographics": {"name": "John Doe"},
            "referring_hospital": {"name": "Metro General"},
            "payors": {"primary_source_field": "Primary Visit Coverage", "primary": "Medicare"},
            "final_decision": "needs_review",
        }
        seed_report(session, org.id, main_facility.id, reviewer_email, payload)
        payload_north = {
            "patient_demographics": {"name": "Jane Smith"},
            "referring_hospital": {"name": "North Valley"},
            "payors": {"primary_source_field": "Primary Visit Coverage", "primary": "Medicare"},
            "final_decision": "accept",
        }
        seed_report(session, org.id, north_facility.id, reviewer_email, payload_north)


if __name__ == "__main__":
    main()
