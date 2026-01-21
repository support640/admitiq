BEGIN;

-- Seed facilities for the org that owns the target user, then distribute
-- existing reports across those facilities for demo rollups.
WITH target_org AS (
  SELECT org_id
  FROM users
  WHERE lower(email) = 'skalam02@gmail.com'
  LIMIT 1
),
new_facilities AS (
  INSERT INTO facilities (org_id, name, status, created_at)
  SELECT org_id, name, status, EXTRACT(EPOCH FROM now())::int
  FROM target_org,
  (VALUES
    ('Main Facility', 'active'),
    ('North Campus', 'active'),
    ('South Campus', 'active'),
    ('West Rehab', 'inactive')
  ) AS v(name, status)
  ON CONFLICT DO NOTHING
  RETURNING id, name
),
facilities_all AS (
  SELECT id
  FROM facilities
  WHERE org_id = (SELECT org_id FROM target_org)
),
ranked_reports AS (
  SELECT r.id, row_number() OVER (ORDER BY r.id) AS rn
  FROM reports r
  WHERE r.org_id = (SELECT org_id FROM target_org)
),
facility_list AS (
  SELECT id, row_number() OVER (ORDER BY id) AS rn, count(*) OVER () AS total
  FROM facilities_all
)
UPDATE reports r
SET facility_id = f.id
FROM ranked_reports rr
JOIN facility_list f
  ON ((rr.rn - 1) % f.total) + 1 = f.rn
WHERE r.id = rr.id
  AND r.facility_id IS NULL;

COMMIT;
