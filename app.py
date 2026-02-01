import os
import re
import json
import logging
import uuid
from typing import Any
from io import BytesIO
from email.message import EmailMessage
import smtplib
from uuid import uuid4
import threading
from functools import wraps
from datetime import datetime, timedelta, timezone
from dotenv import load_dotenv
from openai import OpenAI
from flask import Flask, render_template, request, jsonify, Response, session, redirect, url_for, stream_with_context
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.middleware.proxy_fix import ProxyFix
from sqlalchemy import create_engine, select, text, func, delete
from sqlalchemy.orm import sessionmaker
import math
import requests
import boto3
import sentry_sdk
from sentry_sdk.integrations.flask import FlaskIntegration
import time
import sqlite3
from pypdf import PdfReader
from authlib.integrations.flask_client import OAuth
from authlib.jose import JsonWebKey, jwt

load_dotenv()

app = Flask(__name__)

@app.before_request
def attach_request_id():
    request.request_id = request.headers.get("X-Request-Id") or uuid.uuid4().hex

@app.after_request
def add_request_id(response):
    response.headers["X-Request-Id"] = getattr(request, "request_id", "")
    return response

class RequestContextFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = "-"
        record.user_email = "-"
        record.org_id = "-"
        if not request:
            return True
        try:
            record.request_id = getattr(request, "request_id", "-")
        except RuntimeError:
            return True
        try:
            record.user_email = current_user_email()
        except (RuntimeError, NameError):
            record.user_email = "-"
        try:
            record.org_id = current_user_org_id()
        except (RuntimeError, NameError):
            record.org_id = "-"
        return True

if not getattr(logging, "_admitiq_configured", False):
    handler = logging.StreamHandler()
    formatter = logging.Formatter(
        "%(levelname)s %(asctime)s [%(name)s] req=%(request_id)s user=%(user_email)s org=%(org_id)s %(message)s"
    )
    handler.setFormatter(formatter)
    handler.addFilter(RequestContextFilter())
    logging.getLogger().addHandler(handler)
    logging.getLogger().setLevel(logging.INFO)
    logging._admitiq_configured = True
logging.getLogger().addFilter(RequestContextFilter())
app.config["MAX_CONTENT_LENGTH"] = 45 * 1024 * 1024  # 45MB
app.secret_key = os.getenv("SECRET_KEY", "dev-secret-change-me")
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(seconds=int(os.getenv("SESSION_LIFETIME_SECONDS", "3600")))
app.config["SESSION_COOKIE_SECURE"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["PREFERRED_URL_SCHEME"] = "https"
STATIC_VERSION = os.getenv("STATIC_VERSION", "").strip()
if not STATIC_VERSION:
    try:
        STATIC_VERSION = str(int(os.path.getmtime(os.path.join(app.root_path, "static", "app.js"))))
    except OSError:
        STATIC_VERSION = "1"

sentry_dsn = os.getenv("SENTRY_DSN", "").strip()
if sentry_dsn:
    sentry_sdk.init(
        dsn=sentry_dsn,
        integrations=[FlaskIntegration()],
        traces_sample_rate=0.0,
        send_default_pii=False,
    )
app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1)

class PHIRedactionFilter(logging.Filter):
    EMAIL_RE = re.compile(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", re.I)

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        if msg:
            redacted = self.EMAIL_RE.sub("[redacted-email]", msg)
            record.msg = redacted
        return True

app.logger.addFilter(PHIRedactionFilter())
#
client = OpenAI()
MODEL = os.getenv("OPENAI_MODEL", "gpt-4o")
MEDS_MODEL = os.getenv("OPENAI_MEDS_MODEL", "gpt-4o-mini")

HIGH_COST_THRESHOLD_MONTHLY_USD = 3500.0
UNKNOWN_STRINGS = {"", "unknown", "n/a", "na", "?", "unsure", "none"}
REQUESTS_SESSION = requests.Session()
MAX_LOGIN_ATTEMPTS = int(os.getenv("MAX_LOGIN_ATTEMPTS", "5"))
LOCKOUT_SECONDS = int(os.getenv("LOCKOUT_SECONDS", "900"))
REAUTH_MAX_AGE_SECONDS = int(os.getenv("REAUTH_MAX_AGE_SECONDS", "900"))
DEFAULT_ORG_NAME = os.getenv("DEFAULT_ORG_NAME", "Default Facility")
GLOBAL_ADMIN_EMAIL = os.getenv("GLOBAL_ADMIN_EMAIL", "support@admitiq.io").strip().lower()
ADMIN_ORG_NAME = os.getenv("ADMIN_ORG_NAME", "admin")
DEMO_ADMIN_EMAILS_RAW = os.getenv("DEMO_ADMIN_EMAILS", "skalam02@gmail.com,johnflynch14@gmail.com")
DEMO_ADMIN_EMAILS = {e.strip().lower() for e in DEMO_ADMIN_EMAILS_RAW.split(",") if e.strip()}
DEMO_ORG_NAME = os.getenv("DEMO_ORG_NAME", "Demo Facility")
SUPPORT_EMAIL = os.getenv("SUPPORT_EMAIL", "support@admitiq.io").strip()
CONTACT_FROM_EMAIL = os.getenv("CONTACT_FROM_EMAIL", SUPPORT_EMAIL).strip()
CONTACT_FORM_MIN_SECONDS = int(os.getenv("CONTACT_FORM_MIN_SECONDS", "3"))
CONTACT_FORM_MAX_PER_HOUR = int(os.getenv("CONTACT_FORM_MAX_PER_HOUR", "5"))
CONTACT_RATE_WINDOW_SECONDS = int(os.getenv("CONTACT_RATE_WINDOW_SECONDS", "3600"))

OAUTH_REDIRECT_PATH = "/auth/callback"
GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "")
GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET", "")
OAUTH_REDIRECT_URL = os.getenv("OAUTH_REDIRECT_URL", "")

AWS_REGION = os.getenv("AWS_REGION", "us-east-1")
S3_BUCKET = os.getenv("S3_BUCKET", "")
S3_PREFIX = os.getenv("S3_PREFIX", "reports/")

oauth = OAuth(app)
if GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET:
    oauth.register(
        name="google",
        client_id=GOOGLE_CLIENT_ID,
        client_secret=GOOGLE_CLIENT_SECRET,
        server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
        authorize_params={"prompt": "select_account"},
        api_base_url="https://www.googleapis.com/oauth2/v2/",
        client_kwargs={"scope": "openid email profile"},
    )

SECTION_LAYOUT = [
    "patient_demographics",
    "medicare_qualifying_stay",
    "address",
    "payors",
    "primary_diagnosis",
    "secondary_diagnoses",
    "mental_status",
    "cognition",
    "social_risk",
    "oncology",
    "oxygen_dependency",
    "allergies",
    "diet",
    "polst_advance_directives",
    "tubes",
    "dialysis",
    "wound_management",
    "therapy_needs",
    "fall_risk",
    "dme",
    "recent_labs_summary",
    "recent_surgical_history",
    "high_cost_medications",
    "iv_medications",
    "hazards",
    "risks_red_flags",
    "missing_info_questions",
    "recommended_next_steps",
    "low_confidence_or_possible_missed_items",
]

IMPLIED_FALL_KEYWORDS = [
    "slipping from chair", "slipped from chair", "slid from chair", "slide from chair",
    "found on floor", "loss of balance", "lob", "unwitnessed fall", "near fall",
    "syncope", "dizzy", "dizziness", "orthostatic", "unsteady", "stumbled"
]
INACTIVE_MED_TERMS = [
    "discontinued",
    "discontinue",
    "completed",
    "stopped",
    "held",
]
INACTIVE_MED_PHRASES = [
    "no longer taking",
    "no longer on",
    "not taking",
    "not on",
]
FACILITY_CONFIG_PATH = os.getenv("FACILITY_CONFIG_PATH", "facility_config.json")

def load_facility_config() -> dict:
    try:
        with open(FACILITY_CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg = json.load(f)
            return cfg
    except Exception as e:
        raise RuntimeError(f"Failed to load facility config: {e}")

def save_facility_config(cfg: dict) -> None:
    with open(FACILITY_CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)

def normalize_s3_bucket(value: str) -> str:
    if not value:
        return ""
    raw = value.strip()
    if raw.startswith("arn:"):
        parts = raw.split(":::")
        if len(parts) == 2 and parts[1]:
            return parts[1]
    return raw

def max_oxygen_lpm(facility_id: int | None = None) -> float:
    return float(get_facility_settings(facility_id).get("max_oxygen_lpm_nc", 5.0))

def high_cost_threshold(facility_id: int | None = None) -> float:
    return float(get_facility_settings(facility_id).get("high_cost_threshold_monthly_usd", HIGH_COST_THRESHOLD_MONTHLY_USD))

FACILITY_CONFIG = load_facility_config()
S3_BUCKET = normalize_s3_bucket(S3_BUCKET)
S3_CLIENT = boto3.client("s3", region_name=AWS_REGION)
TEXTRACT_CLIENT = boto3.client("textract", region_name=AWS_REGION)

def send_email(to_addr: str, subject: str, body: str, reply_to: str | None = None) -> bool:
    host = os.getenv("SMTP_HOST", "").strip()
    port = int(os.getenv("SMTP_PORT", "587"))
    user = os.getenv("SMTP_USER", "").strip()
    password = os.getenv("SMTP_PASSWORD", "")
    use_tls = os.getenv("SMTP_USE_TLS", "true").lower() in ("1", "true", "yes", "y")

    if not host or not CONTACT_FROM_EMAIL:
        app.logger.warning("SMTP not configured; contact email not sent.")
        return False

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = CONTACT_FROM_EMAIL
    msg["To"] = to_addr
    if reply_to:
        msg["Reply-To"] = reply_to
    msg.set_content(body)

    try:
        with smtplib.SMTP(host, port, timeout=12) as smtp:
            if use_tls:
                smtp.starttls()
            if user and password:
                smtp.login(user, password)
            smtp.send_message(msg)
        return True
    except Exception:
        app.logger.exception("Contact email send failed.")
        return False

CONTACT_RATE_LOCK = threading.Lock()
CONTACT_RATE_STATE: dict[tuple[str, str], list[float]] = {}

def is_rate_limited(key: tuple[str, str], max_hits: int, window_seconds: int) -> bool:
    now = time.time()
    with CONTACT_RATE_LOCK:
        hits = [ts for ts in CONTACT_RATE_STATE.get(key, []) if now - ts < window_seconds]
        if len(hits) >= max_hits:
            CONTACT_RATE_STATE[key] = hits
            return True
        hits.append(now)
        CONTACT_RATE_STATE[key] = hits
        return False

GEOCODE_CACHE_DB = os.getenv("GEOCODE_CACHE_DB", "geocode_cache.sqlite")
REPORTS_DB = os.getenv("REPORTS_DB", "reports.sqlite")
MED_COST_CACHE_DB = os.getenv("MED_COST_CACHE_DB", "med_cost_cache.sqlite")
SERPAPI_KEY = os.getenv("SERPAPI_KEY", "")
SERPAPI_RESULTS = int(os.getenv("SERPAPI_RESULTS", "5"))
_SERPAPI_SITE_FILTER_RAW = os.getenv("SERPAPI_SITE_FILTER", "goodrx.com").strip()
if _SERPAPI_SITE_FILTER_RAW.lower() in ("none", "off", "false", "0"):
    _SERPAPI_SITE_FILTER_RAW = ""
SERPAPI_SITE_FILTER = _SERPAPI_SITE_FILTER_RAW
SERPAPI_LOCATION = os.getenv("SERPAPI_LOCATION", "").strip()
SERPAPI_USE_AI_OVERVIEW = os.getenv("SERPAPI_USE_AI_OVERVIEW", "true").lower() in ("1", "true", "yes")

def init_geocode_cache():
    with sqlite3.connect(GEOCODE_CACHE_DB) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS geocode_cache (
                address TEXT PRIMARY KEY,
                lat REAL,
                lon REAL,
                ts INTEGER
            )
        """)
        conn.commit()

def geocode_address(address: str):
    if not address or norm_str(address) in ("unknown", "n/a", "na"):
        return None

    key = address.strip().lower()
    try:
        with sqlite3.connect(GEOCODE_CACHE_DB) as conn:
            row = conn.execute(
                "SELECT lat, lon FROM geocode_cache WHERE address=?",
                (key,)
            ).fetchone()
            if row:
                return {"lat": row[0], "lon": row[1]}
    except sqlite3.Error as e:
        app.logger.warning("Geocode cache read failed: %s", e)

    headers = {"User-Agent": "SNFAdmissionsReviewer/1.0"}
    try:
        r = REQUESTS_SESSION.get(
            "https://nominatim.openstreetmap.org/search",
            params={"q": address, "format": "json", "limit": 1},
            headers=headers,
            timeout=20
        )
        r.raise_for_status()
        data = r.json()
    except requests.RequestException as e:
        app.logger.warning("Geocode request failed: %s", e)
        return None

    if not data:
        return None

    lat, lon = float(data[0]["lat"]), float(data[0]["lon"])
    try:
        with sqlite3.connect(GEOCODE_CACHE_DB) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO geocode_cache VALUES (?, ?, ?, ?)",
                (key, lat, lon, int(time.time()))
            )
            conn.commit()
    except sqlite3.Error as e:
        app.logger.warning("Geocode cache write failed: %s", e)
    return {"lat": lat, "lon": lon}

def haversine_miles(lat1, lon1, lat2, lon2):
    R = 3958.7613
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dphi/2)**2 + math.cos(phi1)*math.cos(phi2)*math.sin(dl/2)**2
    return 2 * R * math.atan2(math.sqrt(a), math.sqrt(1-a))

init_geocode_cache()

def normalize_database_url(url: str) -> str:
    if not url:
        return ""
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql+psycopg2://", 1)
    return url

def mask_api_key(key: str) -> str:
    if not key:
        return ""
    key = key.strip()
    if len(key) <= 8:
        return "***"
    return f"{key[:7]}...{key[-4:]}"

def normalize_private_key(pem: str) -> str:
    if not pem:
        return ""
    if "\\n" in pem and "-----BEGIN" in pem:
        return pem.replace("\\n", "\n")
    return pem

def epic_env_value(name: str, env_name: str) -> str:
    if env_name == "prod":
        return os.getenv(f"EPIC_PROD_{name}", "").strip() or os.getenv(f"EPIC_{name}", "").strip()
    return os.getenv(f"EPIC_NONPROD_{name}", "").strip() or os.getenv(f"EPIC_{name}", "").strip()

def resolve_epic_env() -> str:
    raw = os.getenv("EPIC_ENV", "nonprod").strip().lower()
    if raw in ("prod", "production", "live"):
        return "prod"
    return "nonprod"

def load_epic_private_key(env_name: str) -> JsonWebKey | None:
    raw_key = epic_env_value("PRIVATE_KEY", env_name)
    if not raw_key:
        return None
    pem = normalize_private_key(raw_key)
    try:
        return JsonWebKey.import_key(pem, {"kty": "RSA"})
    except Exception:
        app.logger.exception("Epic private key load failed for %s", env_name)
        return None

def epic_key_config(env_name: str) -> tuple[JsonWebKey | None, str | None]:
    key = load_epic_private_key(env_name)
    kid = epic_env_value("KID", env_name)
    if not key or not kid:
        return None, None
    return key, kid

def build_epic_jwks(env_name: str) -> dict[str, Any] | None:
    key, kid = epic_key_config(env_name)
    if not key or not kid:
        return None
    public_jwk = key.as_dict(is_private=False)
    public_jwk["kid"] = kid
    public_jwk["use"] = "sig"
    public_jwk["alg"] = "RS256"
    return {"keys": [public_jwk]}

def epic_config(env_name: str) -> dict[str, Any] | None:
    client_id = epic_env_value("CLIENT_ID", env_name)
    token_endpoint = epic_env_value("TOKEN_ENDPOINT", env_name)
    fhir_base_url = epic_env_value("FHIR_BASE_URL", env_name)
    key, kid = epic_key_config(env_name)
    if not client_id or not token_endpoint or not fhir_base_url or not key or not kid:
        return None
    scope = os.getenv("EPIC_SCOPE", "system/ServiceRequest.read system/Patient.read").strip()
    org_id_raw = os.getenv("EPIC_ORG_ID", "").strip()
    org_id = int(org_id_raw) if org_id_raw.isdigit() else None
    return {
        "client_id": client_id,
        "token_endpoint": token_endpoint,
        "fhir_base_url": fhir_base_url,
        "private_key": key,
        "kid": kid,
        "scope": scope,
        "org_id": org_id,
        "env_name": env_name,
    }

def epic_client_assertion(config: dict[str, Any]) -> str:
    now = int(time.time())
    payload = {
        "iss": config["client_id"],
        "sub": config["client_id"],
        "aud": config["token_endpoint"],
        "exp": now + 300,
        "jti": uuid4().hex,
    }
    header = {"alg": "RS256", "kid": config["kid"]}
    token = jwt.encode(header, payload, config["private_key"])
    return token.decode("utf-8") if isinstance(token, bytes) else token

def epic_fetch_access_token(config: dict[str, Any]) -> str:
    assertion = epic_client_assertion(config)
    data = {
        "grant_type": "client_credentials",
        "client_assertion_type": "urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
        "client_assertion": assertion,
        "scope": config["scope"],
    }
    resp = REQUESTS_SESSION.post(
        config["token_endpoint"],
        data=data,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=30,
    )
    resp.raise_for_status()
    payload = resp.json()
    access_token = payload.get("access_token")
    if not access_token:
        raise ValueError("Epic token response missing access_token")
    return access_token

def parse_fhir_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    raw = value.replace("Z", "+00:00") if value.endswith("Z") else value
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None

def get_or_create_cursor(session_db, name: str) -> "IntegrationCursor":
    cursor = session_db.execute(
        select(IntegrationCursor).where(IntegrationCursor.integration_name == name)
    ).scalar_one_or_none()
    if cursor:
        return cursor
    cursor = IntegrationCursor(integration_name=name)
    session_db.add(cursor)
    session_db.flush()
    return cursor

def upsert_referral(session_db, resource: dict[str, Any], org_id: int | None) -> str:
    source_id = resource.get("id")
    if not source_id:
        return "skipped"
    now_ts = int(time.time())
    last_updated = (resource.get("meta") or {}).get("lastUpdated")
    status = resource.get("status")
    intent = resource.get("intent")
    authored_on = resource.get("authoredOn")
    patient_reference = (resource.get("subject") or {}).get("reference")
    requester_reference = (resource.get("requester") or {}).get("reference")
    raw_json = json.dumps(resource)
    existing = session_db.execute(
        select(Referral).where(
            Referral.source_system == "epic",
            Referral.source_id == source_id,
        )
    ).scalar_one_or_none()
    if existing:
        existing.status = status
        existing.intent = intent
        existing.authored_on = authored_on
        existing.patient_reference = patient_reference
        existing.requester_reference = requester_reference
        existing.last_updated = last_updated
        existing.raw_json = raw_json
        existing.updated_at = now_ts
        return "updated"
    referral = Referral(
        source_system="epic",
        source_id=source_id,
        org_id=org_id,
        status=status,
        intent=intent,
        authored_on=authored_on,
        patient_reference=patient_reference,
        requester_reference=requester_reference,
        last_updated=last_updated,
        raw_json=raw_json,
        created_at=now_ts,
        updated_at=now_ts,
    )
    session_db.add(referral)
    return "new"

def poll_epic_referrals_once() -> None:
    env_name = resolve_epic_env()
    config = epic_config(env_name)
    if not config:
        app.logger.warning("Epic poll skipped: missing configuration for %s", env_name)
        return
    cursor_name = f"epic_referral_poll_{env_name}"
    now_ts = int(time.time())
    items_fetched = 0
    items_new = 0
    items_updated = 0
    max_updated_dt = None
    max_updated_val = None

    try:
        access_token = epic_fetch_access_token(config)
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/fhir+json",
        }
        with SessionLocal() as session_db:
            cursor = get_or_create_cursor(session_db, cursor_name)
            cursor.last_run_at = now_ts
            since = cursor.high_water_mark
            if not since:
                lookback_minutes = int(os.getenv("EPIC_POLL_LOOKBACK_MINUTES", "60"))
                since_dt = datetime.now(timezone.utc) - timedelta(minutes=lookback_minutes)
                since = since_dt.isoformat().replace("+00:00", "Z")
            next_url = f"{config['fhir_base_url'].rstrip('/')}/ServiceRequest"
            params = {
                "_sort": "_lastUpdated",
                "_count": os.getenv("EPIC_POLL_PAGE_SIZE", "100"),
            }
            patient_id = os.getenv("EPIC_POLL_PATIENT_ID", "").strip()
            if patient_id:
                if "/" in patient_id:
                    patient_id = patient_id.rsplit("/", 1)[-1]
                params["patient"] = patient_id
            if since:
                params["_lastUpdated"] = f"ge{since}"

            while next_url:
                resp = REQUESTS_SESSION.get(next_url, headers=headers, params=params, timeout=30)
                resp.raise_for_status()
                bundle = resp.json()
                for entry in (bundle.get("entry") or []):
                    resource = entry.get("resource") or {}
                    if not resource:
                        continue
                    items_fetched += 1
                    result = upsert_referral(session_db, resource, config.get("org_id"))
                    if result == "new":
                        items_new += 1
                    elif result == "updated":
                        items_updated += 1
                    last_updated = (resource.get("meta") or {}).get("lastUpdated")
                    parsed = parse_fhir_timestamp(last_updated)
                    if parsed and (max_updated_dt is None or parsed > max_updated_dt):
                        max_updated_dt = parsed
                        max_updated_val = last_updated
                next_url = None
                for link in (bundle.get("link") or []):
                    if link.get("relation") == "next":
                        next_url = link.get("url")
                        break
                params = None

            cursor.last_success_at = now_ts
            cursor.items_fetched = items_fetched
            cursor.items_new = items_new
            cursor.items_updated = items_updated
            cursor.last_error = None
            if max_updated_val:
                cursor.high_water_mark = max_updated_val
            session_db.commit()
    except Exception as e:
        app.logger.exception("Epic referral poll failed")
        with SessionLocal() as session_db:
            cursor = get_or_create_cursor(session_db, cursor_name)
            cursor.last_run_at = now_ts
            cursor.items_fetched = items_fetched
            cursor.items_new = items_new
            cursor.items_updated = items_updated
            cursor.last_error = str(e)[:1000]
            session_db.commit()

def epic_poll_loop() -> None:
    interval_minutes = max(1, int(os.getenv("EPIC_POLL_INTERVAL_MINUTES", "5")))
    while True:
        poll_epic_referrals_once()
        time.sleep(interval_minutes * 60)

def start_epic_poller() -> None:
    if os.getenv("EPIC_POLL_ENABLED", "").strip() != "1":
        return
    if os.getenv("EPIC_POLL_RUNNER", "").strip() not in ("1", "true", "yes"):
        app.logger.info("Epic poller disabled: EPIC_POLL_RUNNER not set")
        return
    thread = threading.Thread(target=epic_poll_loop, daemon=True, name="epic-referral-poller")
    thread.start()

DATABASE_URL = normalize_database_url(os.getenv("DATABASE_URL", "")) or f"sqlite:///{REPORTS_DB}"
engine_kwargs = {"pool_pre_ping": True}
if DATABASE_URL.startswith("sqlite:///"):
    engine_kwargs["connect_args"] = {"check_same_thread": False}

ENGINE = create_engine(DATABASE_URL, **engine_kwargs)
SessionLocal = sessionmaker(bind=ENGINE, autoflush=False, autocommit=False)
from models import Base, Report, Facility, FacilitySettings, UserFacility, Organization, User, AuditLog, AnalysisJob, Referral, IntegrationCursor


def get_or_create_org(name: str, status: str | None = None) -> Organization:
    clean_name = (name or "").strip() or DEFAULT_ORG_NAME
    with SessionLocal() as session:
        org = session.execute(select(Organization).where(Organization.name == clean_name)).scalar_one_or_none()
        if org:
            return org
        org = Organization(
            name=clean_name,
            status=status or ("active" if clean_name == DEFAULT_ORG_NAME else "pending"),
            created_at=int(time.time())
        )
        session.add(org)
        session.commit()
        session.refresh(org)
        facility = Facility(
            org_id=org.id,
            name="Main facility",
            status="active",
            created_at=int(time.time())
        )
        session.add(facility)
        session.commit()
        return org

def get_default_org() -> Organization:
    org = get_or_create_org(DEFAULT_ORG_NAME)
    if org.status != "active":
        with SessionLocal() as session:
            db_org = session.get(Organization, org.id)
            if db_org:
                db_org.status = "active"
                session.commit()
    return org

def get_admin_org() -> Organization:
    return get_or_create_org(ADMIN_ORG_NAME, status="active")

def get_demo_org() -> Organization:
    return get_or_create_org(DEMO_ORG_NAME, status="active")

def backfill_org_scopes() -> None:
    org = get_default_org()
    with ENGINE.begin() as conn:
        conn.execute(text("UPDATE users SET org_id = :org_id WHERE org_id IS NULL"), {"org_id": org.id})
        conn.execute(text("UPDATE users SET role = 'admin' WHERE role IS NULL OR role = ''"))
        conn.execute(text("UPDATE users SET status = 'active' WHERE status IS NULL OR status = ''"))
        conn.execute(text("UPDATE organizations SET status = 'active' WHERE status IS NULL OR status = ''"))
        conn.execute(text("UPDATE reports SET org_id = :org_id WHERE org_id IS NULL"), {"org_id": org.id})
        conn.execute(text("UPDATE audit_logs SET org_id = :org_id WHERE org_id IS NULL"), {"org_id": org.id})
        if GLOBAL_ADMIN_EMAIL:
            conn.execute(
                text("UPDATE users SET is_global_admin = 1, status = 'active' WHERE lower(email) = :email"),
                {"email": GLOBAL_ADMIN_EMAIL}
            )


def get_or_create_default_facility(org_id: int, name: str | None = None) -> Facility:
    with SessionLocal() as session:
        existing_any = session.execute(
            select(Facility).where(Facility.org_id == org_id).order_by(Facility.id.asc())
        ).scalars().first()
        if existing_any:
            return existing_any
        facility_name = (name or "").strip() or "Main facility"
        facility = session.execute(
            select(Facility).where(Facility.org_id == org_id, Facility.name == facility_name)
        ).scalar_one_or_none()
        if facility:
            return facility
        facility = Facility(
            org_id=org_id,
            name=facility_name,
            status="active",
            created_at=int(time.time())
        )
        session.add(facility)
        session.commit()
        session.refresh(facility)
        return facility

def backfill_facility_scopes() -> None:
    with SessionLocal() as session:
        orgs = list(session.execute(select(Organization)).scalars().all())
    for org in orgs:
        default_facility = get_or_create_default_facility(org.id)
    with SessionLocal() as session:
        session.execute(
            text("UPDATE reports SET facility_id = :facility_id WHERE org_id = :org_id AND facility_id IS NULL"),
            {"facility_id": default_facility.id, "org_id": org.id}
        )
        session.commit()


def backfill_user_facilities() -> None:
    with SessionLocal() as session:
        users = list(session.execute(select(User).where(User.org_id.isnot(None))).scalars().all())
    for user in users:
        if not user.org_id:
            continue
        facilities = fetch_facilities_for_org(user.org_id)
        if not facilities:
            continue
        with SessionLocal() as session:
            for facility in facilities:
                exists = session.execute(
                    select(UserFacility).where(
                        UserFacility.user_id == user.id,
                        UserFacility.facility_id == facility.id
                    )
                ).scalars().first()
                if not exists:
                    session.add(UserFacility(user_id=user.id, facility_id=facility.id))
            session.commit()


def init_med_cost_cache():
    with sqlite3.connect(MED_COST_CACHE_DB) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS med_cost_cache (
                normalized_name TEXT PRIMARY KEY,
                result_json TEXT NOT NULL,
                ts INTEGER NOT NULL
            )
        """)
        conn.commit()

init_med_cost_cache()

def save_report(
    user_email: str,
    payload: dict[str, Any],
    org_id: int | None,
    facility_id: int | None = None,
    pdf_s3_bucket: str | None = None,
    pdf_s3_key: str | None = None,
    textract_job_id: str | None = None,
    textract_status: str | None = None,
    textract_error: str | None = None,
) -> int:
    report_json = json.dumps(payload)
    with SessionLocal() as session:
        report = Report(
            user_email=user_email,
            org_id=org_id,
            facility_id=facility_id,
            created_at=int(time.time()),
            report_json=report_json,
            pdf_s3_bucket=pdf_s3_bucket,
            pdf_s3_key=pdf_s3_key,
            textract_job_id=textract_job_id,
            textract_status=textract_status,
            textract_error=textract_error,
        )
        session.add(report)
        session.commit()
        session.refresh(report)
        return report.id

def update_report_textract(report_id: int, **fields: Any) -> None:
    if not fields:
        return
    with SessionLocal() as session:
        report = session.get(Report, report_id)
        if not report:
            return
        for key, value in fields.items():
            setattr(report, key, value)
        session.commit()

def fetch_reports_for_org(
    org_id: int,
    facility_id: int | None = None,
    limit: int | None = None,
    offset: int | None = None,
) -> list[Report]:
    with SessionLocal() as session:
        stmt = select(Report).where(Report.org_id == org_id)
        if facility_id:
            stmt = stmt.where(Report.facility_id == facility_id)
        stmt = stmt.order_by(Report.id.desc())
        if limit is not None:
            stmt = stmt.limit(limit)
        if offset is not None:
            stmt = stmt.offset(offset)
        return list(session.execute(stmt).scalars().all())

def count_reports_for_org(org_id: int, facility_id: int | None = None) -> int:
    with SessionLocal() as session:
        stmt = select(func.count()).select_from(Report).where(Report.org_id == org_id)
        if facility_id:
            stmt = stmt.where(Report.facility_id == facility_id)
        return session.execute(stmt).scalar_one() or 0

def fetch_report_for_org(report_id: int, org_id: int) -> Report | None:
    with SessionLocal() as session:
        stmt = select(Report).where(
            Report.id == report_id,
            Report.org_id == org_id
        )
        return session.execute(stmt).scalar_one_or_none()

def can_access_report(report: Report | None, user_email: str, org_id: int | None) -> bool:
    if not report or not org_id:
        return False
    allowed = resolve_user_facility_access(user_email, org_id)
    if allowed is None:
        return True
    return report.facility_id in allowed

def decision_label(value: str | None) -> str:
    mapping = {
        "accept": "Accept",
        "decline": "Decline",
        "needs_review": "Needs Review",
    }
    return mapping.get(value or "", value or "Unknown")

def format_response_time(seconds: float | None) -> str:
    if seconds is None or seconds <= 0:
        return "—"
    hours = seconds / 3600
    if hours >= 24:
        days = hours / 24
        return f"{days:.1f} days"
    if hours >= 1:
        return f"{hours:.1f} hrs"
    minutes = seconds / 60
    return f"{minutes:.0f} mins"

def fetch_facilities_for_org(org_id: int, include_inactive: bool = False) -> list[Facility]:
    with SessionLocal() as session:
        stmt = select(Facility).where(Facility.org_id == org_id)
        if not include_inactive:
            stmt = stmt.where(Facility.status == "active")
        stmt = stmt.order_by(Facility.name.asc())
        return list(session.execute(stmt).scalars().all())

def fetch_facility_for_org(facility_id: int, org_id: int) -> Facility | None:
    with SessionLocal() as session:
        stmt = select(Facility).where(Facility.id == facility_id, Facility.org_id == org_id)
        return session.execute(stmt).scalar_one_or_none()


def fetch_facility_settings(facility_id: int) -> FacilitySettings | None:
    with SessionLocal() as session:
        stmt = select(FacilitySettings).where(FacilitySettings.facility_id == facility_id)
        return session.execute(stmt).scalar_one_or_none()

def save_facility_settings(facility_id: int, payload: dict[str, Any]) -> None:
    now_ts = int(time.time())
    with SessionLocal() as session:
        settings = session.execute(
            select(FacilitySettings).where(FacilitySettings.facility_id == facility_id)
        ).scalar_one_or_none()
        if settings:
            settings.address = payload.get("address")
            settings.max_oxygen_lpm_nc = payload.get("max_oxygen_lpm_nc")
            settings.max_miles = payload.get("max_miles")
            settings.high_cost_threshold_monthly_usd = payload.get("high_cost_threshold_monthly_usd")
            settings.updated_at = now_ts
        else:
            settings = FacilitySettings(
                facility_id=facility_id,
                address=payload.get("address"),
                max_oxygen_lpm_nc=payload.get("max_oxygen_lpm_nc"),
                max_miles=payload.get("max_miles"),
                high_cost_threshold_monthly_usd=payload.get("high_cost_threshold_monthly_usd"),
                updated_at=now_ts,
            )
            session.add(settings)
        session.commit()

def fetch_user_facility_ids(user_id: int) -> list[int]:
    with SessionLocal() as session:
        rows = session.execute(
            select(UserFacility.facility_id).where(UserFacility.user_id == user_id)
        ).all()
        return [row[0] for row in rows]

def resolve_user_facility_access(user_email: str, org_id: int | None) -> list[int] | None:
    if is_global_admin():
        return None
    role = current_user_role()
    if role == "admin":
        return None
    user = fetch_user_by_email(user_email)
    if not user or not org_id:
        return []
    return fetch_user_facility_ids(user.id)

def resolve_facility_id(org_id: int | None, raw_id: str | None) -> int | None:
    if not org_id:
        return None
    if raw_id and raw_id.isdigit():
        facility = fetch_facility_for_org(int(raw_id), org_id)
        if facility and facility.status == "active":
            return facility.id
    facilities = fetch_facilities_for_org(org_id)
    if not facilities:
        return None
    return facilities[0].id

def user_can_access_facility(user_email: str, org_id: int | None, facility_id: int | None) -> bool:
    if not facility_id:
        return False
    allowed = resolve_user_facility_access(user_email, org_id)
    if allowed is None:
        return True
    return facility_id in allowed

def assign_user_to_facilities(user_id: int, org_id: int, facility_ids: list[int] | None = None) -> None:
    if not org_id:
        return
    if facility_ids is None:
        facilities = fetch_facilities_for_org(org_id)
        facility_ids = [fac.id for fac in facilities]
    if not facility_ids:
        return
    with SessionLocal() as session:
        for facility_id in facility_ids:
            exists = session.execute(
                select(UserFacility).where(
                    UserFacility.user_id == user_id,
                    UserFacility.facility_id == facility_id
                )
            ).scalar_one_or_none()
            if not exists:
                session.add(UserFacility(user_id=user_id, facility_id=facility_id))
        session.commit()

def normalize_email(value: str) -> str:
    return (value or "").strip().lower()

def validate_password(password: str) -> str | None:
    if len(password) < 8:
        return "Password must be at least 8 characters."
    if not re.search(r"[A-Za-z]", password):
        return "Password must include a letter."
    if not re.search(r"\d", password):
        return "Password must include a number."
    return None

def log_audit(user_email: str, action: str, report_id: int | None = None, meta: dict[str, Any] | None = None, org_id: int | None = None) -> None:
    if not user_email:
        return
    if org_id is None:
        org_id = current_user_org_id()
    with SessionLocal() as session_db:
        entry = AuditLog(
            user_email=user_email,
            org_id=org_id,
            action=action,
            report_id=report_id,
            ts=int(time.time()),
            meta=json.dumps(meta) if meta else None
        )
        session_db.add(entry)
        session_db.commit()

def fetch_user_by_email(email: str) -> User | None:
    if not email:
        return None
    with SessionLocal() as session:
        stmt = select(User).where(User.email == email)
        return session.execute(stmt).scalar_one_or_none()

def create_user(
    email: str,
    name: str,
    password: str | None = None,
    org_id: int | None = None,
    role: str = "reviewer",
    status: str = "pending",
    is_global_admin: int = 0
) -> User:
    with SessionLocal() as session:
        user = User(
            email=email,
            name=name,
            password_hash=generate_password_hash(password) if password else None,
            org_id=org_id,
            role=role,
            status=status,
            is_global_admin=is_global_admin,
            created_at=int(time.time())
        )
        session.add(user)
        session.commit()
        session.refresh(user)
    if org_id and not is_global_admin:
        assign_user_to_facilities(user.id, org_id)
    return user

def get_facility_settings(facility_id: int | None) -> dict[str, Any]:
    defaults = {
        "address": FACILITY_CONFIG.get("address", ""),
        "max_oxygen_lpm_nc": FACILITY_CONFIG.get("capabilities", {}).get("max_oxygen_lpm_nc", 5.0),
        "max_miles": FACILITY_CONFIG.get("geo", {}).get("max_miles", 20),
        "high_cost_threshold_monthly_usd": FACILITY_CONFIG.get("financial", {}).get(
            "high_cost_threshold_monthly_usd", HIGH_COST_THRESHOLD_MONTHLY_USD
        ),
    }
    if not facility_id:
        return defaults
    with SessionLocal() as session:
        settings = session.execute(
            select(FacilitySettings).where(FacilitySettings.facility_id == facility_id)
        ).scalar_one_or_none()
        if not settings:
            return defaults
        return {
            "address": settings.address or defaults["address"],
            "max_oxygen_lpm_nc": settings.max_oxygen_lpm_nc if settings.max_oxygen_lpm_nc is not None else defaults["max_oxygen_lpm_nc"],
            "max_miles": settings.max_miles if settings.max_miles is not None else defaults["max_miles"],
            "high_cost_threshold_monthly_usd": settings.high_cost_threshold_monthly_usd
            if settings.high_cost_threshold_monthly_usd is not None
            else defaults["high_cost_threshold_monthly_usd"],
        }

def facility_address(facility_id: int | None = None) -> str:
    return get_facility_settings(facility_id).get("address", "")

def max_distance_miles(facility_id: int | None = None) -> float:
    return float(get_facility_settings(facility_id).get("max_miles", 20))

def login_required(view_func):
    @wraps(view_func)
    def wrapper(*args, **kwargs):
        if not session.get("user"):
            if request.path.startswith("/analyze"):
                return jsonify({"error": "Authentication required"}), 401
            return redirect(url_for("login_page", next=request.path))
        return view_func(*args, **kwargs)
    return wrapper

def role_required(*roles: str):
    def decorator(view_func):
        @wraps(view_func)
        def wrapper(*args, **kwargs):
            user = session.get("user")
            if not user:
                return redirect(url_for("login_page", next=request.path))
            if not is_global_admin() and current_user_role() not in roles:
                if request.path.startswith("/analyze"):
                    return jsonify({"error": "Insufficient permissions"}), 403
                return jsonify({"error": "Insufficient permissions"}), 403
            return view_func(*args, **kwargs)
        return wrapper
    return decorator

def reauth_required(view_func):
    @wraps(view_func)
    def wrapper(*args, **kwargs):
        if not session.get("user"):
            return redirect(url_for("login_page", next=request.path))
        reauth_at = session.get("reauth_at", 0)
        if time.time() - reauth_at > REAUTH_MAX_AGE_SECONDS:
            session["reauth_next"] = request.path
            return redirect(url_for("reauth"))
        return view_func(*args, **kwargs)
    return wrapper

@app.before_request
def refresh_session_timeout():
    if session.get("user"):
        session.permanent = True

@app.before_request
def enforce_pending_status():
    if not session.get("user"):
        return
    if is_global_admin():
        return
    user_status = current_user_status()
    org_status = current_org_status()
    if user_status == "active" and org_status == "active":
        return
    allowed = {"pending", "logout", "login_page", "login_google", "auth_callback", "signup", "reauth", "reauth_google", "static"}
    if request.endpoint not in allowed:
        return redirect(url_for("pending"))

def current_user_email() -> str:
    user = session.get("user") or {}
    return user.get("email", "unknown")

def current_user_org_id() -> int | None:
    return session.get("org_id")

def current_user_role() -> str:
    return session.get("role", "viewer")

def current_user_status() -> str:
    return session.get("user_status", "pending")

def current_org_status() -> str:
    return session.get("org_status", "pending")

def is_global_admin() -> bool:
    return bool(session.get("is_global_admin"))

@app.context_processor
def inject_nav_context():
    return {
        "nav_user": session.get("user"),
        "nav_role": current_user_role(),
        "nav_is_global_admin": is_global_admin(),
        "nav_home_url": "/admin/org-requests" if is_global_admin() else "/",
        "static_version": STATIC_VERSION,
    }


# -------------------------
# Helpers
# -------------------------
def normalize_pdf_filename(filename: str) -> str:
    root, _ext = os.path.splitext(filename or "upload.pdf")
    root = re.sub(r"[^a-zA-Z0-9._-]+", "_", root).strip("._-")
    if not root:
        root = "upload"
    return f"{root[:80]}.pdf"

def norm_str(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip().lower())

def format_ts_utc(ts: int | float, with_seconds: bool = False) -> str:
    fmt = "%Y-%m-%d %H:%M:%S UTC" if with_seconds else "%Y-%m-%d %H:%M UTC"
    try:
        return datetime.fromtimestamp(ts, tz=timezone.utc).strftime(fmt)
    except (TypeError, ValueError, OSError):
        return "unknown"

def is_unknown(value: str) -> bool:
    return norm_str(value) in UNKNOWN_STRINGS

def normalize_med_name(name: str) -> str:
    s = (name or "").lower().strip()
    s = s.replace("®", "").replace("™", "")
    s = re.sub(r"[^a-z0-9\s\-]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s

def scrub_nonfinite(value: Any) -> Any:
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return None
        return value
    if isinstance(value, dict):
        return {k: scrub_nonfinite(v) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub_nonfinite(v) for v in value]
    return value

def extract_dollar_amounts(text: str) -> list[float]:
    if not text:
        return []
    amounts = []
    for m in re.findall(r"\$\s*([0-9][0-9,]*(?:\.[0-9]+)?)", text):
        try:
            amounts.append(float(m.replace(",", "")))
        except ValueError:
            continue
    return amounts

def default_serpapi_location() -> str:
    if SERPAPI_LOCATION:
        return SERPAPI_LOCATION
    addr = facility_address()
    if not addr:
        return ""
    zip_match = re.search(r"\b\d{5}(?:-\d{4})?\b", addr)
    if zip_match:
        return zip_match.group(0)
    if re.search(r"\bCA\b", addr):
        return "California"
    return addr

def collect_serpapi_texts(data: dict) -> list[str]:
    texts: list[str] = []
    if not isinstance(data, dict):
        return texts

    if SERPAPI_USE_AI_OVERVIEW:
        ai = data.get("ai_overview")
        if isinstance(ai, dict):
            texts.append(ai.get("text", ""))
            sources = ai.get("sources") or []
            if isinstance(sources, list):
                for s in sources:
                    if isinstance(s, dict):
                        texts.append(s.get("snippet", ""))
                        texts.append(s.get("title", ""))
        elif isinstance(ai, list):
            for chunk in ai:
                if isinstance(chunk, dict):
                    texts.append(chunk.get("text", ""))

    answer_box = data.get("answer_box")
    if isinstance(answer_box, dict):
        texts.append(answer_box.get("snippet", ""))
        texts.append(answer_box.get("answer", ""))
        texts.append(answer_box.get("title", ""))
        if isinstance(answer_box.get("list"), list):
            texts.extend([str(v) for v in answer_box.get("list") if v is not None])

    knowledge_graph = data.get("knowledge_graph")
    if isinstance(knowledge_graph, dict):
        texts.append(knowledge_graph.get("description", ""))
        attrs = knowledge_graph.get("attributes")
        if isinstance(attrs, dict):
            texts.extend([str(v) for v in attrs.values() if v is not None])

    for item in (data.get("organic_results") or [])[:SERPAPI_RESULTS]:
        if isinstance(item, dict):
            texts.append(item.get("snippet", ""))
            texts.append(item.get("title", ""))

    return [t for t in texts if t]

def parse_lpm_value(lpm_text: str) -> float | None:
    if not lpm_text:
        return None
    s = norm_str(lpm_text)
    if "unknown" in s or s in ("n/a", "na", "?", "unsure"):
        return None
    if "room air" in s or s == "ra":
        return 0.0
    nums = re.findall(r"\d+(?:\.\d+)?", s)
    if not nums:
        return None
    vals = [float(n) for n in nums]
    return max(vals)

def safe_json_load(s: str) -> dict:
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        return {}

def value_or_unknown(value: Any, allow_empty: bool = False) -> str:
    if value is None:
        return "unknown"
    text = str(value).strip()
    if not text and not allow_empty:
        return "unknown"
    return text

def normalize_risk(value: Any, default: str = "low") -> str:
    val = norm_str(value)
    if val in ("low", "medium", "high"):
        return val
    return default

def normalize_evidence_items(evidence: Any) -> list[dict[str, Any]]:
    if not isinstance(evidence, list) or not evidence:
        return []
    items = []
    for item in evidence:
        if not isinstance(item, dict):
            continue
        quote = (item.get("quote") or "").strip()
        if not quote:
            continue
        source = (item.get("source_field") or "").strip()
        page_raw = item.get("page")
        page = None
        if isinstance(page_raw, int):
            page = page_raw if page_raw >= 0 else None
        else:
            try:
                if page_raw is not None and str(page_raw).strip() != "":
                    parsed = int(page_raw)
                    page = parsed if parsed >= 0 else None
            except (TypeError, ValueError):
                page = None
        items.append({
            "page": page,
            "source_field": source,
            "quote": quote,
        })
    return items

def evidence_items_to_text(items: list[dict[str, Any]]) -> str:
    if not items:
        return "unknown"
    parts = []
    for item in items:
        quote = (item.get("quote") or "").strip()
        if not quote:
            continue
        source = (item.get("source_field") or "").strip()
        page = item.get("page")
        prefix_bits = []
        if source:
            prefix_bits.append(source)
        if page is not None:
            prefix_bits.append(f"p{page}")
        prefix = " ".join(prefix_bits)
        if prefix:
            parts.append(f"{prefix}: {quote}")
        else:
            parts.append(quote)
    return " | ".join(parts) if parts else "unknown"

def evidence_list_to_quote(evidence: Any) -> str:
    return evidence_items_to_text(normalize_evidence_items(evidence))

def evidence_for_field(items: list[dict[str, Any]], *keys: str) -> list[dict[str, Any]]:
    if not items:
        return []
    if not keys:
        return items
    matches = []
    for item in items:
        source = norm_str(item.get("source_field", ""))
        if any(k in source for k in keys):
            matches.append(item)
    return matches if matches else items

def normalize_match_text(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()

def find_textract_matches(report_id: int, quote: str, page_number: int | None = None, limit: int = 6) -> list[dict[str, Any]]:
    norm_quote = normalize_match_text(quote or "")
    if not norm_quote:
        return []
    with ENGINE.connect() as conn:
        if page_number:
            rows = conn.execute(
                text(
                    """
                    SELECT page_number, text, bbox_json
                    FROM report_textract_lines
                    WHERE report_id = :report_id AND page_number = :page_number
                    """
                ),
                {"report_id": report_id, "page_number": page_number},
            ).fetchall()
        else:
            rows = conn.execute(
                text(
                    """
                    SELECT page_number, text, bbox_json
                    FROM report_textract_lines
                    WHERE report_id = :report_id
                    LIMIT 1200
                    """
                ),
                {"report_id": report_id},
            ).fetchall()

    quote_words = set(norm_quote.split())
    scored = []
    for row in rows:
        line_text = row.text or ""
        norm_line = normalize_match_text(line_text)
        if not norm_line:
            continue
        if norm_quote in norm_line or norm_line in norm_quote:
            score = len(norm_line)
        else:
            overlap = len(quote_words.intersection(norm_line.split()))
            score = overlap
        if score <= 0:
            continue
        scored.append((score, row))
    scored.sort(key=lambda item: item[0], reverse=True)
    matches = []
    for _score, row in scored[:limit]:
        matches.append(
            {
                "page_number": row.page_number,
                "text": row.text,
                "bbox": json.loads(row.bbox_json),
            }
        )
    return matches

def extract_pdf_text_pages(pdf_bytes: bytes) -> list[str]:
    try:
        reader = PdfReader(BytesIO(pdf_bytes))
    except Exception as exc:
        app.logger.warning("Failed to read PDF for evidence mapping: %s", exc)
        return []
    pages = []
    for page in reader.pages:
        try:
            pages.append(page.extract_text() or "")
        except Exception:
            pages.append("")
    return pages

def find_page_for_quote(quote: str, pages_norm: list[str]) -> int | None:
    norm_quote = normalize_match_text(quote)
    if not norm_quote or len(norm_quote) < 8:
        return None
    for idx, page_text in enumerate(pages_norm):
        if norm_quote in page_text:
            return idx + 1
    words = norm_quote.split()
    for window in (12, 10, 8, 6):
        if len(words) < window:
            continue
        for i in range(0, len(words) - window + 1):
            snippet = " ".join(words[i:i + window])
            for idx, page_text in enumerate(pages_norm):
                if snippet in page_text:
                    return idx + 1
    return None

def apply_evidence_page_map(data: dict, pdf_bytes: bytes) -> None:
    if not isinstance(data, dict):
        return
    pages = extract_pdf_text_pages(pdf_bytes)
    if not pages:
        return
    pages_norm = [normalize_match_text(p) for p in pages]
    cache: dict[str, int | None] = {}

    def page_for_quote(quote: str) -> int | None:
        norm = normalize_match_text(quote)
        if not norm:
            return None
        if norm in cache:
            return cache[norm]
        page_num = find_page_for_quote(quote, pages_norm)
        cache[norm] = page_num
        return page_num

    def visit(value: Any) -> None:
        if isinstance(value, dict):
            if "quote" in value and "page" in value:
                quote = (value.get("quote") or "").strip()
                if quote:
                    page_num = page_for_quote(quote)
                    if page_num is not None:
                        value["page"] = page_num
            for v in value.values():
                visit(v)
        elif isinstance(value, list):
            for item in value:
                visit(item)

    visit(data)

def upload_pdf_to_s3(pdf_bytes: bytes, filename: str) -> tuple[str | None, str | None]:
    if not S3_BUCKET:
        return None, None
    safe_name = normalize_pdf_filename(filename)
    key = f"{S3_PREFIX}{uuid4().hex}_{safe_name}"
    try:
        S3_CLIENT.upload_fileobj(
            BytesIO(pdf_bytes),
            S3_BUCKET,
            key,
            ExtraArgs={"ContentType": "application/pdf"},
        )
    except Exception:
        app.logger.exception("S3 upload failed")
        return None, None
    return S3_BUCKET, key

def start_textract_job(bucket: str, key: str) -> str | None:
    try:
        resp = TEXTRACT_CLIENT.start_document_analysis(
            DocumentLocation={"S3Object": {"Bucket": bucket, "Name": key}},
            FeatureTypes=["FORMS", "TABLES"],
        )
        return resp.get("JobId")
    except Exception:
        app.logger.exception("Textract start failed")
        return None

def get_textract_blocks(job_id: str):
    next_token = None
    while True:
        kwargs = {"JobId": job_id}
        if next_token:
            kwargs["NextToken"] = next_token
        resp = TEXTRACT_CLIENT.get_document_analysis(**kwargs)
        for block in resp.get("Blocks", []):
            yield block
        next_token = resp.get("NextToken")
        if not next_token:
            break

def ingest_textract_lines(report_id: int, blocks: list[dict[str, Any]]) -> None:
    rows = []
    for block in blocks:
        if block.get("BlockType") != "LINE":
            continue
        page_num = int(block.get("Page", 1))
        bbox = block.get("Geometry", {}).get("BoundingBox")
        text_val = (block.get("Text") or "").strip()
        if not text_val or not bbox:
            continue
        rows.append(
            {
                "report_id": report_id,
                "page_number": page_num,
                "text": text_val,
                "bbox_json": json.dumps(
                    {
                        "left": float(bbox["Left"]),
                        "top": float(bbox["Top"]),
                        "width": float(bbox["Width"]),
                        "height": float(bbox["Height"]),
                    }
                ),
            }
        )
    if not rows:
        return
    with ENGINE.begin() as conn:
        conn.execute(
            text("DELETE FROM report_textract_lines WHERE report_id = :report_id"),
            {"report_id": report_id},
        )
        conn.execute(
            text(
                """
                INSERT INTO report_textract_lines (report_id, page_number, text, bbox_json)
                VALUES (:report_id, :page_number, :text, :bbox_json)
                """
            ),
            rows,
        )

def poll_textract_and_ingest(report_id: int, job_id: str) -> None:
    update_report_textract(report_id, textract_status="processing", textract_job_id=job_id)
    while True:
        resp = TEXTRACT_CLIENT.get_document_analysis(JobId=job_id, MaxResults=1)
        status = resp.get("JobStatus")
        if status in ("SUCCEEDED", "FAILED", "PARTIAL_SUCCESS"):
            break
        time.sleep(2)

    if status != "SUCCEEDED":
        update_report_textract(report_id, textract_status="failed", textract_error=status)
        return

    blocks = list(get_textract_blocks(job_id))
    ingest_textract_lines(report_id, blocks)
    update_report_textract(report_id, textract_status="ready", textract_error=None)

def start_textract_background(report_id: int, job_id: str) -> None:
    thread = threading.Thread(target=poll_textract_and_ingest, args=(report_id, job_id), daemon=True)
    thread.start()

def coerce_meds_only_items(items: Any) -> list[dict[str, Any]]:
    if not isinstance(items, list):
        return []
    normalized = []
    for item in items:
        if not isinstance(item, dict):
            continue
        name = item.get("name_raw") or item.get("name") or "unknown"
        normalized.append({
            "name": value_or_unknown(name),
            "dose": value_or_unknown(item.get("dose")),
            "frequency": value_or_unknown(item.get("frequency")),
            "route": value_or_unknown(item.get("route")),
            "high_cost_risk": "low",
            "complexity": "low",
            "notes": "",
            "evidence_quote": evidence_list_to_quote(item.get("evidence")),
        })
    return normalized

def is_inactive_med_text(text: str) -> bool:
    if not text:
        return False
    normalized = norm_str(text)
    for phrase in INACTIVE_MED_PHRASES:
        if phrase in normalized:
            return True
    for term in INACTIVE_MED_TERMS:
        if re.search(rf"\\b{re.escape(term)}\\b", normalized):
            return True
    return False

def filter_inactive_medications(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    filtered = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        text = " ".join([
            item.get("name", ""),
            item.get("dose", ""),
            item.get("frequency", ""),
            item.get("route", ""),
            item.get("notes", ""),
            item.get("evidence_quote", ""),
        ])
        if is_inactive_med_text(text):
            continue
        filtered.append(item)
    return filtered

def filter_inactive_iv_medications(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    filtered = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        text = " ".join([
            item.get("name", ""),
            item.get("frequency", ""),
            item.get("evidence_quote", ""),
        ])
        if is_inactive_med_text(text):
            continue
        filtered.append(item)
    return filtered

def remove_inactive_medications(data: dict) -> None:
    meds = data.get("medications")
    if isinstance(meds, list):
        data["medications"] = filter_inactive_medications(meds)
    iv_meds = data.get("iv_medications")
    if isinstance(iv_meds, list):
        data["iv_medications"] = filter_inactive_iv_medications(iv_meds)

def coerce_analysis_payload(data: dict) -> dict:
    if not isinstance(data, dict):
        return {}
    pdx = data.get("patient_demographics", {})
    if not isinstance(pdx, dict) or "evidence" not in pdx:
        return data

    v1 = dict(data)
    pdx_evidence = normalize_evidence_items(pdx.get("evidence"))
    v1["patient_demographics"] = {
        "name": value_or_unknown(pdx.get("name")),
        "name_evidence": evidence_for_field(pdx_evidence, "name"),
        "gender": value_or_unknown(pdx.get("gender")),
        "gender_evidence": evidence_for_field(pdx_evidence, "gender", "sex"),
        "age": pdx.get("age"),
        "age_evidence": evidence_for_field(pdx_evidence, "age", "dob", "date of birth"),
        "height": value_or_unknown(pdx.get("height")),
        "height_evidence": evidence_for_field(pdx_evidence, "height"),
        "weight": value_or_unknown(pdx.get("weight")),
        "weight_evidence": evidence_for_field(pdx_evidence, "weight"),
        "evidence_quote": evidence_items_to_text(pdx_evidence),
        "evidence_items": pdx_evidence,
    }

    qs = data.get("medicare_qualifying_stay", {}) or {}
    qs_evidence = normalize_evidence_items(qs.get("evidence"))
    v1["medicare_qualifying_stay"] = {
        "qualifying_stay": value_or_unknown(qs.get("qualifying_stay")),
        "qualifying_stay_evidence": evidence_for_field(qs_evidence, "qualifying", "inpatient", "midnight"),
        "inpatient_midnights": qs.get("inpatient_midnights"),
        "inpatient_midnights_evidence": evidence_for_field(qs_evidence, "inpatient", "midnight"),
        "notes": value_or_unknown(qs.get("notes"), allow_empty=True),
        "notes_evidence": evidence_for_field(qs_evidence, "notes"),
        "evidence_quote": evidence_items_to_text(qs_evidence),
        "evidence_items": qs_evidence,
    }

    addr = data.get("address", {}) or {}
    addr_evidence = normalize_evidence_items(addr.get("evidence"))
    v1["address"] = {
        "raw": value_or_unknown(addr.get("raw")),
        "raw_evidence": evidence_for_field(addr_evidence, "address"),
        "evidence_quote": evidence_items_to_text(addr_evidence),
        "evidence_items": addr_evidence,
    }

    hosp = data.get("referring_hospital", {}) or {}
    hosp_evidence = normalize_evidence_items(hosp.get("evidence"))
    v1["referring_hospital"] = {
        "name": value_or_unknown(hosp.get("name")),
        "name_evidence": evidence_for_field(hosp_evidence, "hospital", "facility"),
        "evidence_quote": evidence_items_to_text(hosp_evidence),
        "evidence_items": hosp_evidence,
    }

    pay = data.get("payors", {}) or {}
    pay_primary_evidence = normalize_evidence_items(pay.get("primary_evidence"))
    pay_secondary_evidence = normalize_evidence_items(pay.get("secondary_evidence"))
    v1["payors"] = {
        "primary": value_or_unknown(pay.get("primary")),
        "primary_evidence": pay_primary_evidence,
        "primary_source_field": value_or_unknown(pay.get("primary_source_field")),
        "primary_source_field_evidence": pay_primary_evidence,
        "primary_evidence_quote": evidence_items_to_text(pay_primary_evidence),
        "secondary": value_or_unknown(pay.get("secondary")),
        "secondary_evidence": pay_secondary_evidence,
        "secondary_source_field": value_or_unknown(pay.get("secondary_source_field")),
        "secondary_source_field_evidence": pay_secondary_evidence,
        "secondary_evidence_quote": evidence_items_to_text(pay_secondary_evidence),
    }

    primary_dx = data.get("primary_diagnosis", {}) or {}
    primary_dx_evidence = normalize_evidence_items(primary_dx.get("evidence"))
    v1["primary_diagnosis"] = {
        "diagnosis": value_or_unknown(primary_dx.get("diagnosis")),
        "diagnosis_evidence": evidence_for_field(primary_dx_evidence, "diagnosis", "primary"),
        "evidence_quote": evidence_items_to_text(primary_dx_evidence),
        "evidence_items": primary_dx_evidence,
    }

    secondary_dx = data.get("secondary_diagnoses", {}) or {}
    secondary_dx_evidence = normalize_evidence_items(secondary_dx.get("evidence"))
    v1["secondary_diagnoses"] = {
        "items": secondary_dx.get("items") or [],
        "items_evidence": secondary_dx_evidence,
        "evidence_quote": evidence_items_to_text(secondary_dx_evidence),
        "evidence_items": secondary_dx_evidence,
    }

    mental = data.get("mental_status", {}) or {}
    mental_evidence = normalize_evidence_items(mental.get("evidence"))
    v1["mental_status"] = {
        "summary": value_or_unknown(mental.get("summary")),
        "summary_evidence": evidence_for_field(mental_evidence, "mental", "orientation", "status"),
        "evidence_quote": evidence_items_to_text(mental_evidence),
        "evidence_items": mental_evidence,
    }

    cog = data.get("cognition", {}) or {}
    cog_evidence = normalize_evidence_items(cog.get("evidence"))
    v1["cognition"] = {
        "ao_x": value_or_unknown(cog.get("ao_x")),
        "ao_x_evidence": evidence_for_field(cog_evidence, "ao", "orientation"),
        "capacity_concerns": value_or_unknown(cog.get("capacity_concerns")),
        "capacity_concerns_evidence": evidence_for_field(cog_evidence, "capacity"),
        "dpoa_present": value_or_unknown(cog.get("dpoa_present")),
        "dpoa_present_evidence": evidence_for_field(cog_evidence, "dpoa"),
        "decision_maker": value_or_unknown(cog.get("decision_maker")),
        "decision_maker_evidence": evidence_for_field(cog_evidence, "decision maker"),
        "evidence_quote": evidence_items_to_text(cog_evidence),
        "evidence_items": cog_evidence,
    }

    social = data.get("social_risk", {}) or {}
    social_evidence = normalize_evidence_items(social.get("evidence"))
    v1["social_risk"] = {
        "homelessness": value_or_unknown(social.get("homelessness")),
        "homelessness_evidence": evidence_for_field(social_evidence, "homeless"),
        "hoarding": value_or_unknown(social.get("hoarding")),
        "hoarding_evidence": evidence_for_field(social_evidence, "hoarding"),
        "aps_open_case": value_or_unknown(social.get("aps_open_case")),
        "aps_open_case_evidence": evidence_for_field(social_evidence, "aps"),
        "caregiver_support": value_or_unknown(social.get("caregiver_support")),
        "caregiver_support_evidence": evidence_for_field(social_evidence, "caregiver"),
        "home_safety_concerns": value_or_unknown(social.get("home_safety_concerns")),
        "home_safety_concerns_evidence": evidence_for_field(social_evidence, "home", "safety"),
        "psychosocial_notes": value_or_unknown(social.get("psychosocial_notes")),
        "psychosocial_notes_evidence": evidence_for_field(social_evidence, "psychosocial", "notes"),
        "evidence_quote": evidence_items_to_text(social_evidence),
        "evidence_items": social_evidence,
    }

    onc = data.get("oncology", {}) or {}
    onc_evidence = normalize_evidence_items(onc.get("evidence"))
    v1["oncology"] = {
        "history_of_cancer": value_or_unknown(onc.get("history_of_cancer")),
        "history_of_cancer_evidence": evidence_for_field(onc_evidence, "cancer", "history"),
        "active_chemo": value_or_unknown(onc.get("active_chemo")),
        "active_chemo_evidence": evidence_for_field(onc_evidence, "chemo"),
        "active_radiation": value_or_unknown(onc.get("active_radiation")),
        "active_radiation_evidence": evidence_for_field(onc_evidence, "radiation"),
        "oncology_meds": onc.get("oncology_meds") or [],
        "oncology_meds_evidence": onc_evidence,
        "evidence_quote": evidence_items_to_text(onc_evidence),
        "evidence_items": onc_evidence,
    }

    oxy = data.get("oxygen_dependency", {}) or {}
    oxy_evidence = normalize_evidence_items(oxy.get("evidence"))
    v1["oxygen_dependency"] = {
        "uses_oxygen": value_or_unknown(oxy.get("uses_oxygen")),
        "uses_oxygen_evidence": evidence_for_field(oxy_evidence, "oxygen"),
        "liters_per_min": value_or_unknown(oxy.get("liters_per_min")),
        "liters_per_min_evidence": evidence_for_field(oxy_evidence, "lpm", "liters"),
        "delivery_method": value_or_unknown(oxy.get("delivery_method")),
        "delivery_method_evidence": evidence_for_field(oxy_evidence, "delivery", "nasal"),
        "cpap_or_bipap": value_or_unknown(oxy.get("cpap_or_bipap")),
        "cpap_or_bipap_evidence": evidence_for_field(oxy_evidence, "cpap", "bipap"),
        "evidence_quote": evidence_items_to_text(oxy_evidence),
        "evidence_items": oxy_evidence,
    }

    allergies = data.get("allergies", {}) or {}
    allergy_items = []
    for item in (allergies.get("items") or []):
        if not isinstance(item, dict):
            continue
        item_evidence = normalize_evidence_items(item.get("evidence"))
        allergy_items.append({
            "allergen": value_or_unknown(item.get("allergen")),
            "reaction": value_or_unknown(item.get("reaction")),
            "severity": normalize_risk(item.get("severity")),
            "allergen_evidence": evidence_for_field(item_evidence, "allergen", "allergy"),
            "reaction_evidence": evidence_for_field(item_evidence, "reaction"),
            "severity_evidence": evidence_for_field(item_evidence, "severity"),
            "evidence_quote": evidence_items_to_text(item_evidence),
            "evidence_items": item_evidence,
        })
    v1["allergies"] = allergy_items

    diet = data.get("diet", {}) or {}
    diet_evidence = normalize_evidence_items(diet.get("evidence"))
    v1["diet"] = {
        "diet_order": value_or_unknown(diet.get("diet_order")),
        "diet_order_evidence": evidence_for_field(diet_evidence, "diet"),
        "texture_or_consistency": value_or_unknown(diet.get("texture_or_consistency")),
        "texture_or_consistency_evidence": evidence_for_field(diet_evidence, "texture", "consistency"),
        "feeding_assistance": value_or_unknown(diet.get("feeding_assistance")),
        "feeding_assistance_evidence": evidence_for_field(diet_evidence, "feeding"),
        "evidence_quote": evidence_items_to_text(diet_evidence),
        "evidence_items": diet_evidence,
    }

    polst = data.get("polst_advance_directives", {}) or {}
    polst_evidence = normalize_evidence_items(polst.get("evidence"))
    v1["polst_advance_directives"] = {
        "code_status": value_or_unknown(polst.get("code_status")),
        "code_status_evidence": evidence_for_field(polst_evidence, "code status"),
        "polst_present": value_or_unknown(polst.get("polst_present")),
        "polst_present_evidence": evidence_for_field(polst_evidence, "polst"),
        "advance_directive": value_or_unknown(polst.get("advance_directive")),
        "advance_directive_evidence": evidence_for_field(polst_evidence, "advance"),
        "healthcare_decision_maker": value_or_unknown(polst.get("healthcare_decision_maker")),
        "healthcare_decision_maker_evidence": evidence_for_field(polst_evidence, "decision maker", "healthcare"),
        "evidence_quote": evidence_items_to_text(polst_evidence),
        "evidence_items": polst_evidence,
    }

    tubes = data.get("tubes", {}) or {}
    tubes_evidence = normalize_evidence_items(tubes.get("evidence"))
    v1["tubes"] = {
        "ng_tube": value_or_unknown(tubes.get("ng_tube")),
        "ng_tube_evidence": evidence_for_field(tubes_evidence, "ng", "nasogastric"),
        "og_tube": value_or_unknown(tubes.get("og_tube")),
        "og_tube_evidence": evidence_for_field(tubes_evidence, "og", "orogastric"),
        "g_tube": value_or_unknown(tubes.get("g_tube")),
        "g_tube_evidence": evidence_for_field(tubes_evidence, "g-tube", "g tube", "peg"),
        "other_devices": value_or_unknown(tubes.get("other_devices")),
        "other_devices_evidence": evidence_for_field(tubes_evidence, "device"),
        "evidence_quote": evidence_items_to_text(tubes_evidence),
        "evidence_items": tubes_evidence,
    }

    dialysis = data.get("dialysis", {}) or {}
    dialysis_evidence = normalize_evidence_items(dialysis.get("evidence"))
    v1["dialysis"] = {
        "requires_dialysis": value_or_unknown(dialysis.get("requires_dialysis")),
        "requires_dialysis_evidence": evidence_for_field(dialysis_evidence, "dialysis"),
        "dialysis_type": value_or_unknown(dialysis.get("dialysis_type")),
        "dialysis_type_evidence": evidence_for_field(dialysis_evidence, "type"),
        "frequency": value_or_unknown(dialysis.get("frequency")),
        "frequency_evidence": evidence_for_field(dialysis_evidence, "frequency"),
        "access_site": dialysis.get("access_site") or [],
        "access_site_evidence": dialysis_evidence,
        "dialysis_location": value_or_unknown(dialysis.get("dialysis_location")),
        "dialysis_location_evidence": evidence_for_field(dialysis_evidence, "location"),
        "transport_required": value_or_unknown(dialysis.get("transport_required")),
        "transport_required_evidence": evidence_for_field(dialysis_evidence, "transport"),
        "special_considerations": value_or_unknown(dialysis.get("special_considerations")),
        "special_considerations_evidence": evidence_for_field(dialysis_evidence, "considerations", "notes"),
        "evidence_quote": evidence_items_to_text(dialysis_evidence),
        "evidence_items": dialysis_evidence,
    }

    wounds = data.get("wound_management", {}) or {}
    wound_evidence = normalize_evidence_items(wounds.get("evidence"))
    v1["wound_management"] = {
        "has_active_wounds": value_or_unknown(wounds.get("has_active_wounds")),
        "has_active_wounds_evidence": evidence_for_field(wound_evidence, "wound"),
        "pressure_ulcer": value_or_unknown(wounds.get("pressure_ulcer")),
        "pressure_ulcer_evidence": evidence_for_field(wound_evidence, "pressure", "ulcer"),
        "pressure_ulcer_stage": value_or_unknown(wounds.get("pressure_ulcer_stage")),
        "pressure_ulcer_stage_evidence": evidence_for_field(wound_evidence, "stage"),
        "pressure_ulcer_stage2_count": wounds.get("pressure_ulcer_stage2_count"),
        "pressure_ulcer_stage2_count_evidence": evidence_for_field(wound_evidence, "stage 2"),
        "other_wound_types": wounds.get("other_wound_types") or [],
        "other_wound_types_evidence": wound_evidence,
        "lal_recommended": value_or_unknown(wounds.get("lal_recommended")),
        "lal_recommended_evidence": evidence_for_field(wound_evidence, "lal"),
        "evidence_quote": evidence_items_to_text(wound_evidence),
        "evidence_items": wound_evidence,
    }

    therapy = data.get("therapy_needs", {}) or {}
    therapy_evidence = normalize_evidence_items(therapy.get("evidence"))
    v1["therapy_needs"] = {
        "pt": value_or_unknown(therapy.get("pt")),
        "pt_evidence": evidence_for_field(therapy_evidence, "pt"),
        "ot": value_or_unknown(therapy.get("ot")),
        "ot_evidence": evidence_for_field(therapy_evidence, "ot"),
        "st": value_or_unknown(therapy.get("st")),
        "st_evidence": evidence_for_field(therapy_evidence, "st"),
        "pt_function_level": value_or_unknown(therapy.get("pt_function_level")),
        "pt_function_level_evidence": evidence_for_field(therapy_evidence, "pt", "function"),
        "ot_function_level": value_or_unknown(therapy.get("ot_function_level")),
        "ot_function_level_evidence": evidence_for_field(therapy_evidence, "ot", "function"),
        "st_function_level": value_or_unknown(therapy.get("st_function_level")),
        "st_function_level_evidence": evidence_for_field(therapy_evidence, "st", "function"),
        "participation": value_or_unknown(therapy.get("participation")),
        "participation_evidence": evidence_for_field(therapy_evidence, "participation"),
        "reason_for_snf": value_or_unknown(therapy.get("reason_for_snf")),
        "reason_for_snf_evidence": evidence_for_field(therapy_evidence, "reason"),
        "evidence_quote": evidence_items_to_text(therapy_evidence),
        "evidence_items": therapy_evidence,
    }

    fall = data.get("fall_risk", {}) or {}
    fall_evidence = normalize_evidence_items(fall.get("evidence"))
    v1["fall_risk"] = {
        "status": value_or_unknown(fall.get("status")),
        "status_evidence": evidence_for_field(fall_evidence, "fall"),
        "details": value_or_unknown(fall.get("details")),
        "details_evidence": evidence_for_field(fall_evidence, "details"),
        "assist_device": value_or_unknown(fall.get("assist_device")),
        "assist_device_evidence": evidence_for_field(fall_evidence, "assist", "device"),
        "recent_falls_last_3_months": value_or_unknown(fall.get("recent_falls_last_3_months")),
        "recent_falls_last_3_months_evidence": evidence_for_field(fall_evidence, "falls", "3 month"),
        "injury_from_fall": value_or_unknown(fall.get("injury_from_fall")),
        "injury_from_fall_evidence": evidence_for_field(fall_evidence, "injury"),
        "implied_fall_evidence": fall.get("implied_fall_evidence") or [],
        "implied_fall_evidence_items": fall_evidence,
        "evidence_quote": evidence_items_to_text(fall_evidence),
        "evidence_items": fall_evidence,
    }

    dme = data.get("dme", {}) or {}
    dme_evidence = normalize_evidence_items(dme.get("evidence"))
    v1["dme"] = {
        "current_dme": dme.get("current_dme") or [],
        "current_dme_evidence": dme_evidence,
        "needs_dme_at_snf": dme.get("needs_dme_at_snf") or [],
        "needs_dme_at_snf_evidence": dme_evidence,
        "evidence_quote": evidence_items_to_text(dme_evidence),
        "evidence_items": dme_evidence,
    }

    labs = data.get("recent_labs_summary", {}) or {}
    labs_evidence = normalize_evidence_items(labs.get("evidence"))
    v1["recent_labs_summary"] = {
        "summary": value_or_unknown(labs.get("summary")),
        "summary_evidence": evidence_for_field(labs_evidence, "lab"),
        "evidence_quote": evidence_items_to_text(labs_evidence),
        "evidence_items": labs_evidence,
    }

    surg = data.get("recent_surgical_history", {}) or {}
    surg_evidence = normalize_evidence_items(surg.get("evidence"))
    v1["recent_surgical_history"] = {
        "summary": value_or_unknown(surg.get("summary")),
        "summary_evidence": evidence_for_field(surg_evidence, "surg", "surgery"),
        "evidence_quote": evidence_items_to_text(surg_evidence),
        "evidence_items": surg_evidence,
    }

    meds_block = data.get("medications")
    if isinstance(meds_block, dict):
        meds_items = meds_block.get("items") or []
    else:
        meds_items = meds_block or []
    normalized_meds = []
    for item in meds_items:
        if not isinstance(item, dict):
            continue
        med_evidence = normalize_evidence_items(item.get("evidence"))
        normalized_meds.append({
            "name": value_or_unknown(item.get("name")),
            "dose": value_or_unknown(item.get("dose")),
            "frequency": value_or_unknown(item.get("frequency")),
            "route": value_or_unknown(item.get("route")),
            "high_cost_risk": normalize_risk(item.get("high_cost_risk")),
            "complexity": normalize_risk(item.get("complexity")),
            "notes": value_or_unknown(item.get("notes"), allow_empty=True),
            "name_evidence": evidence_for_field(med_evidence, "name"),
            "dose_evidence": evidence_for_field(med_evidence, "dose"),
            "frequency_evidence": evidence_for_field(med_evidence, "frequency"),
            "route_evidence": evidence_for_field(med_evidence, "route"),
            "notes_evidence": evidence_for_field(med_evidence, "notes"),
            "evidence_quote": evidence_items_to_text(med_evidence),
            "evidence_items": med_evidence,
        })
    v1["medications"] = normalized_meds

    iv_meds = data.get("iv_medications", {}) or {}
    iv_items = []
    for item in (iv_meds.get("items") or []):
        if not isinstance(item, dict):
            continue
        iv_evidence = normalize_evidence_items(item.get("evidence"))
        iv_items.append({
            "name": value_or_unknown(item.get("name")),
            "frequency": value_or_unknown(item.get("frequency")),
            "duration_days": item.get("duration_days"),
            "name_evidence": evidence_for_field(iv_evidence, "name"),
            "frequency_evidence": evidence_for_field(iv_evidence, "frequency"),
            "duration_days_evidence": evidence_for_field(iv_evidence, "duration", "days"),
            "evidence_quote": evidence_items_to_text(iv_evidence),
            "evidence_items": iv_evidence,
        })
    v1["iv_medications"] = iv_items

    hazards = data.get("hazards", {}) or {}
    hazard_items = []
    for item in (hazards.get("items") or []):
        if not isinstance(item, dict):
            continue
        hazard_evidence = normalize_evidence_items(item.get("evidence"))
        hazard_items.append({
            "hazard": value_or_unknown(item.get("hazard")),
            "severity": normalize_risk(item.get("severity")),
            "hazard_evidence": evidence_for_field(hazard_evidence, "hazard"),
            "severity_evidence": evidence_for_field(hazard_evidence, "severity"),
            "evidence_quote": evidence_items_to_text(hazard_evidence),
            "evidence_items": hazard_evidence,
        })
    v1["hazards"] = hazard_items

    return v1

# -------------------------
# Extraction schema (matches your v1 framework)
# -------------------------
ANALYSIS_SCHEMA_V2 = {
    "name": "snf_admissions_review_v2_framework",
    "schema": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            # -------------------------
            # Core decision outputs
            # -------------------------
            "decision": {"type": "string", "enum": ["accept", "decline", "needs_review"]},
            "score_0_100": {"type": "integer", "minimum": 0, "maximum": 100},
            "one_sentence_summary": {"type": "string"},
            "confidence_0_1": {"type": "number", "minimum": 0, "maximum": 1},

            # -------------------------
            # Data quality / provenance
            # -------------------------
            "data_quality": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "overall_confidence_0_1": {"type": "number", "minimum": 0, "maximum": 1},
                    "conflicts": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "field": {"type": "string"},  # e.g., "patient_demographics.gender"
                                "values_observed": {"type": "array", "items": {"type": "string"}},
                                "notes": {"type": "string"},
                                "evidence": {
                                    "type": "array",
                                    "items": {
                                        "type": "object",
                                        "additionalProperties": False,
                                        "properties": {
                                            "page": {"type": ["integer", "null"], "minimum": 0},
                                            "source_field": {"type": "string"},  # e.g., "header", "H&P", "facesheet"
                                            "quote": {"type": "string"}
                                        },
                                        "required": ["page", "source_field", "quote"]
                                    }
                                }
                            },
                            "required": ["field", "values_observed", "notes", "evidence"]
                        }
                    },
                    "missing_sections": {"type": "array", "items": {"type": "string"}},
                    "hallucination_risks": {"type": "array", "items": {"type": "string"}}
                },
                "required": ["overall_confidence_0_1", "conflicts", "missing_sections", "hallucination_risks"]
            },

            # -------------------------
            # Common evidence object
            # -------------------------
            # Use this pattern everywhere: evidence[] with optional page numbers.
            # "status" removes hallucination pressure.
            # -------------------------

            "patient_demographics": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "status": {"type": "string", "enum": ["present", "unclear", "not_mentioned"]},
                    "name": {"type": ["string", "null"]},
                    "gender": {"type": ["string", "null"]},
                    "age": {"type": ["integer", "null"], "minimum": 0, "maximum": 130},
                    "height": {"type": ["string", "null"]},
                    "weight": {"type": ["string", "null"]},
                    "evidence": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "page": {"type": ["integer", "null"], "minimum": 0},
                                "source_field": {"type": "string"},
                                "quote": {"type": "string"}
                            },
                            "required": ["page", "source_field", "quote"]
                        }
                    }
                },
                "required": ["status", "name", "gender", "age", "height", "weight", "evidence"]
            },

            "medicare_qualifying_stay": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "status": {"type": "string", "enum": ["present", "unclear", "not_mentioned"]},
                    "qualifying_stay": {"type": ["string", "null"], "enum": ["yes", "no", "unknown", None]},
                    "inpatient_midnights": {"type": ["integer", "null"], "minimum": 0, "maximum": 60},
                    "notes": {"type": ["string", "null"]},
                    "evidence": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "page": {"type": ["integer", "null"], "minimum": 0},
                                "source_field": {"type": "string"},
                                "quote": {"type": "string"}
                            },
                            "required": ["page", "source_field", "quote"]
                        }
                    }
                },
                "required": ["status", "qualifying_stay", "inpatient_midnights", "notes", "evidence"]
            },

            "address": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "status": {"type": "string", "enum": ["present", "unclear", "not_mentioned"]},
                    "raw": {"type": ["string", "null"]},
                    "evidence": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "page": {"type": ["integer", "null"], "minimum": 0},
                                "source_field": {"type": "string"},
                                "quote": {"type": "string"}
                            },
                            "required": ["page", "source_field", "quote"]
                        }
                    }
                },
                "required": ["status", "raw", "evidence"]
            },

            "referring_hospital": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "status": {"type": "string", "enum": ["present", "unclear", "not_mentioned"]},
                    "name": {"type": ["string", "null"]},
                    "evidence": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "page": {"type": ["integer", "null"], "minimum": 0},
                                "source_field": {"type": "string"},
                                "quote": {"type": "string"}
                            },
                            "required": ["page", "source_field", "quote"]
                        }
                    }
                },
                "required": ["status", "name", "evidence"]
            },

            "payors": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "status": {"type": "string", "enum": ["present", "unclear", "not_mentioned"]},
                    "primary": {"type": ["string", "null"]},
                    "primary_source_field": {"type": ["string", "null"]},
                    "primary_evidence": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "page": {"type": ["integer", "null"], "minimum": 0},
                                "source_field": {"type": "string"},
                                "quote": {"type": "string"}
                            },
                            "required": ["page", "source_field", "quote"]
                        }
                    },
                    "secondary": {"type": ["string", "null"]},
                    "secondary_source_field": {"type": ["string", "null"]},
                    "secondary_evidence": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "page": {"type": ["integer", "null"], "minimum": 0},
                                "source_field": {"type": "string"},
                                "quote": {"type": "string"}
                            },
                            "required": ["page", "source_field", "quote"]
                        }
                    }
                },
                "required": [
                    "status",
                    "primary", "primary_source_field", "primary_evidence",
                    "secondary", "secondary_source_field", "secondary_evidence"
                ]
            },

            "primary_diagnosis": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "status": {"type": "string", "enum": ["present", "unclear", "not_mentioned"]},
                    "diagnosis": {"type": ["string", "null"]},
                    "evidence": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "page": {"type": ["integer", "null"], "minimum": 0},
                                "source_field": {"type": "string"},
                                "quote": {"type": "string"}
                            },
                            "required": ["page", "source_field", "quote"]
                        }
                    }
                },
                "required": ["status", "diagnosis", "evidence"]
            },

            "secondary_diagnoses": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "status": {"type": "string", "enum": ["present", "unclear", "not_mentioned"]},
                    "items": {"type": "array", "items": {"type": "string"}},
                    "evidence": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "page": {"type": ["integer", "null"], "minimum": 0},
                                "source_field": {"type": "string"},
                                "quote": {"type": "string"}
                            },
                            "required": ["page", "source_field", "quote"]
                        }
                    }
                },
                "required": ["status", "items", "evidence"]
            },

            "mental_status": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "status": {"type": "string", "enum": ["present", "unclear", "not_mentioned"]},
                    "summary": {"type": ["string", "null"]},
                    "evidence": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "page": {"type": ["integer", "null"], "minimum": 0},
                                "source_field": {"type": "string"},
                                "quote": {"type": "string"}
                            },
                            "required": ["page", "source_field", "quote"]
                        }
                    }
                },
                "required": ["status", "summary", "evidence"]
            },

            "cognition": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "status": {"type": "string", "enum": ["present", "unclear", "not_mentioned"]},
                    "ao_x": {"type": ["string", "null"]},
                    "capacity_concerns": {"type": ["string", "null"]},
                    "dpoa_present": {"type": ["string", "null"]},
                    "decision_maker": {"type": ["string", "null"]},
                    "evidence": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "page": {"type": ["integer", "null"], "minimum": 0},
                                "source_field": {"type": "string"},
                                "quote": {"type": "string"}
                            },
                            "required": ["page", "source_field", "quote"]
                        }
                    }
                },
                "required": ["status", "ao_x", "capacity_concerns", "dpoa_present", "decision_maker", "evidence"]
            },

            "social_risk": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "status": {"type": "string", "enum": ["present", "unclear", "not_mentioned"]},
                    "homelessness": {"type": ["string", "null"]},
                    "hoarding": {"type": ["string", "null"]},
                    "aps_open_case": {"type": ["string", "null"]},
                    "caregiver_support": {"type": ["string", "null"]},
                    "home_safety_concerns": {"type": ["string", "null"]},
                    "psychosocial_notes": {"type": ["string", "null"]},
                    "evidence": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "page": {"type": ["integer", "null"], "minimum": 0},
                                "source_field": {"type": "string"},
                                "quote": {"type": "string"}
                            },
                            "required": ["page", "source_field", "quote"]
                        }
                    }
                },
                "required": [
                    "status",
                    "homelessness", "hoarding", "aps_open_case",
                    "caregiver_support", "home_safety_concerns",
                    "psychosocial_notes", "evidence"
                ]
            },

            "oncology": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "status": {"type": "string", "enum": ["present", "unclear", "not_mentioned"]},
                    "history_of_cancer": {"type": ["string", "null"]},
                    "active_chemo": {"type": ["string", "null"]},
                    "active_radiation": {"type": ["string", "null"]},
                    "oncology_meds": {"type": "array", "items": {"type": "string"}},
                    "evidence": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "page": {"type": ["integer", "null"], "minimum": 0},
                                "source_field": {"type": "string"},
                                "quote": {"type": "string"}
                            },
                            "required": ["page", "source_field", "quote"]
                        }
                    }
                },
                "required": ["status", "history_of_cancer", "active_chemo", "active_radiation", "oncology_meds", "evidence"]
            },

            "oxygen_dependency": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "status": {"type": "string", "enum": ["present", "unclear", "not_mentioned"]},
                    "uses_oxygen": {"type": ["string", "null"]},
                    "liters_per_min": {"type": ["string", "null"]},
                    "delivery_method": {"type": ["string", "null"]},
                    "cpap_or_bipap": {"type": ["string", "null"]},
                    "evidence": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "page": {"type": ["integer", "null"], "minimum": 0},
                                "source_field": {"type": "string"},
                                "quote": {"type": "string"}
                            },
                            "required": ["page", "source_field", "quote"]
                        }
                    }
                },
                "required": ["status", "uses_oxygen", "liters_per_min", "delivery_method", "cpap_or_bipap", "evidence"]
            },

            "allergies": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "status": {"type": "string", "enum": ["present", "unclear", "not_mentioned"]},
                    "items": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "allergen": {"type": "string"},
                                "reaction": {"type": "string"},
                                "severity": {"type": "string", "enum": ["low", "medium", "high"]},
                                "evidence": {
                                    "type": "array",
                                    "items": {
                                        "type": "object",
                                        "additionalProperties": False,
                                        "properties": {
                                            "page": {"type": ["integer", "null"], "minimum": 0},
                                            "source_field": {"type": "string"},
                                            "quote": {"type": "string"}
                                        },
                                        "required": ["page", "source_field", "quote"]
                                    }
                                }
                            },
                            "required": ["allergen", "reaction", "severity", "evidence"]
                        }
                    }
                },
                "required": ["status", "items"]
            },

            "diet": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "status": {"type": "string", "enum": ["present", "unclear", "not_mentioned"]},
                    "diet_order": {"type": ["string", "null"]},
                    "texture_or_consistency": {"type": ["string", "null"]},
                    "feeding_assistance": {"type": ["string", "null"]},
                    "evidence": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "page": {"type": ["integer", "null"], "minimum": 0},
                                "source_field": {"type": "string"},
                                "quote": {"type": "string"}
                            },
                            "required": ["page", "source_field", "quote"]
                        }
                    }
                },
                "required": ["status", "diet_order", "texture_or_consistency", "feeding_assistance", "evidence"]
            },

            "polst_advance_directives": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "status": {"type": "string", "enum": ["present", "unclear", "not_mentioned"]},
                    "code_status": {"type": ["string", "null"]},
                    "polst_present": {"type": ["string", "null"]},
                    "advance_directive": {"type": ["string", "null"]},
                    "healthcare_decision_maker": {"type": ["string", "null"]},
                    "evidence": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "page": {"type": ["integer", "null"], "minimum": 0},
                                "source_field": {"type": "string"},
                                "quote": {"type": "string"}
                            },
                            "required": ["page", "source_field", "quote"]
                        }
                    }
                },
                "required": ["status", "code_status", "polst_present", "advance_directive", "healthcare_decision_maker", "evidence"]
            },

            "tubes": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "status": {"type": "string", "enum": ["present", "unclear", "not_mentioned"]},
                    "ng_tube": {"type": ["string", "null"]},
                    "og_tube": {"type": ["string", "null"]},
                    "g_tube": {"type": ["string", "null"]},
                    "other_devices": {"type": ["string", "null"]},
                    "evidence": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "page": {"type": ["integer", "null"], "minimum": 0},
                                "source_field": {"type": "string"},
                                "quote": {"type": "string"}
                            },
                            "required": ["page", "source_field", "quote"]
                        }
                    }
                },
                "required": ["status", "ng_tube", "og_tube", "g_tube", "other_devices", "evidence"]
            },

            "dialysis": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "status": {"type": "string", "enum": ["present", "unclear", "not_mentioned"]},
                    "requires_dialysis": {"type": ["string", "null"]},
                    "dialysis_type": {"type": ["string", "null"]},
                    "frequency": {"type": ["string", "null"]},
                    "access_site": {"type": "array", "items": {"type": "string"}},
                    "dialysis_location": {"type": ["string", "null"]},
                    "transport_required": {"type": ["string", "null"]},
                    "special_considerations": {"type": ["string", "null"]},
                    "evidence": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "page": {"type": ["integer", "null"], "minimum": 0},
                                "source_field": {"type": "string"},
                                "quote": {"type": "string"}
                            },
                            "required": ["page", "source_field", "quote"]
                        }
                    }
                },
                "required": [
                    "status",
                    "requires_dialysis", "dialysis_type", "frequency",
                    "access_site", "dialysis_location", "transport_required",
                    "special_considerations", "evidence"
                ]
            },

            "wound_management": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "status": {"type": "string", "enum": ["present", "unclear", "not_mentioned"]},
                    "has_active_wounds": {"type": ["string", "null"]},
                    "pressure_ulcer": {"type": ["string", "null"]},
                    "pressure_ulcer_stage": {"type": ["string", "null"], "enum": ["1", "2", "3", "4", "unknown", "n/a", None]},
                    "pressure_ulcer_stage2_count": {"type": ["integer", "null"], "minimum": 0},
                    "other_wound_types": {"type": "array", "items": {"type": "string"}},
                    "lal_recommended": {"type": "string", "enum": ["yes", "no", "unknown"]},
                    "evidence": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "page": {"type": ["integer", "null"], "minimum": 0},
                                "source_field": {"type": "string"},
                                "quote": {"type": "string"}
                            },
                            "required": ["page", "source_field", "quote"]
                        }
                    }
                },
                "required": [
                    "status",
                    "has_active_wounds", "pressure_ulcer", "pressure_ulcer_stage",
                    "pressure_ulcer_stage2_count", "other_wound_types",
                    "lal_recommended", "evidence"
                ]
            },

            "therapy_needs": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "status": {"type": "string", "enum": ["present", "unclear", "not_mentioned"]},
                    "pt": {"type": ["string", "null"]},
                    "ot": {"type": ["string", "null"]},
                    "st": {"type": ["string", "null"]},
                    "pt_function_level": {"type": ["string", "null"]},
                    "ot_function_level": {"type": ["string", "null"]},
                    "st_function_level": {"type": ["string", "null"]},
                    "participation": {"type": ["string", "null"]},
                    "reason_for_snf": {"type": ["string", "null"]},
                    "evidence": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "page": {"type": ["integer", "null"], "minimum": 0},
                                "source_field": {"type": "string"},
                                "quote": {"type": "string"}
                            },
                            "required": ["page", "source_field", "quote"]
                        }
                    }
                },
                "required": [
                    "status",
                    "pt", "ot", "st",
                    "pt_function_level", "ot_function_level", "st_function_level",
                    "participation", "reason_for_snf", "evidence"
                ]
            },

            "fall_risk": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "status_block": {"type": "string", "enum": ["present", "unclear", "not_mentioned"]},
                    "status": {"type": ["string", "null"]},
                    "details": {"type": ["string", "null"]},
                    "assist_device": {"type": ["string", "null"]},
                    "recent_falls_last_3_months": {"type": ["string", "null"]},
                    "injury_from_fall": {"type": ["string", "null"]},
                    "implied_fall_evidence": {"type": "array", "items": {"type": "string"}},
                    "evidence": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "page": {"type": ["integer", "null"], "minimum": 0},
                                "source_field": {"type": "string"},
                                "quote": {"type": "string"}
                            },
                            "required": ["page", "source_field", "quote"]
                        }
                    }
                },
                "required": [
                    "status_block",
                    "status", "details", "assist_device",
                    "recent_falls_last_3_months", "injury_from_fall",
                    "implied_fall_evidence", "evidence"
                ]
            },

            "dme": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "status": {"type": "string", "enum": ["present", "unclear", "not_mentioned"]},
                    "current_dme": {"type": "array", "items": {"type": "string"}},
                    "needs_dme_at_snf": {"type": "array", "items": {"type": "string"}},
                    "evidence": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "page": {"type": ["integer", "null"], "minimum": 0},
                                "source_field": {"type": "string"},
                                "quote": {"type": "string"}
                            },
                            "required": ["page", "source_field", "quote"]
                        }
                    }
                },
                "required": ["status", "current_dme", "needs_dme_at_snf", "evidence"]
            },

            "recent_labs_summary": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "status": {"type": "string", "enum": ["present", "unclear", "not_mentioned"]},
                    "summary": {"type": ["string", "null"]},
                    "evidence": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "page": {"type": ["integer", "null"], "minimum": 0},
                                "source_field": {"type": "string"},
                                "quote": {"type": "string"}
                            },
                            "required": ["page", "source_field", "quote"]
                        }
                    }
                },
                "required": ["status", "summary", "evidence"]
            },

            "recent_surgical_history": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "status": {"type": "string", "enum": ["present", "unclear", "not_mentioned"]},
                    "summary": {"type": ["string", "null"]},
                    "evidence": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "page": {"type": ["integer", "null"], "minimum": 0},
                                "source_field": {"type": "string"},
                                "quote": {"type": "string"}
                            },
                            "required": ["page", "source_field", "quote"]
                        }
                    }
                },
                "required": ["status", "summary", "evidence"]
            },

            # -------------------------
            # Medications: add context + evidence[]
            # -------------------------
            "med_cost_status": {"type": "string", "enum": ["unknown", "provided"]},

            "medications": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "status": {"type": "string", "enum": ["present", "unclear", "not_mentioned"]},
                    "items": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "context": {"type": "string", "enum": ["home", "inpatient", "discharge", "unknown"]},
                                "name": {"type": "string"},
                                "dose": {"type": "string"},
                                "frequency": {"type": "string"},
                                "route": {"type": "string"},
                                "high_cost_risk": {"type": "string", "enum": ["low", "medium", "high"]},
                                "complexity": {"type": "string", "enum": ["low", "medium", "high"]},
                                "notes": {"type": "string"},
                                "evidence": {
                                    "type": "array",
                                    "items": {
                                        "type": "object",
                                        "additionalProperties": False,
                                        "properties": {
                                            "page": {"type": ["integer", "null"], "minimum": 0},
                                            "source_field": {"type": "string"},  # e.g., "MAR", "Home meds", "Discharge meds"
                                            "quote": {"type": "string"}
                                        },
                                        "required": ["page", "source_field", "quote"]
                                    }
                                }
                            },
                            "required": ["context", "name", "dose", "frequency", "route", "high_cost_risk", "complexity", "notes", "evidence"]
                        }
                    }
                },
                "required": ["status", "items"]
            },

            "iv_medications": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "status": {"type": "string", "enum": ["present", "unclear", "not_mentioned"]},
                    "items": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "name": {"type": "string"},
                                "frequency": {"type": "string"},
                                "duration_days": {"type": ["integer", "null"], "minimum": 0, "maximum": 365},
                                "evidence": {
                                    "type": "array",
                                    "items": {
                                        "type": "object",
                                        "additionalProperties": False,
                                        "properties": {
                                            "page": {"type": ["integer", "null"], "minimum": 0},
                                            "source_field": {"type": "string"},
                                            "quote": {"type": "string"}
                                        },
                                        "required": ["page", "source_field", "quote"]
                                    }
                                }
                            },
                            "required": ["name", "frequency", "duration_days", "evidence"]
                        }
                    }
                },
                "required": ["status", "items"]
            },

            # -------------------------
            # Hazards / risks
            # -------------------------
            "hazards": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "status": {"type": "string", "enum": ["present", "unclear", "not_mentioned"]},
                    "items": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "hazard": {"type": "string"},
                                "severity": {"type": "string", "enum": ["low", "medium", "high"]},
                                "evidence": {
                                    "type": "array",
                                    "items": {
                                        "type": "object",
                                        "additionalProperties": False,
                                        "properties": {
                                            "page": {"type": ["integer", "null"], "minimum": 0},
                                            "source_field": {"type": "string"},
                                            "quote": {"type": "string"}
                                        },
                                        "required": ["page", "source_field", "quote"]
                                    }
                                }
                            },
                            "required": ["hazard", "severity", "evidence"]
                        }
                    }
                },
                "required": ["status", "items"]
            },

            "risks_red_flags": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "item": {"type": "string"},
                        "severity": {"type": "string", "enum": ["low", "medium", "high"]}
                    },
                    "required": ["item", "severity"]
                }
            },

            # -------------------------
            # Output helpers
            # -------------------------
            "missing_info_questions": {"type": "array", "items": {"type": "string"}},
            "recommended_next_steps": {"type": "array", "items": {"type": "string"}},
            "low_confidence_or_possible_missed_items": {"type": "array", "items": {"type": "string"}}
        },

        # Keep strict required-ness at top-level so downstream code stays stable,
        # but sections now have status + nullable fields to reduce hallucinations.
        "required": [
            "decision", "score_0_100", "one_sentence_summary", "confidence_0_1",
            "data_quality",
            "patient_demographics", "medicare_qualifying_stay", "address", "referring_hospital", "payors", "primary_diagnosis", "secondary_diagnoses",
            "mental_status", "cognition", "social_risk", "oncology", "oxygen_dependency",
            "allergies", "diet", "polst_advance_directives", "tubes", "dialysis", "wound_management",
            "therapy_needs", "fall_risk", "dme", "recent_labs_summary", "recent_surgical_history",
            "med_cost_status", "medications",
            "iv_medications",
            "hazards", "risks_red_flags",
            "missing_info_questions", "recommended_next_steps",
            "low_confidence_or_possible_missed_items"
        ]
    }
}

ANALYSIS_SCHEMA = ANALYSIS_SCHEMA_V2

# -------------------------
# Med-cost estimator schema (ChatGPT approach)
# Uses general knowledge to estimate monthly cost range and uncertainty.
# -------------------------
MED_COST_SCHEMA = {
    "name": "med_monthly_cost_estimator_v1",
    "schema": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "results": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "input_name": {"type": "string"},
                        "normalized_name": {"type": "string"},
                        "estimated_monthly_cost_low_usd": {"type": "number", "minimum": 0},
                        "estimated_monthly_cost_high_usd": {"type": "number", "minimum": 0},
                        "uncertainty": {"type": "string", "enum": ["low", "medium", "high"]},
                        "needs_manual_price_check": {"type": "boolean"},
                        "rationale": {"type": "string"}
                    },
                    "required": [
                        "input_name", "normalized_name",
                        "estimated_monthly_cost_low_usd", "estimated_monthly_cost_high_usd",
                        "uncertainty", "needs_manual_price_check", "rationale"
                    ]
                }
            }
        },
        "required": ["results"]
    }
}

MEDS_ONLY_SCHEMA_V2 = {
  "name": "medication_extractor_v2",
  "schema": {
    "type": "object",
    "additionalProperties": False,
    "properties": {
      "medications": {
        "type": "array",
        "items": {
          "type": "object",
          "additionalProperties": False,
          "properties": {
            "context": {"type": "string", "enum": ["home", "inpatient", "discharge", "unknown"]},
            "name_raw": {"type": "string"},
            "dose": {"type": ["string", "null"]},
            "frequency": {"type": ["string", "null"]},
            "route": {"type": ["string", "null"]},
            "prn": {"type": ["boolean", "null"]},
            "indication": {"type": ["string", "null"]},
            "evidence": {
              "type": "array",
              "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                  "page": {"type": ["integer", "null"], "minimum": 0},
                  "source_field": {"type": "string"},  # MAR / Home meds / etc
                  "quote": {"type": "string"}
                },
                "required": ["page", "source_field", "quote"]
              }
            }
          },
          "required": ["context", "name_raw", "dose", "frequency", "route", "prn", "indication", "evidence"]
        }
      }
    },
    "required": ["medications"]
  }
}

MEDS_ONLY_SCHEMA = MEDS_ONLY_SCHEMA_V2

MED_CLASSIFY_SCHEMA_V1 = {
  "name": "medication_classification_v1",
  "schema": {
    "type": "object",
    "additionalProperties": False,
    "properties": {
      "results": {
        "type": "array",
        "items": {
          "type": "object",
          "additionalProperties": False,
          "properties": {
            "name_raw": {"type": "string"},
            "normalized_name": {"type": "string"},
            "high_cost_risk": {"type": "string", "enum": ["low", "medium", "high"]},
            "complexity": {"type": "string", "enum": ["low", "medium", "high"]},
            "rationale": {"type": "string"},
            "needs_manual_review": {"type": "boolean"}
          },
          "required": ["name_raw", "normalized_name", "high_cost_risk", "complexity", "rationale", "needs_manual_review"]
        }
      }
    },
    "required": ["results"]
  }
}


def get_pdf_page_count(pdf_bytes: bytes) -> int | None:
    try:
        reader = PdfReader(BytesIO(pdf_bytes))
        return len(reader.pages)
    except Exception as e:
        app.logger.warning("Failed to read PDF page count: %s", e)
        return None

def merge_med_lists(primary: list[dict[str, Any]], secondary: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged = []
    seen = set()

    def key_for(m: dict[str, Any]) -> str:
        name = normalize_med_name(m.get("name", ""))
        dose = norm_str(m.get("dose", ""))
        route = norm_str(m.get("route", ""))
        freq = norm_str(m.get("frequency", ""))
        return "|".join([name, dose, route, freq])

    for src in (primary, secondary):
        for m in src or []:
            k = key_for(m)
            if not k or k in seen:
                continue
            seen.add(k)
            merged.append(m)
    return merged

def extract_meds_for_range(file_id: str, start: int, end: int, retries: int = 2) -> list[dict[str, Any]]:
    system = (
        "You are extracting medications from a referral PDF.\n"
        "Return ALL meds found in the specified pages only.\n"
        "Include inpatient, home, discharge, infusion, and specialty meds.\n"
        "Exclude completed, discontinued, or held medications; do not list them.\n"
        "Set context to home/inpatient/discharge/unknown.\n"
        "If any field is missing, use null rather than omitting.\n"
        "Always include evidence items with page/source_field/quote when visible.\n"
        "If prn or indication is unclear, set to null.\n"
        "Return JSON only matching the schema."
    )
    user_text = f"Extract medications from pages {start}-{end} only."

    attempt = 0
    while attempt <= retries:
        try:
            resp = client.responses.create(
                model=MEDS_MODEL,
                input=[
                    {"role": "system", "content": [{"type": "input_text", "text": system}]},
                    {
                        "role": "user",
                        "content": [
                            {"type": "input_text", "text": user_text},
                            {"type": "input_file", "file_id": file_id},
                        ],
                    },
                ],
                text={
                    "format": {
                        "type": "json_schema",
                        "name": MEDS_ONLY_SCHEMA["name"],
                        "schema": MEDS_ONLY_SCHEMA["schema"],
                        "strict": True
                    }
                },
                temperature=0.1
            )
            chunk = safe_json_load(resp.output_text)
            return coerce_meds_only_items(chunk.get("medications", []))
        except Exception as e:
            attempt += 1
            app.logger.warning("Meds extraction failed for pages %s-%s (attempt %s): %s", start, end, attempt, e)
            if attempt > retries:
                return []
            time.sleep(8 * attempt)

    return []

def extract_meds_by_page_ranges(file_id: str, page_count: int, chunk_size: int = 12, throttle_s: float = 2.0) -> list[dict[str, Any]]:
    meds: list[dict[str, Any]] = []
    if page_count <= 0:
        return meds

    for start in range(1, page_count + 1, chunk_size):
        end = min(page_count, start + chunk_size - 1)
        meds.extend(extract_meds_for_range(file_id, start, end, retries=2))
        time.sleep(throttle_s)

    return meds
def estimate_med_costs_with_openai(meds: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """
    Returns mapping normalized_name -> estimation dict.
    Only sends med-level info (no PHI).
    """
    items = []
    for m in meds:
        nm = (m.get("name") or "").strip()
        if not nm:
            continue
        items.append({
            "name": nm,
            "dose": (m.get("dose") or "").strip(),
            "route": (m.get("route") or "").strip(),
            "frequency": (m.get("frequency") or "").strip()
        })

    if not items:
        return {}

    system = (
        "You are a pharmacy utilization reviewer for SNF admissions.\n"
        "Task: estimate MONTHLY medication cost range in USD using general knowledge.\n"
        "Do NOT browse the internet. Do NOT claim certainty when unsure.\n"
        "Rules:\n"
        "- Provide a low/high estimate. If you cannot estimate, set wide range and uncertainty=high.\n"
        "- If you are uncertain OR it's likely specialty/rare/gene/cell/chemo/biologic, set needs_manual_price_check=true.\n"
        "- If it's clearly common generic, uncertainty can be low and needs_manual_price_check=false.\n"
        "- Use normalized_name as a cleaned lowercased drug name.\n"
        "Return JSON only matching the schema."
    )

    resp = client.responses.create(
        model=MODEL,
        input=[
            {"role": "system", "content": [{"type": "input_text", "text": system}]},
            {"role": "user", "content": [{"type": "input_text", "text": json.dumps({"medications": items})}]}
        ],
        text={
            "format": {
                "type": "json_schema",
                "name": MED_COST_SCHEMA["name"],
                "schema": MED_COST_SCHEMA["schema"],
                "strict": True
            }
        },
        temperature=0.1
    )

    out = safe_json_load(resp.output_text)
    mapping: dict[str, dict[str, Any]] = {}
    for r in out.get("results", []) or []:
        key = normalize_med_name(r.get("normalized_name") or r.get("input_name") or "")
        if not key:
            continue
        mapping[key] = r
    return mapping

def serpapi_search_costs(med_name: str) -> dict[str, Any] | None:
    if not SERPAPI_KEY or not med_name:
        return None

    normalized = normalize_med_name(med_name)
    if not normalized:
        return None

    with sqlite3.connect(MED_COST_CACHE_DB) as conn:
        row = conn.execute(
            "SELECT result_json FROM med_cost_cache WHERE normalized_name=?",
            (normalized,)
        ).fetchone()
        if row:
            try:
                return json.loads(row[0])
            except json.JSONDecodeError:
                pass

    query = f"{med_name} monthly cost"
    if SERPAPI_SITE_FILTER:
        query = f"site:{SERPAPI_SITE_FILTER} {query}"
    try:
        params = {
            "engine": "google",
            "q": query,
            "api_key": SERPAPI_KEY,
            "num": SERPAPI_RESULTS,
        }
        location = default_serpapi_location()
        if location:
            params["location"] = location
        resp = REQUESTS_SESSION.get(
            "https://serpapi.com/search.json",
            params=params,
            timeout=20
        )
        resp.raise_for_status()
        data = resp.json()
    except requests.RequestException as e:
        app.logger.warning("SerpAPI request failed for %s: %s", med_name, e)
        return None

    raw = " ".join(collect_serpapi_texts(data))
    amounts = extract_dollar_amounts(raw)
    if not amounts:
        return None

    low = min(amounts)
    high = max(amounts)
    uncertainty = "high" if len(amounts) < 2 else "medium"
    source_bits = ["SerpAPI Google snippets"]
    if SERPAPI_SITE_FILTER:
        source_bits.append(f"site:{SERPAPI_SITE_FILTER}")
    if SERPAPI_USE_AI_OVERVIEW:
        source_bits.append("AI overview")
    source_note = " + ".join(source_bits)
    result = {
        "input_name": med_name,
        "normalized_name": normalized,
        "estimated_monthly_cost_low_usd": low,
        "estimated_monthly_cost_high_usd": high,
        "uncertainty": uncertainty,
        "needs_manual_price_check": True,
        "rationale": f"Estimated from {source_note}; verify with contract pricing."
    }

    with sqlite3.connect(MED_COST_CACHE_DB) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO med_cost_cache VALUES (?, ?, ?)",
            (normalized, json.dumps(result), int(time.time()))
        )
        conn.commit()

    return result

def estimate_med_costs_with_serpapi(meds: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    results: dict[str, dict[str, Any]] = {}
    for m in meds:
        name = (m.get("name") or "").strip()
        if not name:
            continue
        est = serpapi_search_costs(name)
        if not est:
            continue
        key = normalize_med_name(est.get("normalized_name") or name)
        if key:
            results[key] = est
    return results

def apply_med_cost_flags(data: dict, facility_id: int | None = None) -> None:
    meds = data.get("medications", []) or []
    if not meds:
        data["med_cost_status"] = "unknown"
        return
    cost_map = estimate_med_costs_with_serpapi(meds)
    if len(cost_map) < len(meds):
        fallback = estimate_med_costs_with_openai(meds)
        cost_map.update({k: v for k, v in fallback.items() if k not in cost_map})

    high_cost_found = False

    for m in meds:
        key = normalize_med_name(m.get("name", ""))
        if not key:
            continue

        est = cost_map.get(key)
        if not est:
            # Safety net: if model didn't return an entry, do not silently "low"
            if m.get("high_cost_risk") == "low":
                m["high_cost_risk"] = "medium"
            m["notes"] = (m.get("notes", "") + " | Cost estimate missing → manual price check recommended.").strip(" |")
            continue

        low = float(est["estimated_monthly_cost_low_usd"])
        high = float(est["estimated_monthly_cost_high_usd"])
        needs_check = bool(est["needs_manual_price_check"])
        unc = est["uncertainty"]
        rationale = est["rationale"]

        # Flagging rule: anything > threshold/mo => high
        if high >= high_cost_threshold(facility_id):
            m["high_cost_risk"] = "high"
            high_cost_found = True
        else:
            # If uncertainty high or manual check requested, keep at least medium
            if needs_check or unc in ("high",):
                if m.get("high_cost_risk") == "low":
                    m["high_cost_risk"] = "medium"

        # Attach estimate into notes (for UI visibility + auditing)
        m["notes"] = (m.get("notes", "") + f" | Est monthly cost: ${low:,.0f}-${high:,.0f} (uncertainty={unc}, manual_check={needs_check}) | {rationale}").strip(" |")

    # reflect whether costs were "provided" (they weren’t—this is estimated)
    data["med_cost_status"] = "unknown"

def derive_risks_and_decision(data: dict, facility_id: int | None = None) -> dict:
    max_distance = max_distance_miles(facility_id)
    red_flags = []
    hard_stops = []

    distance_status = "unknown"
    address_raw = (data.get("address", {}) or {}).get("raw", "")
    fac_addr = facility_address(facility_id)

    if address_raw and fac_addr:
        pat = geocode_address(address_raw)
        fac = geocode_address(fac_addr)
        if pat and fac:
            miles = haversine_miles(
                fac["lat"], fac["lon"],
                pat["lat"], pat["lon"]
            )
            distance_status = f"{miles:.1f}_miles"
            if miles > max_distance:
                red_flags.append(
                    f"Patient lives ~{miles:.1f} miles away "
                    f"(>{max_distance} mile radius)."
                )
        else:
            red_flags.append("Unable to geocode address to confirm distance.")
    else:
        red_flags.append("Patient address missing or facility address not configured.")

    # Oxygen hard stop
    oxy = data.get("oxygen_dependency", {}) or {}
    uses_o2 = norm_str(oxy.get("uses_oxygen", ""))
    lpm_val = parse_lpm_value(oxy.get("liters_per_min", ""))
    method = norm_str(oxy.get("delivery_method", ""))

    if uses_o2 in ("yes", "true", "y"):
        if lpm_val is None:
            red_flags.append("Oxygen use indicated but LPM is unclear.")
        else:
            if lpm_val > max_oxygen_lpm(facility_id):
                hard_stops.append(f"Oxygen requirement appears > {max_oxygen_lpm(facility_id)} LPM (facility limit).")
            elif method and method != "unknown" and "nasal" not in method and "nc" not in method:
                red_flags.append(f"Oxygen delivery method is '{oxy.get('delivery_method')}', verify facility capability.")
    elif uses_o2 in ("unknown", ""):
        red_flags.append("Oxygen status unclear/unknown.")

    cpap_bipap = norm_str(oxy.get("cpap_or_bipap", ""))
    if cpap_bipap and cpap_bipap not in ("none", "no", "unknown"):
        red_flags.append(f"CPAP/BiPAP noted ('{oxy.get('cpap_or_bipap')}') — verify staffing/equipment support.")

    # Medicaid / long-term stay risk signals
    primary = norm_str((data.get("payors", {}) or {}).get("primary", ""))
    secondary = norm_str((data.get("payors", {}) or {}).get("secondary", ""))
    has_medicaid = ("medicaid" in primary) or ("medicaid" in secondary)
    has_medicare = ("medicare" in primary) or ("medicare" in secondary)

    qual = data.get("medicare_qualifying_stay", {}) or {}
    qual_status = norm_str(qual.get("qualifying_stay", ""))
    qual_midnights = qual.get("inpatient_midnights")
    if qual_midnights is not None and qual_midnights != "":
        try:
            qual_midnights = int(qual_midnights)
        except (TypeError, ValueError):
            qual_midnights = None
    if qual_midnights is not None:
        if qual_midnights >= 3:
            qual_status = "yes"
        elif qual_midnights >= 0:
            qual_status = "no"

    social = data.get("social_risk", {}) or {}
    homelessness = norm_str(social.get("homelessness", ""))
    hoarding = norm_str(social.get("hoarding", ""))
    aps = norm_str(social.get("aps_open_case", ""))
    caregiver = norm_str(social.get("caregiver_support", ""))
    home_safety = norm_str(social.get("home_safety_concerns", ""))

    discharge_barriers = False
    if not is_unknown(homelessness) and homelessness not in ("no",):
        discharge_barriers = True
        red_flags.append("Homelessness / unstable housing noted (discharge barrier).")
    if not is_unknown(hoarding) and hoarding not in ("no",):
        discharge_barriers = True
        red_flags.append("Hoarding concerns noted (discharge barrier).")
    if not is_unknown(aps) and aps not in ("no",):
        discharge_barriers = True
        red_flags.append("Open APS case noted (discharge barrier).")
    if caregiver in ("none", "no", "unknown", ""):
        red_flags.append("Caregiver support unclear or absent; discharge may be difficult.")
        discharge_barriers = True
    if not is_unknown(home_safety) and home_safety not in ("no",):
        discharge_barriers = True
        red_flags.append("Home safety concerns noted (discharge barrier).")

    if has_medicare:
        if qual_status in ("no",):
            red_flags.append("Medicare qualifying stay not met (needs 3-midnight inpatient stay).")
        elif qual_status in ("unknown", ""):
            red_flags.append("Medicare qualifying stay unclear; coverage may be denied.")

    # Wounds / LAL needs
    wound = data.get("wound_management", {}) or {}
    has_wounds = norm_str(wound.get("has_active_wounds", ""))
    pressure_ulcer = norm_str(wound.get("pressure_ulcer", ""))
    other_wounds = wound.get("other_wound_types", []) or []
    lal = norm_str(wound.get("lal_recommended", ""))
    stage_raw = norm_str(wound.get("pressure_ulcer_stage", ""))
    stage2_count = wound.get("pressure_ulcer_stage2_count")
    stage2_num = None
    if stage2_count is not None and stage2_count != "":
        try:
            stage2_num = int(stage2_count)
        except (TypeError, ValueError):
            stage2_num = None

    active_wound = False
    if not is_unknown(has_wounds) and has_wounds not in ("no",):
        active_wound = True
    if not is_unknown(pressure_ulcer) and pressure_ulcer not in ("no",):
        active_wound = True
    if any(not is_unknown(w) for w in other_wounds):
        active_wound = True

    if active_wound:
        discharge_barriers = True
        red_flags.append("Active wounds noted; may require wound care and delay discharge.")
    if lal == "yes":
        if stage_raw in ("3", "4"):
            red_flags.append(f"Pressure ulcer stage {stage_raw} → LAL mattress recommended.")
        elif stage2_num and stage2_num >= 2:
            red_flags.append("Multiple stage 2 pressure ulcers → LAL mattress recommended.")
        else:
            red_flags.append("LAL mattress recommended due to wound severity.")

    # Dialysis risk signals
    dialysis = data.get("dialysis", {}) or {}
    requires_dialysis = norm_str(dialysis.get("requires_dialysis", ""))
    dialysis_type = norm_str(dialysis.get("dialysis_type", ""))
    dialysis_location = norm_str(dialysis.get("dialysis_location", ""))
    transport_required = norm_str(dialysis.get("transport_required", ""))
    dialysis_notes = norm_str(dialysis.get("special_considerations", ""))

    if not is_unknown(requires_dialysis) and requires_dialysis not in ("no",):
        discharge_barriers = True
        red_flags.append("Dialysis required; verify facility capability and scheduling.")
        if dialysis_type:
            red_flags.append(f"Dialysis type: {dialysis.get('dialysis_type')}.")
        if dialysis_location:
            red_flags.append(f"Dialysis location: {dialysis.get('dialysis_location')}.")
        if transport_required in ("yes", "y", "true"):
            red_flags.append("Dialysis transport required; confirm availability.")
        if dialysis_notes and dialysis_notes not in UNKNOWN_STRINGS:
            red_flags.append("Dialysis complications/access issues noted.")

    # Oncology red flags
    onc = data.get("oncology", {}) or {}
    active_chemo = norm_str(onc.get("active_chemo", ""))
    active_rad = norm_str(onc.get("active_radiation", ""))
    if not is_unknown(active_chemo) and active_chemo not in ("no",):
        red_flags.append("Active chemotherapy noted (major red flag).")
    if not is_unknown(active_rad) and active_rad not in ("no",):
        red_flags.append("Active radiation therapy noted (major red flag).")

    # Fall risk + implied falls
    fall = data.get("fall_risk", {}) or {}
    fall_status = norm_str(fall.get("status", ""))
    implied = fall.get("implied_fall_evidence", []) or []
    details = norm_str(fall.get("details", ""))

    implied_norm = {norm_str(x) for x in implied}
    for k in IMPLIED_FALL_KEYWORDS:
        if k in details and k not in implied_norm:
            implied.append(k)

    if implied and fall_status in ("low", "unknown", ""):
        fall_status = "moderate"
        red_flags.append("Implied fall event language detected (e.g., slipped/slid/found on floor).")

    if fall_status == "high":
        red_flags.append("High fall risk.")
    elif fall_status in ("moderate", "medium"):
        red_flags.append("Moderate fall risk.")
    elif fall_status in ("unknown", ""):
        red_flags.append("Fall risk unclear/unknown.")

    # Meds financial risk
    meds = data.get("medications", []) or []
    any_high_cost = any(m.get("high_cost_risk") == "high" for m in meds)
    any_high_complex = any(m.get("complexity") == "high" for m in meds)
    if any_high_cost:
        red_flags.append(f"Medication estimated monthly cost exceeds ${high_cost_threshold(facility_id):,.0f} (verify pricing/coverage).")
    if any_high_complex:
        red_flags.append("High medication complexity flagged (admin burden/monitoring).")

    # Derived buckets
    safety_risk = "low"
    if hard_stops:
        safety_risk = "high"
    else:
        if fall_status == "high":
            safety_risk = "high"
        elif fall_status in ("moderate", "medium") or "oxygen" in " ".join(red_flags).lower() or lal == "yes":
            safety_risk = "medium"

    financial_risk = "low"
    if any_high_cost:
        financial_risk = "high"
    elif any_high_complex:
        financial_risk = "medium"
    if has_medicare:
        if qual_status == "no":
            financial_risk = "high"
        elif qual_status in ("unknown", "") and financial_risk == "low":
            financial_risk = "medium"

    long_term_stay_risk = "low"
    if has_medicaid and discharge_barriers:
        long_term_stay_risk = "high"
    elif has_medicaid or discharge_barriers:
        long_term_stay_risk = "medium"

    # Final decision
    if hard_stops:
        final_decision = "decline"
    else:
        major = any([
            any_high_cost,
            discharge_barriers,
            has_medicaid,
            (has_medicare and qual_status in ("no", "unknown", "")),
            active_chemo not in ("no", "none", "unknown", ""),
            active_rad not in ("no", "none", "unknown", ""),
            fall_status in ("high", "moderate", "medium"),
            "oxygen" in " ".join(red_flags).lower(),
            lal == "yes",
        ])
        final_decision = "needs_review" if major else "accept"

    # Score
    score = 100
    if any_high_cost:
        score -= 18
    if any_high_complex:
        score -= 8
    if fall_status == "high":
        score -= 25
    if fall_status in ("moderate", "medium"):
        score -= 15
    if discharge_barriers:
        score -= 15
    if has_medicaid:
        score -= 10
    if has_medicare and qual_status == "no":
        score -= 22
    elif has_medicare and qual_status in ("unknown", ""):
        score -= 10
    if not is_unknown(active_chemo) and active_chemo not in ("no",):
        score -= 20
    if not is_unknown(active_rad) and active_rad not in ("no",):
        score -= 15
    if uses_o2 in ("yes", "true", "y") and lpm_val is None:
        score -= 8
    score = max(0, min(100, score))

    reasons = []
    if hard_stops:
        reasons.extend(hard_stops)
    if any_high_cost:
        reasons.append(f"At least one medication estimated > ${high_cost_threshold(facility_id):,.0f}/month; must verify contract/coverage.")
    if has_medicaid:
        reasons.append("Medicaid present; higher long-term stay probability.")
    if has_medicare and qual_status == "no":
        reasons.append("Medicare qualifying stay not met (3-midnight inpatient stay).")
    elif has_medicare and qual_status in ("unknown", ""):
        reasons.append("Medicare qualifying stay unclear; verify inpatient 3-midnight stay/coverage.")
    if discharge_barriers:
        reasons.append("Psychosocial/discharge barriers noted (may prolong LOS).")
    if fall_status in ("high", "moderate", "medium"):
        reasons.append(f"Fall risk: {fall_status}.")
    if (not is_unknown(active_chemo) and active_chemo not in ("no",)) or (not is_unknown(active_rad) and active_rad not in ("no",)):
        reasons.append("Active oncology treatment noted; verify capability and coverage.")
    if cpap_bipap and cpap_bipap not in ("none", "no", "unknown"):
        reasons.append("CPAP/BiPAP noted; confirm staffing/equipment support.")
    if lal == "yes":
        reasons.append("LAL mattress recommended due to wound severity; confirm wound care resources.")
    if not is_unknown(requires_dialysis) and requires_dialysis not in ("no",):
        reasons.append("Dialysis required; confirm capability, scheduling, and transport.")

    return {
        "derived": {
            "distance_status": distance_status,
            "safety_risk": safety_risk,
            "financial_risk": financial_risk,
            "long_term_stay_risk": long_term_stay_risk,
            "red_flags": red_flags,
            "hard_stops": hard_stops,
        },
        "final_decision": final_decision,
        "final_score_0_100": score,
        "policy_reasons": reasons,
    }

def add_missing_info_questions(data: dict) -> None:
    questions = data.get("missing_info_questions")
    if not isinstance(questions, list):
        questions = []

    tubes = data.get("tubes", {}) or {}
    ng_status = norm_str(tubes.get("ng_tube", ""))
    evidence = norm_str(tubes.get("evidence_quote", ""))
    ng_mentions = "ng tube" in evidence or "nasogastric" in evidence
    ng_clamp = any(k in evidence for k in ("clamp", "clamped", "remove", "removal", "discontinue", "dc"))
    if ng_mentions and (ng_clamp or is_unknown(ng_status) or ng_status in ("yes", "y", "true")):
        q = "Ask the case manager if the patient still has an NG tube in place."
        if q not in questions:
            questions.append(q)

    data["missing_info_questions"] = questions

def apply_wound_rules(data: dict) -> None:
    wound = data.get("wound_management")
    if not isinstance(wound, dict):
        return

    stage_raw = norm_str(wound.get("pressure_ulcer_stage", ""))
    stage_num = int(stage_raw) if stage_raw in ("1", "2", "3", "4") else None

    stage2_count = wound.get("pressure_ulcer_stage2_count")
    stage2_num = None
    if stage2_count is not None and stage2_count != "":
        try:
            stage2_num = int(stage2_count)
        except (TypeError, ValueError):
            stage2_num = None

    multiple_stage2 = stage2_num is not None and stage2_num >= 2
    has_wounds = norm_str(wound.get("has_active_wounds", ""))
    pressure_ulcer = norm_str(wound.get("pressure_ulcer", ""))

    if stage_num and stage_num >= 3:
        wound["lal_recommended"] = "yes"
    elif multiple_stage2:
        wound["lal_recommended"] = "yes"
    elif stage_num in (1, 2):
        wound["lal_recommended"] = "no"
    elif pressure_ulcer in ("no", "none") or has_wounds in ("no", "none"):
        wound["lal_recommended"] = "no"
    else:
        if norm_str(wound.get("lal_recommended", "")) not in ("yes", "no"):
            wound["lal_recommended"] = "unknown"

def create_job(job_id: str, user_email: str, org_id: int | None) -> None:
    now_ts = int(time.time())
    with SessionLocal() as session_db:
        job = AnalysisJob(
            id=job_id,
            user_email=user_email,
            org_id=org_id,
            status="pending",
            progress=0,
            message="Queued",
            created_at=now_ts,
            updated_at=now_ts,
        )
        session_db.add(job)
        session_db.commit()

def update_job(job_id: str, **updates: Any) -> None:
    now_ts = int(time.time())
    with SessionLocal() as session_db:
        job = session_db.get(AnalysisJob, job_id)
        if not job:
            return
        if "result" in updates:
            updates["result_json"] = json.dumps(scrub_nonfinite(updates.pop("result")))
        for key, value in updates.items():
            setattr(job, key, value)
        job.updated_at = now_ts
        session_db.commit()

def get_job(job_id: str) -> dict[str, Any] | None:
    with SessionLocal() as session_db:
        job = session_db.get(AnalysisJob, job_id)
        if not job:
            return None
        return {
            "id": job.id,
            "user_email": job.user_email,
            "org_id": job.org_id,
            "status": job.status,
            "progress": job.progress,
            "message": job.message or "",
            "result_json": job.result_json,
            "error": job.error,
        }

def can_access_job(job: dict[str, Any], user_email: str, org_id: int | None, is_admin: bool) -> bool:
    if is_admin:
        return True
    if job.get("org_id") is None:
        return job.get("user_email") == user_email
    return job.get("org_id") == org_id

def run_analysis_job(
    job_id: str,
    pdf_bytes: bytes,
    filename: str,
    user_email: str,
    org_id: int | None,
    facility_id: int | None,
) -> None:
    try:
        update_job(job_id, status="running", progress=5, message="Uploading PDF")
        safe_name = normalize_pdf_filename(filename)
        s3_bucket, s3_key = upload_pdf_to_s3(pdf_bytes, safe_name)
        textract_job_id = None
        textract_status = None
        if s3_bucket and s3_key:
            textract_job_id = start_textract_job(s3_bucket, s3_key)
            textract_status = "processing" if textract_job_id else None
        uploaded = client.files.create(
            file=(safe_name, BytesIO(pdf_bytes), "application/pdf"),
            purpose="user_data"
        )
        file_id = uploaded.id
        page_count = get_pdf_page_count(pdf_bytes)

        update_job(job_id, progress=18, message="Extracting structured data")
        facility = fetch_facility_for_org(facility_id, org_id) if org_id and facility_id else None
        facility_settings = get_facility_settings(facility_id)
        facility_profile = (
            f"Facility: {(facility.name if facility else 'Unknown')}.\n"
            f"Address: {facility_settings.get('address', '') or 'unknown'}.\n"
            f"Hard oxygen limit: max {max_oxygen_lpm(facility_id)} LPM via nasal cannula.\n"
            "Distance evaluation not implemented yet; still extract patient address. "
            "Primary diagnosis MUST be the reason for CURRENT hospitalization (not PMH). "
            "Extract exact payers from 'Primary Visit Coverage' and 'Secondary Visit Coverage' (or equivalent). "
            f"Medication high-cost rule: flag meds if estimated monthly cost exceeds ${high_cost_threshold(facility_id):,.0f}/month; "
            "costs are estimates and require manual verification."
        )

        system_text = (
            "You are an admissions clinical reviewer for SNF placement. Decision support only.\n"
            "The PDF may be long; you MUST scan the entire document.\n"
            "Populate every field; if missing use 'unknown' (or null for age if truly absent).\n\n"
            "STATUS FIELDS:\n"
            "- For each section with a status field, set status to present/unclear/not_mentioned.\n\n"
            "DEMOGRAPHICS:\n"
            "- Capture gender/sex if stated.\n\n"
            "MEDICARE QUALIFYING STAY:\n"
            "- Determine if there is a 3-midnight inpatient hospital stay (observation days do NOT count).\n"
            "- Set qualifying_stay to yes/no/unknown and capture inpatient_midnights if stated.\n"
            "- Include evidence quotes or dates supporting the determination.\n\n"
            "PRIMARY DIAGNOSIS:\n"
            "- primary_diagnosis.diagnosis MUST be the reason for CURRENT hospitalization/admission.\n"
            "- Do NOT use PMH as the primary diagnosis.\n\n"
            "WOUNDS:\n"
            "- Identify active wounds (skin tears, pressure/decubitus ulcers, MASD, surgical wounds).\n"
            "- If pressure ulcer present, capture stage (1-4). If multiple stage 2 ulcers, set pressure_ulcer_stage2_count >= 2.\n"
            "- List other wound types in other_wound_types.\n"
            "- Set lal_recommended to 'unknown' if not clear; deterministic rules will override.\n\n"
            "PAYERS (EXACT):\n"
            "- Copy payer names EXACTLY as written under coverage fields.\n"
            "- Use primary_source_field like 'Primary Visit Coverage' and secondary_source_field like 'Secondary Visit Coverage'.\n\n"
            "REFERRING HOSPITAL:\n"
            "- Capture the hospital or facility where the patient is currently admitted or discharged from.\n"
            "- Use the exact facility name as written in the packet.\n\n"
            "MEDICATIONS (DO NOT MISS):\n"
            "- Extract ALL medications found anywhere in the packet (home meds, inpatient meds, discharge meds, infusion meds, specialty therapies).\n"
            "- For each: name, dose, route, frequency. If not stated, use 'unknown' rather than omitting.\n"
            "- Exclude completed, discontinued, or held medications; do not list them.\n"
            "- Do NOT estimate prices here; the app will estimate in a second step.\n\n"
            "IV MEDICATIONS:\n"
            "- Identify ONLY active medications that require IV administration and are currently ordered/ongoing.\n"
            "- Exclude completed, discontinued, held, PRN-only without active IV orders, or non-IV routes.\n"
            "- List them in iv_medications with frequency and duration in days.\n"
            "- Use duration_days when stated; otherwise use null and include evidence.\n\n"
            "FALL RISK:\n"
            "- Include implied fall language (slipping/sliding from chair, found on floor, loss of balance, dizziness/orthostatics).\n\n"
            "OXYGEN:\n"
            "- Extract liters/min and delivery method; include CPAP/BiPAP if noted.\n\n"
            "DIALYSIS:\n"
            "- Capture dialysis status, type (hemo vs peritoneal), frequency, access site, location, transport, and any complications.\n\n"
            "SOCIAL / DISCHARGE RISK:\n"
            "- Flag homelessness, hoarding, APS, lack of caregiver support, unsafe home.\n\n"
            "ONCOLOGY:\n"
            "- Capture active chemotherapy or radiation explicitly.\n\n"
            "EVIDENCE:\n"
            "- For every evidence array, include page/source_field/quote when visible.\n"
            "- Do NOT guess page numbers. If the page is not explicitly visible, set page to null.\n"
            "- Use exact quoted text from the document; do not paraphrase.\n\n"
            "Return ONLY valid JSON matching the schema."
        )

        try:
            resp = client.responses.create(
                model=MODEL,
                input=[
                    {"role": "system", "content": [{"type": "input_text", "text": system_text}]},
                    {
                        "role": "user",
                        "content": [
                            {"type": "input_text", "text": f"Facility profile:\n{facility_profile}"},
                            {"type": "input_file", "file_id": file_id},
                        ],
                    },
                ],
                text={
                    "format": {
                        "type": "json_schema",
                        "name": ANALYSIS_SCHEMA["name"],
                        "schema": ANALYSIS_SCHEMA["schema"],
                        "strict": True
                    }
                },
                temperature=0.2
            )
        except Exception:
            app.logger.exception("OpenAI analysis failed in background job")
            raise

        data = safe_json_load(resp.output_text)
        if not data:
            raise RuntimeError("Model returned non-JSON output")

        data = coerce_analysis_payload(data)

        if page_count:
            update_job(job_id, progress=30, message="Deep scan for medications")
            chunked = []
            chunk_size = int(os.getenv("MEDS_CHUNK_SIZE", "12"))
            throttle_s = float(os.getenv("MEDS_THROTTLE_SECONDS", "2"))
            total_chunks = max(1, (page_count + chunk_size - 1) // chunk_size)
            for idx, start in enumerate(range(1, page_count + 1, chunk_size), start=1):
                end = min(page_count, start + chunk_size - 1)
                update_job(job_id, progress=30 + int((idx / total_chunks) * 40), message=f"Scanning meds pages {start}-{end}")
                chunked.extend(extract_meds_for_range(file_id, start, end, retries=2))
                time.sleep(throttle_s)
            data["medications"] = merge_med_lists(data.get("medications", []), chunked)

        remove_inactive_medications(data)
        add_missing_info_questions(data)
        apply_wound_rules(data)
        apply_evidence_page_map(data, pdf_bytes)

        update_job(job_id, progress=75, message="Estimating medication costs")
        apply_med_cost_flags(data, facility_id)

        update_job(job_id, progress=90, message="Deriving decision memo")
        derived = derive_risks_and_decision(data, facility_id)
        data.update({
            "final_decision": derived["final_decision"],
            "final_score_0_100": derived["final_score_0_100"],
            "policy_reasons": derived["policy_reasons"],
            "derived": derived["derived"],
            "section_layout": SECTION_LAYOUT,
            "max_oxygen_lpm": max_oxygen_lpm(facility_id),
            "high_cost_threshold_monthly_usd": high_cost_threshold(facility_id)
        })

        report_id = save_report(
            user_email,
            data,
            org_id,
            facility_id=facility_id,
            pdf_s3_bucket=s3_bucket,
            pdf_s3_key=s3_key,
            textract_job_id=textract_job_id,
            textract_status=textract_status,
        )
        log_audit(user_email, "report_created", report_id=report_id, org_id=org_id)
        if textract_job_id:
            start_textract_background(report_id, textract_job_id)

        update_job(job_id, status="done", progress=100, message="Complete", result=data)
    except Exception as e:
        app.logger.exception("run_analysis_job failed")
        update_job(job_id, status="error", error=str(e))

def stream_job(job_id: str):
    last_progress = -1
    last_send = time.monotonic()
    heartbeat_s = float(os.getenv("SSE_HEARTBEAT_SECONDS", "15"))
    while True:
        job = get_job(job_id)
        if not job:
            payload = json.dumps({"error": "Job not found"})
            yield f"event: error\ndata: {payload}\n\n"
            return
        status = job.get("status", "pending")
        progress = job.get("progress", 0)
        message = job.get("message", "")
        result_json = job.get("result_json")
        error = job.get("error")

        if progress != last_progress:
            payload = json.dumps({"progress": progress, "message": message})
            yield f"event: progress\ndata: {payload}\n\n"
            last_progress = progress
            last_send = time.monotonic()

        if status == "done":
            result_payload = result_json or "{}"
            yield f"event: result\ndata: {result_payload}\n\n"
            return
        if status == "error":
            yield f"event: error\ndata: {json.dumps({'error': error})}\n\n"
            return

        if time.monotonic() - last_send >= heartbeat_s:
            # Keep the SSE connection alive on long-running jobs.
            yield ": heartbeat\n\n"
            last_send = time.monotonic()

        time.sleep(0.6)

# -------------------------
# Routes
# -------------------------
@app.get("/")
def index():
    if is_global_admin():
        return redirect(url_for("admin_org_requests"))
    report_rows = []
    facilities = []
    facility_rollups = []
    selected_facility_id = None
    decision_counts = None
    page_num = 1
    page_size_num = 20
    total_pages = 1
    total_reports = 0
    avg_org_response = None
    org_id = current_user_org_id()
    if org_id:
        raw_facility_id = request.args.get("facility") or ""
        if raw_facility_id.isdigit():
            selected_facility_id = int(raw_facility_id)
        facilities = fetch_facilities_for_org(org_id, include_inactive=True)
        allowed_facility_ids = resolve_user_facility_access(current_user_email(), org_id)
        if allowed_facility_ids is not None:
            facilities = [fac for fac in facilities if fac.id in allowed_facility_ids]
        facility_map = {fac.id: fac for fac in facilities}
        if selected_facility_id and selected_facility_id not in facility_map:
            selected_facility_id = None
        page = request.args.get("page", "1")
        page_size = request.args.get("page_size", "20")
        try:
            page_num = max(1, int(page))
        except ValueError:
            page_num = 1
        try:
            page_size_num = min(100, max(5, int(page_size)))
        except ValueError:
            page_size_num = 20
        offset = (page_num - 1) * page_size_num
        rows = fetch_reports_for_org(
            org_id,
            facility_id=selected_facility_id,
            limit=page_size_num,
            offset=offset,
        )
        total_reports = count_reports_for_org(org_id, facility_id=selected_facility_id)
        total_pages = max(1, (total_reports + page_size_num - 1) // page_size_num)

        decision_counts = {"accept": 0, "needs_review": 0, "decline": 0, "unknown": 0}
        facility_counts: dict[int, dict[str, int]] = {}
        facility_response_totals: dict[int, dict[str, float]] = {}
        org_response_total = 0.0
        org_response_count = 0
        avg_org_response = None

        for report in rows:
            if allowed_facility_ids is not None and report.facility_id not in allowed_facility_ids:
                continue
            try:
                payload = json.loads(report.report_json)
            except json.JSONDecodeError:
                payload = {}
            decision = report.decision_value or payload.get("final_decision") or "unknown"
            if decision not in decision_counts:
                decision = "unknown"
            decision_counts[decision] += 1
            if report.facility_id:
                facility_bucket = facility_counts.setdefault(
                    report.facility_id,
                    {"accept": 0, "needs_review": 0, "decline": 0, "unknown": 0}
                )
                facility_bucket[decision] = facility_bucket.get(decision, 0) + 1
            if report.decision_first_at and report.created_at:
                delta = max(0, report.decision_first_at - report.created_at)
                if report.facility_id:
                    response_bucket = facility_response_totals.setdefault(
                        report.facility_id, {"total": 0.0, "count": 0}
                    )
                    response_bucket["total"] += delta
                    response_bucket["count"] += 1
                org_response_total += delta
                org_response_count += 1
            demo = payload.get("patient_demographics") or {}
            pay = payload.get("payors") or {}
            hosp = payload.get("referring_hospital") or {}
            source = pay.get("primary_source_field") or ""
            payer = pay.get("primary") or ""
            payer_display = f"{source}: {payer}".strip(": ") if source or payer else "unknown"
            facility = facility_map.get(report.facility_id)
            report_rows.append({
                "id": report.id,
                "created_at": format_ts_utc(report.created_at),
                "patient_name": demo.get("name") or "unknown",
                "hospital": hosp.get("name") or "unknown",
                "payer_source": payer_display,
                "final_decision": decision,
                "decision_status": report.decision_status or "",
                "facility_name": facility.name if facility else "Unassigned",
                "facility_id": report.facility_id,
            })

        facility_rollups = []
        for facility in facilities:
            counts = facility_counts.get(facility.id, {"accept": 0, "needs_review": 0, "decline": 0, "unknown": 0})
            response = facility_response_totals.get(facility.id, {"total": 0.0, "count": 0})
            avg_response = response["total"] / response["count"] if response["count"] else None
            facility_rollups.append({
                "id": facility.id,
                "name": facility.name,
                "status": facility.status,
                "counts": counts,
                "total": sum(counts.values()),
                "avg_response_label": format_response_time(avg_response) if avg_response is not None else "—",
            })
        avg_org_response = org_response_total / org_response_count if org_response_count else None
    return render_template(
        "index.html",
        user=session.get("user"),
        role=current_user_role(),
        is_global_admin=is_global_admin(),
        section_layout=SECTION_LAYOUT,
        max_oxygen_lpm=max_oxygen_lpm(),
        high_cost_threshold=high_cost_threshold(),
        report_rows=report_rows,
        facilities=facilities,
        facility_rollups=facility_rollups,
        selected_facility_id=selected_facility_id,
        org_decision_counts=decision_counts,
        org_avg_response_label=format_response_time(avg_org_response) if org_id else "—",
        page=page_num,
        page_size=page_size_num,
        total_pages=total_pages,
        total_reports=total_reports if org_id else 0,
    )

@app.get("/.well-known/epic-jwks-nonprod.json")
def epic_jwks_nonprod():
    jwks = build_epic_jwks("nonprod")
    if not jwks:
        return jsonify({"error": "Epic JWKS not configured"}), 503
    return jsonify(jwks)

@app.get("/.well-known/epic-jwks-prod.json")
def epic_jwks_prod():
    jwks = build_epic_jwks("prod")
    if not jwks:
        return jsonify({"error": "Epic JWKS not configured"}), 503
    return jsonify(jwks)

@app.route("/contact", methods=["GET", "POST"])
def contact():
    error = None
    success = False
    form = {"name": "", "email": "", "phone": "", "message": ""}
    form_token = session.get("contact_form_token") or uuid.uuid4().hex
    issued_at = int(session.get("contact_form_issued_at") or 0)
    if not issued_at:
        issued_at = int(time.time())
    session["contact_form_token"] = form_token
    session["contact_form_issued_at"] = issued_at

    if request.method == "POST":
        form["name"] = (request.form.get("name") or "").strip()
        form["email"] = (request.form.get("email") or "").strip()
        form["phone"] = (request.form.get("phone") or "").strip()
        form["message"] = (request.form.get("message") or "").strip()
        honeypot = (request.form.get("website") or "").strip()
        posted_token = (request.form.get("contact_token") or "").strip()
        client_ip = request.remote_addr or "unknown"
        too_fast = (time.time() - issued_at) < max(CONTACT_FORM_MIN_SECONDS, 0)
        too_many = client_ip != "unknown" and is_rate_limited(
            ("contact", client_ip),
            max(CONTACT_FORM_MAX_PER_HOUR, 1),
            max(CONTACT_RATE_WINDOW_SECONDS, 60),
        )
        token_mismatch = not posted_token or posted_token != form_token

        if honeypot or token_mismatch or too_fast or too_many:
            app.logger.warning(
                "Blocked contact submission ip=%s honeypot=%s token_mismatch=%s too_fast=%s too_many=%s",
                client_ip,
                bool(honeypot),
                token_mismatch,
                too_fast,
                too_many,
            )
            success = True
            form = {"name": "", "email": "", "phone": "", "message": ""}
        elif not form["name"] or not form["email"] or not form["message"]:
            error = "Name, email, and message are required."
        elif "@" not in form["email"]:
            error = "Please enter a valid email address."
        elif len(form["message"]) < 10:
            error = "Please add a bit more detail to your message."
        elif len(form["message"]) > 4000:
            error = "Message is too long. Please keep it under 4,000 characters."
        else:
            support_subject = f"AdmitIQ contact form: {form['name']}"
            support_body = (
                "New contact form submission:\n\n"
                f"Name: {form['name']}\n"
                f"Email: {form['email']}\n"
                f"Phone: {form['phone'] or 'n/a'}\n"
                f"IP: {request.remote_addr or 'unknown'}\n\n"
                "Message:\n"
                f"{form['message']}\n"
            )
            confirm_subject = "We received your AdmitIQ message"
            confirm_body = (
                f"Hi {form['name']},\n\n"
                "Thanks for reaching out to AdmitIQ. We received your message and "
                "will get back to you soon.\n\n"
                "Your message:\n"
                f"{form['message']}\n\n"
                "— AdmitIQ Support"
            )

            sent_support = send_email(SUPPORT_EMAIL, support_subject, support_body, reply_to=form["email"])
            sent_confirm = send_email(form["email"], confirm_subject, confirm_body)
            if sent_support and sent_confirm:
                success = True
                form = {"name": "", "email": "", "phone": "", "message": ""}
            else:
                error = "We could not send your message right now. Please try again later."

        form_token = uuid.uuid4().hex
        session["contact_form_token"] = form_token
        session["contact_form_issued_at"] = int(time.time())

    return render_template(
        "contact.html",
        user=session.get("user"),
        error=error,
        success=success,
        form=form,
        form_token=form_token,
        support_email=SUPPORT_EMAIL,
    )

@app.get("/terms")
def tos():
    return render_template(
        "tos.html",
        user=session.get("user"),
        support_email=SUPPORT_EMAIL,
    )

@app.get("/trust")
def trust():
    return redirect("https://trust.delve.co/sj-tech-llc")

@app.get("/privacy")
def privacy():
    return render_template(
        "privacy.html",
        user=session.get("user"),
        support_email=SUPPORT_EMAIL,
    )

@app.route("/security", methods=["GET", "POST"])
def security():
    error = None
    success = False
    form = {"name": "", "email": "", "company": "", "details": ""}

    if request.method == "POST":
        form["name"] = (request.form.get("name") or "").strip()
        form["email"] = (request.form.get("email") or "").strip()
        form["company"] = (request.form.get("company") or "").strip()
        form["details"] = (request.form.get("details") or "").strip()

        if not form["name"] or not form["email"] or not form["details"]:
            error = "Name, email, and details are required."
        elif "@" not in form["email"]:
            error = "Please enter a valid email address."
        else:
            subject = f"Security report: {form['name']}"
            body = (
                "New security report submission:\n\n"
                f"Name: {form['name']}\n"
                f"Email: {form['email']}\n"
                f"Company: {form['company'] or 'n/a'}\n"
                f"IP: {request.remote_addr or 'unknown'}\n\n"
                "Details:\n"
                f"{form['details']}\n"
            )
            sent = send_email(SUPPORT_EMAIL, subject, body, reply_to=form["email"])
            if sent:
                success = True
                form = {"name": "", "email": "", "company": "", "details": ""}
            else:
                error = "We could not send your report right now. Please try again later."

    return render_template(
        "security.html",
        user=session.get("user"),
        support_email=SUPPORT_EMAIL,
        error=error,
        success=success,
        form=form,
    )

@app.get("/changelog")
def changelog():
    changelog_path = os.path.join(app.root_path, "CHANGELOG.md")
    try:
        with open(changelog_path, "r", encoding="utf-8") as handle:
            changelog_text = handle.read().strip()
    except FileNotFoundError:
        changelog_text = "Changelog is not available."
    return render_template(
        "changelog.html",
        user=session.get("user"),
        changelog_text=changelog_text,
    )

@app.get("/diagnostics/openai")
@login_required
@role_required("admin")
def diagnostics_openai():
    api_key = os.getenv("OPENAI_API_KEY", "")
    return jsonify({
        "has_api_key": bool(api_key),
        "api_key_hint": mask_api_key(api_key),
        "openai_org": os.getenv("OPENAI_ORG", ""),
        "openai_project": os.getenv("OPENAI_PROJECT", ""),
        "openai_base_url": os.getenv("OPENAI_BASE_URL", ""),
        "model": MODEL,
        "meds_model": MEDS_MODEL,
    })

@app.post("/analyze")
@login_required
@role_required("admin", "reviewer")
def analyze():
    if is_global_admin():
        return jsonify({"error": "Insufficient permissions"}), 403
    if "report" not in request.files:
        return jsonify({"error": "Missing file field 'report'"}), 400

    f = request.files["report"]
    if not f.filename:
        return jsonify({"error": "No file selected"}), 400

    if not f.filename.lower().endswith(".pdf"):
        return jsonify({"error": "Please upload a PDF file (.pdf)."}), 400

    safe_name = normalize_pdf_filename(f.filename)
    pdf_bytes = f.read()
    if not pdf_bytes:
        return jsonify({"error": "Uploaded file is empty"}), 400
    if not pdf_bytes.startswith(b"%PDF"):
        return jsonify({"error": "Invalid PDF file."}), 400
    if not pdf_bytes.startswith(b"%PDF"):
        return jsonify({"error": "Invalid PDF file."}), 400

    org_id = current_user_org_id()
    facility_id = resolve_facility_id(org_id, request.form.get("facility_id"))
    if org_id and not facility_id:
        return jsonify({"error": "No active facilities available"}), 400
    if org_id and facility_id and not user_can_access_facility(current_user_email(), org_id, facility_id):
        return jsonify({"error": "Facility access denied"}), 403

    facility = fetch_facility_for_org(facility_id, org_id) if org_id and facility_id else None
    facility_settings = get_facility_settings(facility_id)
    uploaded = client.files.create(
        file=(safe_name, BytesIO(pdf_bytes), "application/pdf"),
        purpose="user_data"
    )
    file_id = uploaded.id
    page_count = get_pdf_page_count(pdf_bytes)

    facility_profile = (
        f"Facility: {(facility.name if facility else 'Unknown')}.\n"
        f"Address: {facility_settings.get('address', '') or 'unknown'}.\n"
        f"Hard oxygen limit: max {max_oxygen_lpm(facility_id)} LPM via nasal cannula.\n"
        "Distance evaluation not implemented yet; still extract patient address. "
        "Primary diagnosis MUST be the reason for CURRENT hospitalization (not PMH). "
        "Extract exact payers from 'Primary Visit Coverage' and 'Secondary Visit Coverage' (or equivalent). "
        f"Medication high-cost rule: flag meds if estimated monthly cost exceeds ${high_cost_threshold(facility_id):,.0f}/month; "
        "costs are estimates and require manual verification."
    )

    system_text = (
        "You are an admissions clinical reviewer for SNF placement. Decision support only.\n"
        "The PDF may be long; you MUST scan the entire document.\n"
        "Populate every field; if missing use 'unknown' (or null for age if truly absent).\n\n"
        "STATUS FIELDS:\n"
        "- For each section with a status field, set status to present/unclear/not_mentioned.\n\n"
        "DEMOGRAPHICS:\n"
        "- Capture gender/sex if stated.\n\n"
        "MEDICARE QUALIFYING STAY:\n"
        "- Determine if there is a 3-midnight inpatient hospital stay (observation days do NOT count).\n"
        "- Set qualifying_stay to yes/no/unknown and capture inpatient_midnights if stated.\n"
        "- Include evidence quotes or dates supporting the determination.\n\n"
        "PRIMARY DIAGNOSIS:\n"
        "- primary_diagnosis.diagnosis MUST be the reason for CURRENT hospitalization/admission.\n"
        "- Do NOT use PMH as the primary diagnosis.\n\n"
        "WOUNDS:\n"
        "- Identify active wounds (skin tears, pressure/decubitus ulcers, MASD, surgical wounds).\n"
        "- If pressure ulcer present, capture stage (1-4). If multiple stage 2 ulcers, set pressure_ulcer_stage2_count >= 2.\n"
        "- List other wound types in other_wound_types.\n"
        "- Set lal_recommended to 'unknown' if not clear; deterministic rules will override.\n\n"
        "PAYERS (EXACT):\n"
        "- Copy payer names EXACTLY as written under coverage fields.\n"
        "- Use primary_source_field like 'Primary Visit Coverage' and secondary_source_field like 'Secondary Visit Coverage'.\n\n"
        "REFERRING HOSPITAL:\n"
        "- Capture the hospital or facility where the patient is currently admitted or discharged from.\n"
        "- Use the exact facility name as written in the packet.\n\n"
        "MEDICATIONS (DO NOT MISS):\n"
        "- Extract ALL medications found anywhere in the packet (home meds, inpatient meds, discharge meds, infusion meds, specialty therapies).\n"
        "- For each: name, dose, route, frequency. If not stated, use 'unknown' rather than omitting.\n"
        "- Exclude completed, discontinued, or held medications; do not list them.\n"
        "- Do NOT estimate prices here; the app will estimate in a second step.\n\n"
        "IV MEDICATIONS:\n"
        "- Identify ONLY active medications that require IV administration and are currently ordered/ongoing.\n"
        "- Exclude completed, discontinued, held, PRN-only without active IV orders, or non-IV routes.\n"
        "- List them in iv_medications with frequency and duration in days.\n"
        "- Use duration_days when stated; otherwise use null and include evidence.\n\n"
        "FALL RISK:\n"
        "- Include implied fall language (slipping/sliding from chair, found on floor, loss of balance, dizziness/orthostatics).\n\n"
        "OXYGEN:\n"
        "- Extract liters/min and delivery method; include CPAP/BiPAP if noted.\n\n"
        "DIALYSIS:\n"
        "- Capture dialysis status, type (hemo vs peritoneal), frequency, access site, location, transport, and any complications.\n\n"
        "THERAPY FUNCTION:\n"
        "- For PT/OT/ST, include current functional level if stated (e.g., max assist, mod assist, min assist, SBA, independent).\n\n"
        "DIET / FEEDING:\n"
        "- Note diet/texture and whether feeding assistance is required.\n\n"
        "TUBES / DEVICES:\n"
        "- Extract NG/OG/G tubes and other devices with a specific evidence quote.\n\n"
        "SOCIAL / DISCHARGE RISK:\n"
        "- Flag homelessness, hoarding, APS, lack of caregiver support, unsafe home.\n\n"
        "ONCOLOGY:\n"
        "- Capture active chemotherapy or radiation explicitly.\n\n"
        "SURGICAL HISTORY:\n"
        "- Summarize surgeries from the past 12 months only.\n\n"
        "EVIDENCE:\n"
        "- For every evidence array, include page/source_field/quote when visible.\n"
        "- Do NOT guess page numbers. If the page is not explicitly visible, set page to null.\n"
        "- Use exact quoted text from the document; do not paraphrase.\n\n"
        "Return ONLY valid JSON matching the schema."
    )

    try:
        resp = client.responses.create(
            model=MODEL,
            input=[
                {"role": "system", "content": [{"type": "input_text", "text": system_text}]},
                {
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": f"Facility profile:\n{facility_profile}"},
                        {"type": "input_file", "file_id": file_id},
                    ],
                },
            ],
            text={
                "format": {
                    "type": "json_schema",
                    "name": ANALYSIS_SCHEMA["name"],
                    "schema": ANALYSIS_SCHEMA["schema"],
                    "strict": True
                }
            },
            temperature=0.2
        )
    except Exception as e:
        app.logger.exception("OpenAI analysis failed")
        return jsonify({"error": "Model request failed", "details": str(e)}), 502

    output_text = resp.output_text
    data = safe_json_load(output_text)
    if not data:
        return jsonify({"error": "Model returned non-JSON output", "raw": output_text}), 500
    data = coerce_analysis_payload(data)

    # Second pass: page-chunked meds extraction to improve recall on long PDFs
    if page_count:
        chunk_size = int(os.getenv("MEDS_CHUNK_SIZE", "12"))
        throttle_s = float(os.getenv("MEDS_THROTTLE_SECONDS", "2"))
        chunked_meds = extract_meds_by_page_ranges(file_id, page_count, chunk_size=chunk_size, throttle_s=throttle_s)
        data["medications"] = merge_med_lists(data.get("medications", []), chunked_meds)

    remove_inactive_medications(data)
    add_missing_info_questions(data)
    apply_wound_rules(data)
    apply_evidence_page_map(data, pdf_bytes)

    # Step 2: ChatGPT-based monthly cost estimate + deterministic >$3500 flag
    try:
        apply_med_cost_flags(data, facility_id)
    except Exception as e:
        app.logger.exception("Medication cost estimation failed")
        return jsonify({"error": "Medication cost estimation failed", "details": str(e)}), 502

    # Decision framework
    derived = derive_risks_and_decision(data, facility_id)
    data.update({
        "final_decision": derived["final_decision"],
        "final_score_0_100": derived["final_score_0_100"],
        "policy_reasons": derived["policy_reasons"],
        "derived": derived["derived"],
        "section_layout": SECTION_LAYOUT,
        "max_oxygen_lpm": max_oxygen_lpm(facility_id),
        "high_cost_threshold_monthly_usd": high_cost_threshold(facility_id)
    })

    return jsonify(scrub_nonfinite(data))

@app.post("/analyze_start")
@login_required
@role_required("admin", "reviewer")
def analyze_start():
    if is_global_admin():
        return jsonify({"error": "Insufficient permissions"}), 403
    if "report" not in request.files:
        return jsonify({"error": "Missing file field 'report'"}), 400

    f = request.files["report"]
    if not f.filename:
        return jsonify({"error": "No file selected"}), 400
    if not f.filename.lower().endswith(".pdf"):
        return jsonify({"error": "Please upload a PDF file (.pdf)."}), 400

    pdf_bytes = f.read()
    if not pdf_bytes:
        return jsonify({"error": "Uploaded file is empty"}), 400
    if not pdf_bytes.startswith(b"%PDF"):
        return jsonify({"error": "Invalid PDF file."}), 400

    org_id = current_user_org_id()
    facility_id = resolve_facility_id(org_id, request.form.get("facility_id"))
    if org_id and not facility_id:
        return jsonify({"error": "No active facilities available"}), 400
    if org_id and facility_id and not user_can_access_facility(current_user_email(), org_id, facility_id):
        return jsonify({"error": "Facility access denied"}), 403

    job_id = uuid4().hex
    create_job(job_id, current_user_email(), org_id)

    thread = threading.Thread(
        target=run_analysis_job,
        args=(job_id, pdf_bytes, f.filename, current_user_email(), org_id, facility_id),
        daemon=True
    )
    thread.start()
    return jsonify({"job_id": job_id})

@app.get("/analyze_stream/<job_id>")
@login_required
def analyze_stream(job_id: str):
    job = get_job(job_id)
    if not job:
        return jsonify({"error": "Job not found"}), 404
    if not can_access_job(job, current_user_email(), current_user_org_id(), is_global_admin()):
        return jsonify({"error": "Forbidden"}), 403
    headers = {
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",
        "Connection": "keep-alive",
    }
    return Response(stream_with_context(stream_job(job_id)), mimetype="text/event-stream", headers=headers)

@app.get("/analyze_status/<job_id>")
@login_required
@role_required("admin", "reviewer")
def analyze_status(job_id: str):
    job = get_job(job_id)
    if not job:
        return jsonify({"error": "Job not found"}), 404
    if not can_access_job(job, current_user_email(), current_user_org_id(), is_global_admin()):
        return jsonify({"error": "Forbidden"}), 403
    payload: dict[str, Any] = {
        "job_id": job["id"],
        "status": job["status"],
        "progress": job.get("progress", 0),
        "message": job.get("message", ""),
        "error": job.get("error"),
    }
    if job["status"] == "done" and job.get("result_json"):
        payload["result"] = safe_json_load(job["result_json"]) or {}
    return jsonify(payload)

@app.route("/login", methods=["GET", "POST"])
def login_page():
    error = ""
    if request.method == "POST":
        email = normalize_email(request.form.get("email", ""))
        password = request.form.get("password", "")
        next_url = request.form.get("next") or url_for("index")
        user = fetch_user_by_email(email)
        now_ts = int(time.time())
        is_global_admin_email = email == GLOBAL_ADMIN_EMAIL
        is_demo_email = email in DEMO_ADMIN_EMAILS
        if user and user.locked_until and user.locked_until <= now_ts:
            with SessionLocal() as session_db:
                db_user = session_db.get(User, user.id)
                if db_user:
                    db_user.locked_until = None
                    db_user.failed_login_attempts = 0
                    if is_global_admin_email:
                        db_user.is_global_admin = 1
                        db_user.status = "active"
                session_db.commit()
        if user and user.locked_until and user.locked_until > now_ts:
            error = "Too many attempts. Try again in a few minutes."
        elif not user or not user.password_hash:
            error = "Invalid email or password."
        elif not check_password_hash(user.password_hash, password):
            with SessionLocal() as session_db:
                db_user = session_db.get(User, user.id)
                if db_user:
                    db_user.failed_login_attempts = (db_user.failed_login_attempts or 0) + 1
                    if db_user.failed_login_attempts >= MAX_LOGIN_ATTEMPTS:
                        db_user.locked_until = now_ts + LOCKOUT_SECONDS
                        db_user.failed_login_attempts = 0
                session_db.commit()
            error = "Invalid email or password."
        else:
            with SessionLocal() as session_db:
                db_user = session_db.get(User, user.id)
                if db_user:
                    db_user.failed_login_attempts = 0
                    db_user.locked_until = None
                    if is_global_admin_email:
                        db_user.is_global_admin = 1
                        db_user.status = "active"
                session_db.commit()
            session.permanent = True
            org_override = None
            role_override = None
            if is_demo_email:
                org_override = get_demo_org()
                role_override = "admin"
                with SessionLocal() as session_db:
                    db_user = session_db.get(User, user.id)
                    if db_user:
                        db_user.org_id = org_override.id
                        db_user.role = "admin"
                        db_user.status = "active"
                        db_user.is_global_admin = 0
                    session_db.commit()
            session["user"] = {
                "email": user.email,
                "name": user.name,
                "picture": None
            }
            session["org_id"] = org_override.id if org_override else (None if is_global_admin_email else user.org_id)
            session["role"] = role_override or user.role or "reviewer"
            session["user_status"] = "active" if (is_global_admin_email or is_demo_email) else (user.status or "pending")
            if session["org_id"]:
                with SessionLocal() as session_db:
                    org = session_db.get(Organization, session["org_id"])
                    session["org_status"] = "active" if (is_global_admin_email or is_demo_email) else (org.status if org else "pending")
            else:
                session["org_status"] = "active" if is_global_admin_email else "pending"
            session["is_global_admin"] = True if is_global_admin_email else False
            session["reauth_at"] = time.time()
            log_audit(user.email, "login_password")
            if session["user_status"] != "active" or session["org_status"] != "active":
                return redirect(url_for("pending"))
            return redirect(next_url)
    return render_template("login.html", user=session.get("user"), error=error, next=request.args.get("next", ""))

@app.get("/login/google")
def login_google():
    if "google" not in oauth._clients:
        return jsonify({"error": "Google OAuth is not configured"}), 500
    next_url = request.args.get("next")
    if next_url:
        session["login_next"] = next_url
    redirect_uri = OAUTH_REDIRECT_URL or url_for("auth_callback", _external=True)
    return oauth.google.authorize_redirect(redirect_uri)

@app.route("/reauth", methods=["GET", "POST"])
def reauth():
    user_session = session.get("user")
    if not user_session:
        return redirect(url_for("login_page", next=request.path))
    if current_user_status() != "active" or current_org_status() != "active":
        return redirect(url_for("pending"))
    error = ""
    user = fetch_user_by_email(normalize_email(user_session.get("email", "")))
    if request.method == "POST":
        password = request.form.get("password", "")
        if not user or not user.password_hash:
            error = "Password re-authentication is not available for this account."
        elif not check_password_hash(user.password_hash, password):
            error = "Invalid password."
        else:
            session["reauth_at"] = time.time()
            log_audit(user.email, "reauth_password")
            next_url = session.pop("reauth_next", None) or url_for("index")
            return redirect(next_url)
    return render_template("reauth.html", user=session.get("user"), error=error, has_password=bool(user and user.password_hash))

@app.get("/reauth/google")
def reauth_google():
    session["reauth_next"] = session.get("reauth_next") or url_for("index")
    return redirect(url_for("login_google"))

@app.route("/signup", methods=["GET", "POST"])
def signup():
    error = ""
    if request.method == "POST":
        name = (request.form.get("name") or "").strip()
        email = normalize_email(request.form.get("email", ""))
        password = request.form.get("password", "")
        org_name = (request.form.get("org_name") or "").strip()
        next_url = request.form.get("next") or url_for("index")

        if not org_name:
            error = "Organization name is required."
        elif not name:
            error = "Name is required."
        elif not email or "@" not in email:
            error = "A valid email is required."
        else:
            pwd_error = validate_password(password)
            if pwd_error:
                error = pwd_error
            elif fetch_user_by_email(email):
                error = "An account with that email already exists."
            else:
                with SessionLocal() as session_db:
                    org = session_db.execute(
                        select(Organization).where(Organization.name == org_name)
                    ).scalar_one_or_none()
                if org:
                    user_role = "reviewer"
                    user_status = "pending_org" if org.status == "active" else "pending_global"
                else:
                    org = get_or_create_org(org_name, status="pending")
                    user_role = "admin"
                    user_status = "pending_global"
                user = create_user(
                    email=email,
                    name=name,
                    password=password,
                    org_id=org.id,
                    role=user_role,
                    status=user_status,
                    is_global_admin=1 if email == GLOBAL_ADMIN_EMAIL else 0
                )
                session.permanent = True
                session["user"] = {
                    "email": user.email,
                    "name": user.name,
                    "picture": None
                }
                session["org_id"] = user.org_id
                session["role"] = user.role or user_role
                session["user_status"] = user.status or user_status
                session["org_status"] = org.status
                session["is_global_admin"] = bool(user.is_global_admin)
                session["reauth_at"] = time.time()
                log_audit(user.email, "signup_password", org_id=user.org_id)
                return redirect(url_for("pending"))
    return render_template("signup.html", user=session.get("user"), error=error, next=request.args.get("next", ""))

@app.get(OAUTH_REDIRECT_PATH)
def auth_callback():
    if "google" not in oauth._clients:
        return jsonify({"error": "Google OAuth is not configured"}), 500
    token = oauth.google.authorize_access_token()
    user_info = oauth.google.get("userinfo").json()
    email = normalize_email(user_info.get("email", ""))
    is_global_admin_email = email == GLOBAL_ADMIN_EMAIL
    is_demo_email = email in DEMO_ADMIN_EMAILS
    name = (user_info.get("name") or email.split("@")[0] or "User").strip()
    org = get_default_org()
    if is_demo_email:
        org = get_demo_org()
    if is_global_admin_email:
        org = None
    if email:
        user = fetch_user_by_email(email)
        if not user:
            user = create_user(
                email=email,
                name=name,
                password=None,
                org_id=org.id if org else None,
                role="admin" if is_demo_email else "reviewer",
                status="active",
                is_global_admin=1 if is_global_admin_email else 0
            )
        elif is_demo_email and org:
            with SessionLocal() as session_db:
                db_user = session_db.get(User, user.id)
                if db_user:
                    db_user.org_id = org.id
                    db_user.role = "admin"
                    db_user.status = "active"
                    db_user.is_global_admin = 0
                session_db.commit()
    user = fetch_user_by_email(email)
    session.permanent = True
    session["user"] = {
        "email": email,
        "name": name,
        "picture": user_info.get("picture")
    }
    if is_demo_email:
        session["org_id"] = org.id if org else None
        session["role"] = "admin"
        session["user_status"] = "active"
        session["org_status"] = "active"
        session["is_global_admin"] = False
    elif is_global_admin_email:
        session["org_id"] = None
        session["role"] = "admin"
        session["user_status"] = "active"
        session["org_status"] = "active"
        session["is_global_admin"] = True
    else:
        session["org_id"] = user.org_id if user else (org.id if org else None)
        session["role"] = user.role if user else "reviewer"
        session["user_status"] = user.status if user else "active"
        session["org_status"] = org.status if org else "pending"
        session["is_global_admin"] = bool(user and user.is_global_admin)
    session["reauth_at"] = time.time()
    log_audit(email, "login_google")
    next_url = session.pop("reauth_next", None) or session.pop("login_next", None) or url_for("index")
    return redirect(next_url)

@app.get("/logout")
def logout():
    email = current_user_email()
    org_id = current_user_org_id()
    session.clear()
    if email and email != "unknown":
        log_audit(email, "logout", org_id=org_id)
    return redirect(url_for("index"))

@app.get("/pending")
def pending():
    if not session.get("user"):
        return redirect(url_for("login_page"))
    return render_template(
        "pending.html",
        user=session.get("user"),
        org_status=current_org_status(),
        user_status=current_user_status(),
        is_global_admin=is_global_admin()
    )

@app.get("/admin/org-requests")
def admin_org_requests():
    if not is_global_admin():
        return jsonify({"error": "Insufficient permissions"}), 403
    with SessionLocal() as session_db:
        orgs = session_db.execute(select(Organization).where(Organization.status == "pending")).scalars().all()
    org_rows = []
    for org in orgs:
        org_rows.append({
            "id": org.id,
            "name": org.name,
            "created_at": format_ts_utc(org.created_at),
        })
    return render_template("admin_org_requests.html", orgs=org_rows, user=session.get("user"))

@app.route("/admin/users", methods=["GET", "POST"])
def admin_users():
    if not is_global_admin():
        return jsonify({"error": "Insufficient permissions"}), 403
    error = ""
    message = ""
    if request.method == "POST":
        name = (request.form.get("name") or "").strip()
        email = normalize_email(request.form.get("email", ""))
        org_name = (request.form.get("org_name") or "").strip()
        role = (request.form.get("role") or "reviewer").strip()
        password = request.form.get("password") or ""
        make_global = request.form.get("is_global_admin") == "on"

        if make_global:
            org = get_admin_org()
            role = "admin"
            status = "active"
            is_global = 1
        else:
            if not org_name:
                error = "Organization name is required."
            elif role not in ("admin", "reviewer", "viewer"):
                error = "Invalid role."
            else:
                org = get_or_create_org(org_name, status="active")
            status = "active"
            is_global = 0

        if not error:
            if not name:
                error = "Name is required."
            elif not email or "@" not in email:
                error = "A valid email is required."

        if not error:
            with SessionLocal() as session_db:
                existing = session_db.execute(select(User).where(User.email == email)).scalar_one_or_none()
                if existing:
                    existing.name = name
                    existing.org_id = org.id
                    existing.role = role
                    existing.status = status
                    existing.is_global_admin = is_global
                    if password:
                        existing.password_hash = generate_password_hash(password)
                    session_db.commit()
                    if existing.org_id and not existing.is_global_admin:
                        assign_user_to_facilities(existing.id, existing.org_id)
                    message = "User updated."
                else:
                    user = User(
                        email=email,
                        name=name,
                        password_hash=generate_password_hash(password) if password else None,
                        org_id=org.id,
                        role=role,
                        status=status,
                        is_global_admin=is_global,
                        failed_login_attempts=0,
                        locked_until=None,
                        created_at=int(time.time())
                    )
                    session_db.add(user)
                    session_db.commit()
                    if user.org_id and not user.is_global_admin:
                        assign_user_to_facilities(user.id, user.org_id)
                    message = "User created."
            log_audit(current_user_email(), "admin_user_upsert", meta={"email": email, "role": role, "org": org.name})

    with SessionLocal() as session_db:
        users = session_db.execute(select(User).order_by(User.id.desc()).limit(100)).scalars().all()
        orgs = session_db.execute(select(Organization).order_by(Organization.name)).scalars().all()
        org_map = {org.id: org.name for org in orgs}
    return render_template(
        "admin_users.html",
        users=users,
        orgs=orgs,
        org_map=org_map,
        error=error,
        message=message,
        user=session.get("user")
    )

@app.get("/integrations")
@login_required
@role_required("admin")
def integrations():
    if is_global_admin():
        return jsonify({"error": "Insufficient permissions"}), 403
    return render_template(
        "integrations.html",
        user=session.get("user"),
        is_global_admin=is_global_admin()
    )

@app.get("/org/admin")
@login_required
@role_required("admin")
def org_admin():
    if is_global_admin():
        return jsonify({"error": "Insufficient permissions"}), 403
    return render_template(
        "org_admin.html",
        user=session.get("user")
    )

@app.get("/org/facilities")
@login_required
@role_required("admin")
def org_facilities():
    if is_global_admin():
        return jsonify({"error": "Insufficient permissions"}), 403
    org_id = current_user_org_id()
    if not org_id:
        return jsonify({"error": "Organization not set"}), 400
    facilities = fetch_facilities_for_org(org_id, include_inactive=True)
    return render_template(
        "org_facilities.html",
        facilities=facilities,
        error=request.args.get("error"),
        message=request.args.get("message"),
        user=session.get("user")
    )

@app.post("/org/facilities")
@login_required
@role_required("admin")
def org_facilities_create():
    if is_global_admin():
        return jsonify({"error": "Insufficient permissions"}), 403
    org_id = current_user_org_id()
    if not org_id:
        return jsonify({"error": "Organization not set"}), 400
    name = (request.form.get("name") or "").strip()
    if not name:
        return redirect(url_for("org_facilities", error="Facility name is required."))
    with SessionLocal() as session_db:
        existing = session_db.execute(
            select(Facility).where(Facility.org_id == org_id, func.lower(Facility.name) == name.lower())
        ).scalar_one_or_none()
        if existing:
            return redirect(url_for("org_facilities", error="Facility already exists."))
        facility = Facility(
            org_id=org_id,
            name=name,
            status="active",
            created_at=int(time.time())
        )
        session_db.add(facility)
        session_db.commit()
        session_db.refresh(facility)
        users = session_db.execute(select(User).where(User.org_id == org_id)).scalars().all()
        for user in users:
            session_db.add(UserFacility(user_id=user.id, facility_id=facility.id))
        session_db.commit()
    log_audit(current_user_email(), "facility_created", meta={"name": name}, org_id=org_id)
    return redirect(url_for("org_facilities", message="Facility added."))

@app.post("/org/facilities/<int:facility_id>/status")
@login_required
@role_required("admin")
def org_facility_status(facility_id: int):
    if is_global_admin():
        return jsonify({"error": "Insufficient permissions"}), 403
    org_id = current_user_org_id()
    if not org_id:
        return jsonify({"error": "Organization not set"}), 400
    status = (request.form.get("status") or "").strip().lower()
    if status not in {"active", "inactive"}:
        return jsonify({"error": "Invalid status"}), 400
    with SessionLocal() as session_db:
        facility = session_db.execute(
            select(Facility).where(Facility.id == facility_id, Facility.org_id == org_id)
        ).scalar_one_or_none()
        if not facility:
            return jsonify({"error": "Facility not found"}), 404
        facility.status = status
        session_db.commit()
    log_audit(current_user_email(), "facility_status_update", meta={"facility_id": facility_id, "status": status}, org_id=org_id)
    return redirect(url_for("org_facilities", message="Facility updated."))

@app.get("/org/decisions")
@login_required
@role_required("admin")
def org_decisions():
    if is_global_admin():
        return jsonify({"error": "Insufficient permissions"}), 403
    org_id = current_user_org_id()
    if not org_id:
        return jsonify({"error": "Organization not set"}), 400
    with SessionLocal() as session_db:
        facilities = session_db.execute(
            select(Facility).where(Facility.org_id == org_id)
        ).scalars().all()
        facility_map = {f.id: f for f in facilities}
        reports = session_db.execute(
            select(Report)
            .where(Report.org_id == org_id, Report.decision_status == "pending_admin")
            .order_by(Report.decision_last_at.desc().nullslast(), Report.id.desc())
        ).scalars().all()

    rows = []
    for report in reports:
        try:
            payload = json.loads(report.report_json)
        except json.JSONDecodeError:
            payload = {}
        demo = payload.get("patient_demographics") or {}
        hosp = payload.get("referring_hospital") or {}
        facility = facility_map.get(report.facility_id)
        rows.append({
            "id": report.id,
            "patient_name": demo.get("name") or "unknown",
            "hospital": hosp.get("name") or "unknown",
            "facility_name": facility.name if facility else "Unassigned",
            "decision_value": report.decision_value or "unknown",
            "submitted_by": report.decision_first_by or "unknown",
            "submitted_at": format_ts_utc(report.decision_first_at) if report.decision_first_at else "unknown",
        })

    return render_template(
        "org_decisions.html",
        reports=rows,
        message=request.args.get("message"),
        error=request.args.get("error"),
        user=session.get("user"),
    )

@app.get("/org/users")
@login_required
@role_required("admin")
def org_users():
    if is_global_admin():
        return jsonify({"error": "Insufficient permissions"}), 403
    org_id = current_user_org_id()
    if not org_id:
        return jsonify({"error": "Organization not set"}), 400
    with SessionLocal() as session_db:
        users = session_db.execute(
            select(User).where(User.org_id == org_id).order_by(User.name.asc())
        ).scalars().all()
        facilities = session_db.execute(
            select(Facility).where(Facility.org_id == org_id).order_by(Facility.name.asc())
        ).scalars().all()
        facility_ids = [f.id for f in facilities]
        facility_map = {f.id: f for f in facilities}
        user_facility_map: dict[int, set[int]] = {}
        if facility_ids:
            rows = session_db.execute(
                select(UserFacility).where(UserFacility.facility_id.in_(facility_ids))
            ).scalars().all()
            for row in rows:
                user_facility_map.setdefault(row.user_id, set()).add(row.facility_id)
    return render_template(
        "org_users.html",
        users=users,
        facilities=facilities,
        facility_map=facility_map,
        user_facility_map=user_facility_map,
        message=request.args.get("message"),
        error=request.args.get("error"),
        user=session.get("user"),
    )

@app.post("/org/users/<int:user_id>/facilities")
@login_required
@role_required("admin")
def org_user_facilities_update(user_id: int):
    if is_global_admin():
        return jsonify({"error": "Insufficient permissions"}), 403
    org_id = current_user_org_id()
    if not org_id:
        return jsonify({"error": "Organization not set"}), 400
    with SessionLocal() as session_db:
        user = session_db.get(User, user_id)
        if not user or user.org_id != org_id:
            return jsonify({"error": "User not found"}), 404
        facilities = session_db.execute(
            select(Facility).where(Facility.org_id == org_id)
        ).scalars().all()
        facility_ids = {f.id for f in facilities}
        selected_ids = []
        for raw in request.form.getlist("facility_ids"):
            if raw.isdigit():
                val = int(raw)
                if val in facility_ids:
                    selected_ids.append(val)
        if facility_ids:
            session_db.execute(
                delete(UserFacility).where(
                    UserFacility.user_id == user_id,
                    UserFacility.facility_id.in_(facility_ids)
                )
            )
        for facility_id in selected_ids:
            session_db.add(UserFacility(user_id=user_id, facility_id=facility_id))
        session_db.commit()
    log_audit(current_user_email(), "user_facilities_updated", meta={"user_id": user_id, "facility_ids": selected_ids})
    return redirect(url_for("org_users", message="User access updated."))

@app.get("/audit-logs")
@login_required
@reauth_required
def audit_logs():
    if not is_global_admin() and current_user_role() != "admin":
        return jsonify({"error": "Insufficient permissions"}), 403

    selected_org_id = None
    org_name = None
    if is_global_admin():
        org_id_param = request.args.get("org_id", "").strip()
        if org_id_param.isdigit():
            selected_org_id = int(org_id_param)
    else:
        selected_org_id = current_user_org_id()

    logs = []
    page = request.args.get("page", "1")
    page_size = request.args.get("page_size", "50")
    try:
        page_num = max(1, int(page))
    except ValueError:
        page_num = 1
    try:
        page_size_num = min(200, max(10, int(page_size)))
    except ValueError:
        page_size_num = 50
    offset = (page_num - 1) * page_size_num
    with SessionLocal() as session_db:
        orgs = session_db.execute(select(Organization).order_by(Organization.name)).scalars().all()
        org_map = {org.id: org.name for org in orgs}
        if selected_org_id:
            org_name = org_map.get(selected_org_id)
            total_logs = session_db.execute(
                select(func.count())
                .select_from(AuditLog)
                .where(AuditLog.org_id == selected_org_id)
            ).scalar_one()
            logs = session_db.execute(
                select(AuditLog)
                .where(AuditLog.org_id == selected_org_id)
                .order_by(AuditLog.ts.desc())
                .limit(page_size_num)
                .offset(offset)
            ).scalars().all()
        else:
            total_logs = 0

    rows = []
    for item in logs:
        rows.append({
            "ts": format_ts_utc(item.ts, with_seconds=True),
            "user_email": item.user_email,
            "action": item.action,
            "report_id": item.report_id,
            "meta": item.meta,
        })

    return render_template(
        "audit_logs.html",
        logs=rows,
        orgs=orgs,
        selected_org_id=selected_org_id,
        selected_org_name=org_name,
        user=session.get("user"),
        is_global_admin=is_global_admin(),
        page=page_num,
        page_size=page_size_num,
        total_pages=max(1, (total_logs + page_size_num - 1) // page_size_num) if total_logs else 1,
        total_logs=total_logs,
    )

@app.post("/admin/users/<int:user_id>/delete")
def admin_user_delete(user_id: int):
    if not is_global_admin():
        return jsonify({"error": "Insufficient permissions"}), 403
    current_email = current_user_email()
    with SessionLocal() as session_db:
        user = session_db.get(User, user_id)
        if not user:
            return jsonify({"error": "User not found"}), 404
        if user.email == current_email or user.is_global_admin:
            return jsonify({"error": "Cannot delete a global admin or yourself."}), 400
        session_db.delete(user)
        session_db.commit()
    log_audit(current_email, "admin_user_delete", meta={"user_id": user_id})
    return redirect(url_for("admin_users"))

@app.post("/admin/org-requests/<int:org_id>/approve")
def approve_org(org_id: int):
    if not is_global_admin():
        return jsonify({"error": "Insufficient permissions"}), 403
    with SessionLocal() as session_db:
        org = session_db.get(Organization, org_id)
        if not org:
            return jsonify({"error": "Organization not found"}), 404
        org.status = "active"
        pending_users = session_db.execute(
            select(User).where(User.org_id == org_id, User.status == "pending_global")
        ).scalars().all()
        for user in pending_users:
            user.status = "active"
        session_db.commit()
    log_audit(current_user_email(), "org_approved", meta={"org_id": org_id}, org_id=org_id)
    return redirect(url_for("admin_org_requests"))

@app.post("/admin/org-requests/<int:org_id>/reject")
def reject_org(org_id: int):
    if not is_global_admin():
        return jsonify({"error": "Insufficient permissions"}), 403
    with SessionLocal() as session_db:
        org = session_db.get(Organization, org_id)
        if not org:
            return jsonify({"error": "Organization not found"}), 404
        org.status = "rejected"
        session_db.execute(
            text("UPDATE users SET status = 'rejected' WHERE org_id = :org_id AND status = 'pending_global'"),
            {"org_id": org_id}
        )
        session_db.commit()
    log_audit(current_user_email(), "org_rejected", meta={"org_id": org_id}, org_id=org_id)
    return redirect(url_for("admin_org_requests"))

@app.get("/org/approvals")
@login_required
@role_required("admin")
def org_user_approvals():
    if is_global_admin():
        return jsonify({"error": "Insufficient permissions"}), 403
    org_id = current_user_org_id()
    if not org_id:
        return jsonify({"error": "Organization not set"}), 400
    with SessionLocal() as session_db:
        users = session_db.execute(
            select(User).where(User.org_id == org_id, User.status == "pending_org")
        ).scalars().all()
    return render_template("org_user_approvals.html", users=users, user=session.get("user"))

@app.post("/org/approvals/<int:user_id>/approve")
@login_required
@role_required("admin")
def approve_org_user(user_id: int):
    if is_global_admin():
        return jsonify({"error": "Insufficient permissions"}), 403
    org_id = current_user_org_id()
    if not org_id:
        return jsonify({"error": "Organization not set"}), 400
    with SessionLocal() as session_db:
        user = session_db.get(User, user_id)
        if not user or user.org_id != org_id:
            return jsonify({"error": "User not found"}), 404
        user.status = "active"
        session_db.commit()
    facilities = fetch_facilities_for_org(org_id)
    if facilities:
        with SessionLocal() as session_db:
            for facility in facilities:
                exists = session_db.execute(
                    select(UserFacility).where(
                        UserFacility.user_id == user_id,
                        UserFacility.facility_id == facility.id
                    )
                ).scalar_one_or_none()
                if not exists:
                    session_db.add(UserFacility(user_id=user_id, facility_id=facility.id))
            session_db.commit()
    log_audit(current_user_email(), "user_approved", meta={"user_id": user_id})
    return redirect(url_for("org_user_approvals"))

@app.post("/org/approvals/<int:user_id>/reject")
@login_required
@role_required("admin")
def reject_org_user(user_id: int):
    if is_global_admin():
        return jsonify({"error": "Insufficient permissions"}), 403
    org_id = current_user_org_id()
    if not org_id:
        return jsonify({"error": "Organization not set"}), 400
    with SessionLocal() as session_db:
        user = session_db.get(User, user_id)
        if not user or user.org_id != org_id:
            return jsonify({"error": "User not found"}), 404
        user.status = "rejected"
        session_db.commit()
    log_audit(current_user_email(), "user_rejected", meta={"user_id": user_id})
    return redirect(url_for("org_user_approvals"))

@app.route("/settings", methods=["GET", "POST"])
@login_required
@role_required("admin")
@reauth_required
def settings():
    if is_global_admin():
        return jsonify({"error": "Insufficient permissions"}), 403
    org_id = current_user_org_id()
    if not org_id:
        return jsonify({"error": "Organization not set"}), 400
    facilities = fetch_facilities_for_org(org_id)
    if not facilities:
        return jsonify({"error": "No facilities configured"}), 400
    return redirect(url_for("facility_settings", facility_id=facilities[0].id))

@app.route("/org/facilities/<int:facility_id>/settings", methods=["GET", "POST"])
@login_required
@role_required("admin")
@reauth_required
def facility_settings(facility_id: int):
    if is_global_admin():
        return jsonify({"error": "Insufficient permissions"}), 403
    org_id = current_user_org_id()
    if not org_id:
        return jsonify({"error": "Organization not set"}), 400
    facility = fetch_facility_for_org(facility_id, org_id)
    if not facility:
        return jsonify({"error": "Facility not found"}), 404

    message = ""
    error = ""
    if request.method == "POST":
        try:
            payload = {
                "address": (request.form.get("address") or "").strip(),
                "max_oxygen_lpm_nc": float(request.form.get("max_oxygen_lpm_nc") or 0),
                "max_miles": float(request.form.get("max_miles") or 0),
                "high_cost_threshold_monthly_usd": float(
                    request.form.get("high_cost_threshold_monthly_usd") or high_cost_threshold(facility_id)
                ),
            }
            save_facility_settings(facility_id, payload)
            message = "Settings saved."
        except Exception as e:
            error = f"Failed to save settings: {e}"

    cfg = get_facility_settings(facility_id)
    return render_template(
        "settings.html",
        cfg=cfg,
        facility=facility,
        max_oxygen_lpm=max_oxygen_lpm(facility_id),
        max_miles=max_distance_miles(facility_id),
        high_cost_threshold=high_cost_threshold(facility_id),
        message=message,
        error=error
    )

@app.get("/reports")
@login_required
@role_required("admin", "reviewer", "viewer")
@reauth_required
def reports_index():
    if is_global_admin():
        return jsonify({"error": "Insufficient permissions"}), 403
    return redirect(url_for("index"))

@app.post("/reports/<int:report_id>/delete")
@login_required
@reauth_required
def report_delete(report_id: int):
    if is_global_admin():
        return jsonify({"error": "Insufficient permissions"}), 403
    if current_user_role() != "admin" and not is_global_admin():
        return jsonify({"error": "Insufficient permissions"}), 403
    org_id = current_user_org_id()
    if not org_id:
        return jsonify({"error": "Organization not set"}), 400
    with SessionLocal() as session_db:
        report = session_db.execute(
            select(Report).where(Report.id == report_id, Report.org_id == org_id)
        ).scalar_one_or_none()
        if not report:
            return jsonify({"error": "Report not found"}), 404
        if not can_access_report(report, current_user_email(), org_id):
            return jsonify({"error": "Insufficient permissions"}), 403
        session_db.delete(report)
        session_db.commit()
    log_audit(current_user_email(), "report_delete", report_id=report_id, org_id=org_id)
    return redirect(url_for("reports_index"))

@app.post("/reports/<int:report_id>/decision")
@login_required
@role_required("admin", "reviewer")
def report_decision(report_id: int):
    if is_global_admin():
        return jsonify({"error": "Insufficient permissions"}), 403
    org_id = current_user_org_id()
    if not org_id:
        return jsonify({"error": "Organization not set"}), 400
    payload = request.get_json(silent=True) or {}
    decision = (payload.get("decision") or "").strip()
    note = (payload.get("note") or "").strip()
    if decision not in ("accept", "decline", "needs_review"):
        return jsonify({"error": "Invalid decision"}), 400
    with SessionLocal() as session_db:
        report = session_db.execute(
            select(Report).where(Report.id == report_id, Report.org_id == org_id)
        ).scalar_one_or_none()
        if not report:
            return jsonify({"error": "Report not found"}), 404
        if not can_access_report(report, current_user_email(), org_id):
            return jsonify({"error": "Insufficient permissions"}), 403
        now_ts = int(time.time())
        if not report.decision_first_at:
            report.decision_first_at = now_ts
            report.decision_first_by = current_user_email()
        report.decision_last_at = now_ts
        report.decision_last_by = current_user_email()
        report.decision_value = decision
        report.decision_note = note or report.decision_note
        if current_user_role() == "admin":
            report.decision_status = "verified"
            report.decision_verified_at = now_ts
            report.decision_verified_by = current_user_email()
            action = "decision_finalized"
        else:
            report.decision_status = "pending_admin"
            report.decision_verified_at = None
            report.decision_verified_by = None
            action = "decision_submitted"
        session_db.commit()
        response_payload = {
            "status": report.decision_status,
            "decision": report.decision_value,
            "verified_by": report.decision_verified_by,
            "verified_at": report.decision_verified_at,
            "submitted_at": report.decision_first_at,
        }
    log_audit(current_user_email(), action, report_id=report_id, org_id=org_id, meta={"decision": decision, "note": note})
    return jsonify(response_payload)

@app.post("/org/decisions/<int:report_id>/verify")
@login_required
@role_required("admin")
def verify_decision(report_id: int):
    if is_global_admin():
        return jsonify({"error": "Insufficient permissions"}), 403
    org_id = current_user_org_id()
    if not org_id:
        return jsonify({"error": "Organization not set"}), 400
    decision = (request.form.get("decision") or "").strip()
    note = (request.form.get("note") or "").strip()
    if decision not in ("accept", "decline", "needs_review"):
        return jsonify({"error": "Invalid decision"}), 400
    with SessionLocal() as session_db:
        report = session_db.execute(
            select(Report).where(Report.id == report_id, Report.org_id == org_id)
        ).scalar_one_or_none()
        if not report:
            return jsonify({"error": "Report not found"}), 404
        now_ts = int(time.time())
        if not report.decision_first_at:
            report.decision_first_at = now_ts
            report.decision_first_by = current_user_email()
        report.decision_last_at = now_ts
        report.decision_last_by = current_user_email()
        report.decision_value = decision
        report.decision_status = "verified"
        report.decision_verified_at = now_ts
        report.decision_verified_by = current_user_email()
        report.decision_note = note or report.decision_note
        session_db.commit()
    log_audit(current_user_email(), "decision_verified", report_id=report_id, org_id=org_id, meta={"decision": decision, "note": note})
    return redirect(url_for("org_decisions", message="Decision verified."))

@app.post("/reports/delete_all")
@login_required
@reauth_required
def reports_delete_all():
    if is_global_admin():
        return jsonify({"error": "Insufficient permissions"}), 403
    if current_user_role() != "admin" and not is_global_admin():
        return jsonify({"error": "Insufficient permissions"}), 403
    org_id = current_user_org_id()
    if not org_id:
        return jsonify({"error": "Organization not set"}), 400
    with SessionLocal() as session_db:
        session_db.execute(
            text("DELETE FROM reports WHERE org_id = :org_id"),
            {"org_id": org_id}
        )
        session_db.commit()
    log_audit(current_user_email(), "reports_delete_all", org_id=org_id)
    return redirect(url_for("reports_index"))

@app.get("/reports/<int:report_id>")
@login_required
@role_required("admin", "reviewer", "viewer")
@reauth_required
def report_detail(report_id: int):
    if is_global_admin():
        return jsonify({"error": "Insufficient permissions"}), 403
    user_email = current_user_email()
    org_id = current_user_org_id()
    if not org_id:
        return jsonify({"error": "Organization not set"}), 400
    report = fetch_report_for_org(report_id, org_id)
    if not report:
        return jsonify({"error": "Report not found"}), 404
    if not can_access_report(report, user_email, org_id):
        return jsonify({"error": "Insufficient permissions"}), 403
    log_audit(user_email, "report_view_json", report_id=report_id)
    payload = json.loads(report.report_json)
    payload["pdf"] = {
        "available": bool(report.pdf_s3_key),
        "textract_status": report.textract_status or "unknown",
        "textract_error": report.textract_error,
        "report_id": report_id,
    }
    payload["decision"] = {
        "status": report.decision_status,
        "value": report.decision_value,
        "first_at": report.decision_first_at,
        "first_by": report.decision_first_by,
        "last_at": report.decision_last_at,
        "last_by": report.decision_last_by,
        "verified_at": report.decision_verified_at,
        "verified_by": report.decision_verified_by,
        "note": report.decision_note,
    }
    return jsonify(scrub_nonfinite(payload))

@app.get("/reports/<int:report_id>/pdf-url")
@login_required
@role_required("admin", "reviewer", "viewer")
@reauth_required
def report_pdf_url(report_id: int):
    if is_global_admin():
        return jsonify({"error": "Insufficient permissions"}), 403
    org_id = current_user_org_id()
    if not org_id:
        return jsonify({"error": "Organization not set"}), 400
    report = fetch_report_for_org(report_id, org_id)
    if not report or not report.pdf_s3_key:
        return jsonify({"error": "PDF not found"}), 404
    if not can_access_report(report, current_user_email(), org_id):
        return jsonify({"error": "Insufficient permissions"}), 403

    return jsonify({"url": url_for("report_pdf_proxy", report_id=report_id)})

@app.get("/reports/<int:report_id>/pdf")
@login_required
@role_required("admin", "reviewer", "viewer")
@reauth_required
def report_pdf_proxy(report_id: int):
    if is_global_admin():
        return jsonify({"error": "Insufficient permissions"}), 403
    org_id = current_user_org_id()
    if not org_id:
        return jsonify({"error": "Organization not set"}), 400
    report = fetch_report_for_org(report_id, org_id)
    if not report or not report.pdf_s3_key:
        return jsonify({"error": "PDF not found"}), 404
    if not can_access_report(report, current_user_email(), org_id):
        return jsonify({"error": "Insufficient permissions"}), 403

    try:
        obj = S3_CLIENT.get_object(
            Bucket=report.pdf_s3_bucket or S3_BUCKET,
            Key=report.pdf_s3_key,
        )
    except Exception as exc:
        return jsonify({"error": str(exc)}), 502

    body = obj["Body"].read()
    resp = Response(body, mimetype="application/pdf")
    resp.headers["Content-Length"] = str(len(body))
    resp.headers["Cache-Control"] = "private, max-age=60"
    return resp

@app.get("/reports/<int:report_id>/evidence")
@login_required
@role_required("admin", "reviewer", "viewer")
@reauth_required
def report_evidence(report_id: int):
    if is_global_admin():
        return jsonify({"error": "Insufficient permissions"}), 403
    org_id = current_user_org_id()
    if not org_id:
        return jsonify({"error": "Organization not set"}), 400
    report = fetch_report_for_org(report_id, org_id)
    if not report:
        return jsonify({"error": "Report not found"}), 404
    if not can_access_report(report, current_user_email(), org_id):
        return jsonify({"error": "Insufficient permissions"}), 403
    quote = (request.args.get("quote") or "").strip()
    page_str = request.args.get("page") or ""
    page_number = int(page_str) if page_str.isdigit() else None
    matches = find_textract_matches(report_id, quote, page_number=page_number)
    return jsonify({"matches": matches})

@app.get("/reports/<int:report_id>/view")
@login_required
@role_required("admin", "reviewer", "viewer")
@reauth_required
def report_view(report_id: int):
    if is_global_admin():
        return jsonify({"error": "Insufficient permissions"}), 403
    org_id = current_user_org_id()
    if not org_id:
        return jsonify({"error": "Organization not set"}), 400
    report = fetch_report_for_org(report_id, org_id)
    if not report:
        return render_template(
            "report_view.html",
            report_id=report_id,
            error_message="Report not found.",
        ), 404
    if not can_access_report(report, current_user_email(), org_id):
        return render_template(
            "report_view.html",
            report_id=report_id,
            error_message="You do not have access to this report.",
        ), 403
    log_audit(current_user_email(), "report_view_page", report_id=report_id)
    return render_template(
        "report_view.html",
        report_id=report_id,
        user_role=current_user_role()
    )

start_epic_poller()

@app.errorhandler(400)
def bad_request_error(error):
    return render_template(
        "error.html",
        status_code=400,
        title="Bad request",
        message="That request could not be processed.",
    ), 400

@app.errorhandler(403)
def forbidden_error(error):
    return render_template(
        "error.html",
        status_code=403,
        title="Access denied",
        message="You do not have permission to view this page.",
    ), 403

@app.errorhandler(404)
def not_found_error(error):
    return render_template(
        "error.html",
        status_code=404,
        title="Page not found",
        message="The page you are looking for does not exist.",
    ), 404

@app.errorhandler(500)
def internal_error(error):
    return render_template(
        "error.html",
        status_code=500,
        title="Something went wrong",
        message="An unexpected error occurred. Please try again.",
    ), 500

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)

#empty
