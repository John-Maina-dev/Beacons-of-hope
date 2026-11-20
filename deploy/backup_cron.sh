#!/usr/bin/env bash
set -euo pipefail

# Daily automated PostgreSQL/SQLite + JSON + Media backup script (schedule via cron)
# Example crontab (02:15 EAT daily):
#   15 2 * * * /var/www/bohn/deploy/backup_cron.sh >> /var/www/bohn/logs/backup.log 2>&1

APP_DIR="${APP_DIR:-/var/www/bohn}"
PYTHON_BIN="${PYTHON_BIN:-${APP_DIR}/.venv/bin/python}"
BACKUP_DIR="${BACKUP_DIR:-${APP_DIR}/backups}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"

cd "${APP_DIR}"
"${PYTHON_BIN}" manage.py backup_db --output-dir "${BACKUP_DIR}" --retention-days "${RETENTION_DAYS}"

# Optional off-site sync example (configure AWS CLI / rclone separately):
# rclone sync "${BACKUP_DIR}" remote_encrypted:bohn-backups/

