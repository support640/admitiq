from app import backfill_org_scopes, backfill_facility_scopes, backfill_user_facilities


def main() -> None:
    backfill_org_scopes()
    backfill_facility_scopes()
    backfill_user_facilities()


if __name__ == "__main__":
    main()
