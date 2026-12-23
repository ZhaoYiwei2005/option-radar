#!/usr/bin/env bash
# ==============================================================================
# Options Radar — Safe SQLite WAL Hot Backup to local archive & AWS S3
# Uses SQLite's online `.backup` API (never raw `cp`) to prevent WAL corruption.
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKEND_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
BACKUP_DIR="${BACKUP_DIR:-/var/backups/options-radar}"
CONTAINER_NAME="${CONTAINER_NAME:-options-radar-api}"
TIMESTAMP="$(date -u +"%Y%m%dT%H%M%SZ")"
RETENTION_DAYS="${RETENTION_DAYS:-30}"

if [ -f "${BACKEND_DIR}/.env" ]; then
  set -a
  # shellcheck disable=SC1091
  source "${BACKEND_DIR}/.env"
  set +a
fi

mkdir -p "${BACKUP_DIR}"
LOCAL_SQLITE="${BACKUP_DIR}/options_radar_${TIMESTAMP}.db"
LOCAL_GZ="${LOCAL_SQLITE}.gz"

echo "[$(date -u +"%Y-%m-%dT%H:%M:%SZ")] Starting SQLite online backup..."

if docker ps --format '{{.Names}}' | grep -qx "${CONTAINER_NAME}"; then
  docker exec "${CONTAINER_NAME}" sqlite3 /data/options_radar.db ".backup /tmp/radar_backup.db"
  docker cp "${CONTAINER_NAME}:/tmp/radar_backup.db" "${LOCAL_SQLITE}"
  docker exec "${CONTAINER_NAME}" rm -f /tmp/radar_backup.db
else
  DB_FILE="${DB_PATH:-${BACKEND_DIR}/data/options_radar.db}"
  if [ ! -f "${DB_FILE}" ]; then
    echo "Database file not found at ${DB_FILE}" >&2
    exit 1
  fi
  sqlite3 "${DB_FILE}" ".backup '${LOCAL_SQLITE}'"
fi

gzip -f "${LOCAL_SQLITE}"
echo "Created local backup: ${LOCAL_GZ}"

if [ -n "${S3_BACKUP_BUCKET:-}" ]; then
  S3_TARGET="s3://${S3_BACKUP_BUCKET}/options-radar/$(basename "${LOCAL_GZ}")"
  aws s3 cp "${LOCAL_GZ}" "${S3_TARGET}" --only-show-errors
  echo "Uploaded backup to ${S3_TARGET}"
else
  echo "S3_BACKUP_BUCKET not configured; skipping S3 upload."
fi

# Clean up old local backups
find "${BACKUP_DIR}" -name "options_radar_*.db.gz" -type f -mtime +"${RETENTION_DAYS}" -delete
echo "Backup finished successfully."
