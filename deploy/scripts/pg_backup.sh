#!/usr/bin/env bash
set -euo pipefail

set -a
source /home/ubuntu/admitiq/app/.env
set +a

DB_URL="${DATABASE_URL:?DATABASE_URL not set}"
BACKUP_DIR=/var/backups/postgres
DATE=$(date +%F_%H%M)
S3_BUCKET="s3://admitiq"

DB_NAME=$(python3 - <<'PY'
import os, urllib.parse
u=urllib.parse.urlparse(os.environ["DATABASE_URL"])
print(u.path.lstrip("/"))
PY
)
DB_USER=$(python3 - <<'PY'
import os, urllib.parse
u=urllib.parse.urlparse(os.environ["DATABASE_URL"])
print(u.username or "")
PY
)

FILE="$BACKUP_DIR/${DB_NAME}_${DATE}.sql.gz"

mkdir -p "$BACKUP_DIR"
pg_dump -h 127.0.0.1 -U "$DB_USER" "$DB_NAME" | gzip > "$FILE"

find "$BACKUP_DIR" -type f -name "${DB_NAME}_*.sql.gz" -mtime +14 -delete

aws s3 cp "$FILE" "$S3_BUCKET/db-backups/"
