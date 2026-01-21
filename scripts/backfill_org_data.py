import sys
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[1]
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from app import backfill_org_scopes, backfill_facility_scopes, backfill_user_facilities


def main() -> None:
    backfill_org_scopes()
    backfill_facility_scopes()
    backfill_user_facilities()


if __name__ == "__main__":
    main()
