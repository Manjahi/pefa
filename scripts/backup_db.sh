#!/usr/bin/env bash
# Backup PostgreSQL database to S3 / Cloudflare R2
# Usage: ./scripts/backup_db.sh
# Required env vars: DATABASE_URL, AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY,
#                    AWS_BACKUP_BUCKET (e.g. pefa-backups), AWS_S3_ENDPOINT_URL (R2 only)

set -euo pipefail

TIMESTAMP=$(date +"%Y%m%d_%H%M%S")
BACKUP_FILE="/tmp/pefa_backup_${TIMESTAMP}.sql.gz"
S3_KEY="backups/pefa_backup_${TIMESTAMP}.sql.gz"
BUCKET="${AWS_BACKUP_BUCKET:-pefa-backups}"
RETENTION_DAYS=30

echo "Starting backup at $(date)"

# ── Dump ────────────────────────────────────────────────────────────────────
pg_dump "${DATABASE_URL}" | gzip > "${BACKUP_FILE}"
echo "Dump complete: ${BACKUP_FILE} ($(du -sh "${BACKUP_FILE}" | cut -f1))"

# ── Upload ───────────────────────────────────────────────────────────────────
if [ -n "${AWS_S3_ENDPOINT_URL:-}" ]; then
  # Cloudflare R2
  aws s3 cp "${BACKUP_FILE}" "s3://${BUCKET}/${S3_KEY}" \
    --endpoint-url "${AWS_S3_ENDPOINT_URL}" \
    --no-progress
else
  # AWS S3
  aws s3 cp "${BACKUP_FILE}" "s3://${BUCKET}/${S3_KEY}" --no-progress
fi

echo "Uploaded to s3://${BUCKET}/${S3_KEY}"

# ── Cleanup local file ────────────────────────────────────────────────────────
rm -f "${BACKUP_FILE}"

# ── Prune old backups (> RETENTION_DAYS days) ────────────────────────────────
CUTOFF=$(date -d "-${RETENTION_DAYS} days" +"%Y-%m-%dT%H:%M:%SZ" 2>/dev/null || \
         date -v "-${RETENTION_DAYS}d" +"%Y-%m-%dT%H:%M:%SZ")

echo "Pruning backups older than ${RETENTION_DAYS} days (before ${CUTOFF})"

if [ -n "${AWS_S3_ENDPOINT_URL:-}" ]; then
  aws s3 ls "s3://${BUCKET}/backups/" --endpoint-url "${AWS_S3_ENDPOINT_URL}" | \
    awk '{print $4}' | while read -r key; do
      FILE_DATE=$(echo "${key}" | grep -oP '\d{8}')
      if [[ "${FILE_DATE}" < "$(date -d "-${RETENTION_DAYS} days" +"%Y%m%d" 2>/dev/null || date -v "-${RETENTION_DAYS}d" +"%Y%m%d")" ]]; then
        aws s3 rm "s3://${BUCKET}/backups/${key}" --endpoint-url "${AWS_S3_ENDPOINT_URL}"
        echo "Deleted old backup: ${key}"
      fi
    done
else
  aws s3 ls "s3://${BUCKET}/backups/" | \
    awk '{print $4}' | while read -r key; do
      FILE_DATE=$(echo "${key}" | grep -oP '\d{8}')
      if [[ "${FILE_DATE}" < "$(date -d "-${RETENTION_DAYS} days" +"%Y%m%d")" ]]; then
        aws s3 rm "s3://${BUCKET}/backups/${key}"
        echo "Deleted old backup: ${key}"
      fi
    done
fi

echo "Backup complete at $(date)"
