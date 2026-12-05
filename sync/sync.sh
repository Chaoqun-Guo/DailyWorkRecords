#!/bin/sh
set -u

STATE_FILE="/var/log/rclone/sync-state.json"
TRIGGER_FILE="/var/log/rclone/sync.trigger"
SYNC_LOG="/var/log/rclone/sync.log"

write_state() {
  cat > "${STATE_FILE}.tmp" <<EOF
{"last_sync_at":"$1","status":"$2","files_synced":$3,"files_failed":$4,"duration_ms":$5,"error_message":"$6"}
EOF
  mv "${STATE_FILE}.tmp" "$STATE_FILE"
}

if [ "${SYNC_ENABLED:-false}" != "true" ] || [ -z "${WEBDAV_URL:-}" ]; then
  TS=$(date -Iseconds)
  echo "[$TS] Sync disabled or WEBDAV_URL unset. Idling." | tee -a "$SYNC_LOG"
  write_state "$TS" "idle" 0 0 0 "SYNC_ENABLED 为 false 或未配置 WEBDAV_URL"
  exec sleep infinity
fi

OBSCURED_PASS=$(rclone obscure "${WEBDAV_PASS:-}")
cat > /tmp/rclone.conf <<EOF
[webdav]
type = webdav
url = ${WEBDAV_URL}
vendor = other
user = ${WEBDAV_USER:-}
pass = ${OBSCURED_PASS}
EOF

INTERVAL="${SYNC_INTERVAL:-300}"
echo "[$(date -Iseconds)] Sync service started. Interval: ${INTERVAL}s" | tee -a "$SYNC_LOG"

while true; do
  rm -f "$TRIGGER_FILE"
  START_S=$(date +%s)
  TS=$(date -Iseconds)
  echo "[$TS] Starting rclone sync..." | tee -a "$SYNC_LOG"
  write_state "$TS" "running" 0 0 0 ""

  rclone sync /data/worklog webdav:/ \
    --config /tmp/rclone.conf \
    --filter-from /app/filter-rules.txt \
    --retries 3 \
    --retries-sleep 30s \
    --log-file /var/log/rclone/rclone.log \
    --log-level INFO \
    --backup-dir webdav:/.sync/archive \
    --suffix ".conflict-$(date +%Y%m%d%H%M%S)" \
    --suffix-keep-extension \
    --use-server-modtime \
    --update

  EXIT_CODE=$?
  END_S=$(date +%s)
  DUR_MS=$(( (END_S - START_S) * 1000 ))
  FILE_CNT=$(find /data/worklog -type f ! -name '*.tmp*' 2>/dev/null | wc -l | tr -d ' ')
  DONE_TS=$(date -Iseconds)

  if [ "$EXIT_CODE" -eq 0 ]; then
    echo "[$DONE_TS] Sync completed successfully ($FILE_CNT files)." | tee -a "$SYNC_LOG"
    write_state "$DONE_TS" "success" "$FILE_CNT" 0 "$DUR_MS" ""
  else
    echo "[$DONE_TS] Sync failed with exit code $EXIT_CODE" | tee -a "$SYNC_LOG" >&2
    write_state "$DONE_TS" "failed" 0 1 "$DUR_MS" "rclone 退出码 $EXIT_CODE"
  fi

  ELAPSED=0
  while [ "$ELAPSED" -lt "$INTERVAL" ]; do
    if [ -f "$TRIGGER_FILE" ]; then
      echo "[$(date -Iseconds)] Manual trigger detected." | tee -a "$SYNC_LOG"
      break
    fi
    sleep 2
    ELAPSED=$((ELAPSED + 2))
  done
done
