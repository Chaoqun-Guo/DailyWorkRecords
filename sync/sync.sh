#!/bin/sh
set -u

SYNC_SOURCE_DIR="${SYNC_SOURCE_DIR:-/data/worklog}"
SYNC_LOG_DIR="${SYNC_LOG_DIR:-/var/log/rclone}"
SYNC_FILTER_FILE="${SYNC_FILTER_FILE:-/app/filter-rules.txt}"
SYNC_RCLONE_CONF="${SYNC_RCLONE_CONF:-/tmp/rclone.conf}"
RCLONE_BIN="${RCLONE_BIN:-rclone}"
FLOCK_BIN="${FLOCK_BIN:-flock}"
SYNC_MOUNTS_FILE="${SYNC_MOUNTS_FILE:-/proc/mounts}"
SYNC_REQUIRE_MOUNT="${SYNC_REQUIRE_MOUNT:-true}"
SYNC_MIN_SOURCE_FILES="${SYNC_MIN_SOURCE_FILES:-1}"
SYNC_MAX_SHRINK_RATIO="${SYNC_MAX_SHRINK_RATIO:-50}"
SYNC_MAX_DELETE="${SYNC_MAX_DELETE:-20}"
SYNC_MAX_DELETE_RATIO="${SYNC_MAX_DELETE_RATIO:-50}"
SYNC_TIMEOUT_SEC="${SYNC_TIMEOUT_SEC:-600}"
SYNC_LOCK_WAIT_SEC="${SYNC_LOCK_WAIT_SEC:-0}"
SYNC_RUN_ONCE="${SYNC_RUN_ONCE:-false}"
SYNC_MODE="${SYNC_MODE-legacy}"

STATE_FILE="${SYNC_LOG_DIR}/sync-state.json"
BASELINE_FILE="${SYNC_LOG_DIR}/sync-baseline.json"
TRIGGER_FILE="${SYNC_LOG_DIR}/sync.trigger"
SYNC_LOG="${SYNC_LOG_DIR}/sync.log"
RCLONE_LOG="${SYNC_LOG_DIR}/rclone.log"
LOCK_FILE="${SYNC_LOCK_FILE:-${SYNC_LOG_DIR}/sync.lock}"
LOCK_META_FILE="${LOCK_FILE}.meta"

mkdir -p "$SYNC_LOG_DIR"

json_escape() {
  printf '%s' "$1" | awk '
    BEGIN { ORS=""; first=1 }
    {
      gsub(/\\/, "\\\\")
      gsub(/"/, "\\\"")
      gsub(/\t/, "\\t")
      if (!first) printf "\\n"
      printf "%s", $0
      first=0
    }
  '
}

log_msg() {
  TS_NOW=$(date -Iseconds)
  echo "[$TS_NOW] $1" | tee -a "$SYNC_LOG"
}

write_state() {
  # Args:
  # 1:last_sync_at 2:status 3:files_synced 4:files_failed 5:duration_ms 6:error_message
  # 7:error_code 8:started_at 9:finished_at 10:exit_code 11:cmd_summary
  # 12:src_before 13:remote_before 14:remote_after 15:files_skipped 16:lock_acquired 17:checks_passed
  ESC_ERR=$(json_escape "${6:-}")
  ESC_CODE=$(json_escape "${7:-}")
  ESC_CMD=$(json_escape "${11:-}")
  TMP_STATE="${STATE_FILE}.tmp.$$"
  cat > "$TMP_STATE" <<EOF
{"last_sync_at":"$1","status":"$2","files_synced":$3,"files_failed":$4,"duration_ms":$5,"error_message":"$ESC_ERR","error_code":"$ESC_CODE","started_at":"$8","finished_at":"$9","exit_code":${10},"command_summary":"$ESC_CMD","source_files_before":${12},"remote_files_before":${13},"remote_files_after":${14},"files_skipped":${15},"lock_acquired":${16},"checks_passed":${17}}
EOF
  mv "$TMP_STATE" "$STATE_FILE"
}

write_baseline() {
  TMP_BASE="${BASELINE_FILE}.tmp.$$"
  cat > "$TMP_BASE" <<EOF
{"last_success_file_count":$1,"last_success_at":"$2"}
EOF
  mv "$TMP_BASE" "$BASELINE_FILE"
}

read_baseline_count() {
  if [ ! -f "$BASELINE_FILE" ]; then
    echo 0
    return
  fi
  VAL=$(sed -n 's/.*"last_success_file_count":[[:space:]]*\([0-9][0-9]*\).*/\1/p' "$BASELINE_FILE" | head -n 1)
  if [ -n "$VAL" ]; then
    echo "$VAL"
  else
    echo 0
  fi
}

check_mount_valid() {
  if [ "$SYNC_REQUIRE_MOUNT" != "true" ]; then
    return 0
  fi
  if [ -f "$SYNC_MOUNTS_FILE" ] && grep -Fq " ${SYNC_SOURCE_DIR} " "$SYNC_MOUNTS_FILE"; then
    return 0
  fi
  if [ "$SYNC_MOUNTS_FILE" = "/proc/mounts" ] && command -v mountpoint >/dev/null 2>&1; then
    if mountpoint -q "$SYNC_SOURCE_DIR" 2>/dev/null; then
      return 0
    fi
  fi
  return 1
}

count_source_files() {
  find "$SYNC_SOURCE_DIR" -type f \
    ! -name '*.tmp' \
    ! -name '*.tmp.*' \
    ! -name '.DS_Store' \
    ! -name '*.conflict-*' \
    ! -path '*/.sync/*' \
    2>/dev/null | wc -l | tr -d ' '
}

run_with_timeout() {
  _tmo_sec="$1"
  shift
  _tmo_flag=$(mktemp /tmp/dwr_tmo.XXXXXX)
  rm -f "$_tmo_flag"
  "$@" 9>&- &
  _cmd_pid=$!
  (
    trap 'kill "$_slp_pid" 2>/dev/null || true; exit 0' TERM INT
    sleep "$_tmo_sec" &
    _slp_pid=$!
    wait "$_slp_pid" 2>/dev/null || exit 0
    echo 1 > "$_tmo_flag"
    kill -TERM "$_cmd_pid" 2>/dev/null || true
    sleep 1
    kill -KILL "$_cmd_pid" 2>/dev/null || true
  ) 9>&- >/dev/null 2>&1 &
  _wd_pid=$!
  wait "$_cmd_pid" 2>/dev/null
  _cmd_rc=$?
  kill -TERM "$_wd_pid" 2>/dev/null || true
  wait "$_wd_pid" 2>/dev/null || true
  if [ -f "$_tmo_flag" ]; then
    rm -f "$_tmo_flag"
    return 124
  fi
  return "$_cmd_rc"
}

count_remote_files() {
  OUT_LSF=$(run_with_timeout "$SYNC_TIMEOUT_SEC" "$RCLONE_BIN" lsf -R --files-only webdav:/ \
    --config "$SYNC_RCLONE_CONF" \
    --filter-from "$SYNC_FILTER_FILE" 2>/dev/null)
  RC_LSF=$?
  if [ "$RC_LSF" -ne 0 ]; then
    return "$RC_LSF"
  fi
  if [ -z "$OUT_LSF" ]; then
    echo 0
    return 0
  fi
  printf '%s\n' "$OUT_LSF" | sed '/^$/d' | wc -l | tr -d ' '
}

check_source_structure() {
  [ -f "${SYNC_SOURCE_DIR}/.worklog-root" ] && return 0
  for sub in records knowledge inbox tasks projects problems reports attachments; do
    if [ -d "${SYNC_SOURCE_DIR}/${sub}" ]; then
      return 0
    fi
  done
  return 1
}

run_sync_cycle() {
  START_S=$(date +%s)
  STARTED_AT=$(date -Iseconds)
  TMP_DRY_LOG=$(mktemp /tmp/dwr_dryrun.XXXXXX)
  TMP_RUN_LOG=$(mktemp /tmp/dwr_rclone.XXXXXX)

  cleanup_cycle() {
    rm -f "$TMP_DRY_LOG" "$TMP_RUN_LOG" "$LOCK_META_FILE" 2>/dev/null || true
    exec 9>&- 2>/dev/null || true
  }
  trap cleanup_cycle EXIT INT TERM

  # 1. Acquire cross-process flock WITHOUT deleting existing lock file
  if ! command -v "$FLOCK_BIN" >/dev/null 2>&1; then
    ERR_TS=$(date -Iseconds)
    log_msg "SYNC BLOCKED [LOCK_TOOL_MISSING]: flock binary '$FLOCK_BIN' unavailable" >&2
    write_state "$ERR_TS" "failed" 0 1 0 "并发锁工具不可用: $FLOCK_BIN" "LOCK_TOOL_MISSING" "$STARTED_AT" "$ERR_TS" 127 "" 0 -1 -1 0 false false
    cleanup_cycle
    trap - EXIT INT TERM
    return 127
  fi

  exec 9>>"$LOCK_FILE"
  if [ "$SYNC_LOCK_WAIT_SEC" -gt 0 ] 2>/dev/null; then
    "$FLOCK_BIN" -w "$SYNC_LOCK_WAIT_SEC" 9
    LOCK_RC=$?
  else
    "$FLOCK_BIN" -n 9
    LOCK_RC=$?
  fi
  if [ "$LOCK_RC" -ne 0 ]; then
    log_msg "SYNC SKIPPED [LOCK_CONTENDED]: another sync or pull_merge holds $LOCK_FILE"
    rm -f "$TMP_DRY_LOG" "$TMP_RUN_LOG" 2>/dev/null || true
    exec 9>&- 2>/dev/null || true
    trap - EXIT INT TERM
    return 75
  fi

  if [ -e "$SYNC_LOG_DIR/files-pending.json" ] || [ -L "$SYNC_LOG_DIR/files-pending.json" ]; then
    log_msg "SYNC BLOCKED [FILES_PENDING]: incomplete workspace operation"
    cleanup_cycle
    trap - EXIT INT TERM
    return 75
  fi

  printf '{"holder":"worklog-sync","pid":%s,"acquired_at":"%s"}\n' "$$" "$STARTED_AT" > "$LOCK_META_FILE"
  rm -f "$TRIGGER_FILE"

  # Never change modes based on file counts. A copy run cannot authorize
  # a later destructive mirror by lowering the mirror's last-success count.
  case "$SYNC_MODE" in
    legacy)
      if [ -e "$SYNC_LOG_DIR/sync-copy-baseline.json" ] || [ -L "$SYNC_LOG_DIR/sync-copy-baseline.json" ]; then
        ERR_TS=$(date -Iseconds)
        log_msg "SYNC BLOCKED [SYNC_MODE_REQUIRED]: previous copy baseline exists" >&2
        write_state "$ERR_TS" "failed" 0 1 0 "此前使用了无删除上传，请明确指定 SYNC_MODE，禁止自动切回镜像" "SYNC_MODE_REQUIRED" "$STARTED_AT" "$ERR_TS" 11 "" 0 -1 -1 0 true false
        cleanup_cycle
        trap - EXIT INT TERM
        return 11
      fi
      ACTION=sync
      ;;
    mirror) ACTION=sync ;;
    copy)
      ACTION=copy
      SYNC_MAX_DELETE=0
      BASELINE_FILE="${SYNC_LOG_DIR}/sync-copy-baseline.json"
      ;;
    *)
      ERR_TS=$(date -Iseconds)
      log_msg "SYNC BLOCKED [SYNC_MODE_INVALID]: expected mirror or copy" >&2
      write_state "$ERR_TS" "failed" 0 1 0 "同步模式配置无效，仅支持 mirror 或 copy" "SYNC_MODE_INVALID" "$STARTED_AT" "$ERR_TS" 11 "" 0 -1 -1 0 true false
      cleanup_cycle
      trap - EXIT INT TERM
      return 11
      ;;
  esac

  SANITIZED_CMD="${RCLONE_BIN} ${ACTION} ${SYNC_SOURCE_DIR} webdav:/ --filter-from ${SYNC_FILTER_FILE} --backup-dir webdav:/.sync/archive --max-delete ${SYNC_MAX_DELETE} --retries 3 --update --use-server-modtime"

  # 2. Source existence, mount validity, structure, non-empty, and shrinkage protection
  if [ ! -d "$SYNC_SOURCE_DIR" ] || [ ! -r "$SYNC_SOURCE_DIR" ]; then
    END_S=$(date +%s)
    DUR_MS=$(( (END_S - START_S) * 1000 ))
    DONE_TS=$(date -Iseconds)
    log_msg "SYNC BLOCKED [SOURCE_MISSING]: $SYNC_SOURCE_DIR missing or unreadable" >&2
    write_state "$DONE_TS" "failed" 0 1 "$DUR_MS" "源目录不存在或不可读: $SYNC_SOURCE_DIR" "SOURCE_MISSING" "$STARTED_AT" "$DONE_TS" 2 "$SANITIZED_CMD" 0 -1 -1 0 true false
    cleanup_cycle
    trap - EXIT INT TERM
    return 2
  fi

  if ! check_mount_valid; then
    END_S=$(date +%s)
    DUR_MS=$(( (END_S - START_S) * 1000 ))
    DONE_TS=$(date -Iseconds)
    log_msg "SYNC BLOCKED [MOUNT_INVALID]: $SYNC_SOURCE_DIR is not an active mount in $SYNC_MOUNTS_FILE" >&2
    write_state "$DONE_TS" "failed" 0 1 "$DUR_MS" "源目录挂载异常: $SYNC_SOURCE_DIR 未在挂载表中" "MOUNT_INVALID" "$STARTED_AT" "$DONE_TS" 3 "$SANITIZED_CMD" 0 -1 -1 0 true false
    cleanup_cycle
    trap - EXIT INT TERM
    return 3
  fi

  if ! check_source_structure; then
    END_S=$(date +%s)
    DUR_MS=$(( (END_S - START_S) * 1000 ))
    DONE_TS=$(date -Iseconds)
    log_msg "SYNC BLOCKED [SOURCE_STRUCTURE_INVALID]: expected worklog subdirectories missing in $SYNC_SOURCE_DIR" >&2
    write_state "$DONE_TS" "failed" 0 1 "$DUR_MS" "源目录结构异常：缺少 worklog 标准子目录" "SOURCE_STRUCTURE_INVALID" "$STARTED_AT" "$DONE_TS" 4 "$SANITIZED_CMD" 0 -1 -1 0 true false
    cleanup_cycle
    trap - EXIT INT TERM
    return 4
  fi

  SRC_CNT=$(count_source_files)
  if [ "$SRC_CNT" -lt "$SYNC_MIN_SOURCE_FILES" ]; then
    END_S=$(date +%s)
    DUR_MS=$(( (END_S - START_S) * 1000 ))
    DONE_TS=$(date -Iseconds)
    log_msg "SYNC BLOCKED [SOURCE_EMPTY]: file count=$SRC_CNT < min=$SYNC_MIN_SOURCE_FILES" >&2
    write_state "$DONE_TS" "failed" 0 1 "$DUR_MS" "源目录文件数量异常偏少或为空 (${SRC_CNT} < ${SYNC_MIN_SOURCE_FILES})，已阻断同步" "SOURCE_EMPTY" "$STARTED_AT" "$DONE_TS" 5 "$SANITIZED_CMD" "$SRC_CNT" -1 -1 0 true false
    cleanup_cycle
    trap - EXIT INT TERM
    return 5
  fi

  BASE_CNT=$(read_baseline_count)
  if [ "$BASE_CNT" -ge 4 ]; then
    MIN_ALLOWED=$(( BASE_CNT * (100 - SYNC_MAX_SHRINK_RATIO) / 100 ))
    if [ "$SRC_CNT" -lt "$MIN_ALLOWED" ]; then
      END_S=$(date +%s)
      DUR_MS=$(( (END_S - START_S) * 1000 ))
      DONE_TS=$(date -Iseconds)
      log_msg "SYNC BLOCKED [SOURCE_ANOMALOUS_SHRINK]: current=$SRC_CNT < allowed_min=$MIN_ALLOWED (baseline=$BASE_CNT)" >&2
      write_state "$DONE_TS" "failed" 0 1 "$DUR_MS" "本地文件从 ${BASE_CNT} 个降至 ${SRC_CNT} 个，已暂停上传以保护远端。请检查挂载和远端差异，不要直接重置同步基线" "SOURCE_ANOMALOUS_SHRINK" "$STARTED_AT" "$DONE_TS" 6 "$SANITIZED_CMD" "$SRC_CNT" -1 -1 0 true false
      cleanup_cycle
      trap - EXIT INT TERM
      return 6
    fi
  fi

  # 3. Target-side pre-flight probe & dry-run delete protection
  REMOTE_BEFORE=$(count_remote_files)
  LSF_RC=$?
  if [ "$LSF_RC" -ne 0 ]; then
    END_S=$(date +%s)
    DUR_MS=$(( (END_S - START_S) * 1000 ))
    DONE_TS=$(date -Iseconds)
    log_msg "SYNC BLOCKED [REMOTE_PROBE_FAILED]: rclone lsf failed with rc=$LSF_RC" >&2
    write_state "$DONE_TS" "failed" 0 1 "$DUR_MS" "远端 WebDAV 目录预检失败 (退出码 $LSF_RC)" "REMOTE_PROBE_FAILED" "$STARTED_AT" "$DONE_TS" "$LSF_RC" "$SANITIZED_CMD" "$SRC_CNT" -1 -1 0 true false
    cleanup_cycle
    trap - EXIT INT TERM
    return 7
  fi

  run_with_timeout "$SYNC_TIMEOUT_SEC" "$RCLONE_BIN" "$ACTION" "$SYNC_SOURCE_DIR" webdav:/ \
    --dry-run \
    --config "$SYNC_RCLONE_CONF" \
    --filter-from "$SYNC_FILTER_FILE" \
    --backup-dir webdav:/.sync/archive \
    --suffix ".conflict-$(date +%Y%m%d%H%M%S)" \
    --suffix-keep-extension \
    --use-server-modtime \
    --update \
    --log-level INFO > "$TMP_DRY_LOG" 2>&1
  DRY_RC=$?
  if [ "$DRY_RC" -ne 0 ]; then
    END_S=$(date +%s)
    DUR_MS=$(( (END_S - START_S) * 1000 ))
    DONE_TS=$(date -Iseconds)
    log_msg "SYNC BLOCKED [DRY_RUN_FAILED]: dry-run rc=$DRY_RC" >&2
    write_state "$DONE_TS" "failed" 0 1 "$DUR_MS" "同步预演检查失败 (退出码 $DRY_RC)" "DRY_RUN_FAILED" "$STARTED_AT" "$DONE_TS" "$DRY_RC" "$SANITIZED_CMD" "$SRC_CNT" "$REMOTE_BEFORE" "$REMOTE_BEFORE" 0 true false
    cleanup_cycle
    trap - EXIT INT TERM
    return 8
  fi

  PLANNED_DELETES=$(grep -c 'Skipped delete as --dry-run is set' "$TMP_DRY_LOG" 2>/dev/null || true)
  [ -z "$PLANNED_DELETES" ] && PLANNED_DELETES=0
  SUM_FILE_DEL=$(sed -n 's/.*Deleted:[[:space:]]*\([0-9][0-9]*\) (files).*/\1/p' "$TMP_DRY_LOG" | tail -n 1)
  [ -n "$SUM_FILE_DEL" ] && [ "$SUM_FILE_DEL" -gt "$PLANNED_DELETES" ] && PLANNED_DELETES="$SUM_FILE_DEL"

  PLANNED_DIR_DELETES=$(grep -c 'Skipped remove directory as --dry-run is set' "$TMP_DRY_LOG" 2>/dev/null || true)
  [ -z "$PLANNED_DIR_DELETES" ] && PLANNED_DIR_DELETES=0
  SUM_DIR_DEL=$(sed -n 's/.*Deleted:[[:space:]]*[0-9][0-9]* (files),[[:space:]]*\([0-9][0-9]*\) (dirs).*/\1/p' "$TMP_DRY_LOG" | tail -n 1)
  [ -n "$SUM_DIR_DEL" ] && [ "$SUM_DIR_DEL" -gt "$PLANNED_DIR_DELETES" ] && PLANNED_DIR_DELETES="$SUM_DIR_DEL"

  # Fail-closed if dry-run output cannot be reliably parsed
  DRY_HAS_DELETED_WORD=$(grep -c 'Deleted:' "$TMP_DRY_LOG" 2>/dev/null || true)
  DRY_HAS_STATS=$(grep -cE 'Transferred:|There was nothing to transfer|Checks:' "$TMP_DRY_LOG" 2>/dev/null || true)
  if [ "$DRY_HAS_DELETED_WORD" -gt 0 ] && [ -z "$SUM_FILE_DEL" ]; then
    DRY_PARSE_OK=0
  elif [ "$DRY_HAS_DELETED_WORD" -eq 0 ] && [ "$DRY_HAS_STATS" -eq 0 ] && [ "$PLANNED_DELETES" -eq 0 ] && [ "$PLANNED_DIR_DELETES" -eq 0 ]; then
    DRY_PARSE_OK=0
  else
    DRY_PARSE_OK=1
  fi

  if [ "$DRY_PARSE_OK" -ne 1 ]; then
    END_S=$(date +%s)
    DUR_MS=$(( (END_S - START_S) * 1000 ))
    DONE_TS=$(date -Iseconds)
    log_msg "SYNC BLOCKED [DRY_RUN_UNPARSEABLE]: unable to parse rclone dry-run output safely" >&2
    write_state "$DONE_TS" "failed" 0 1 "$DUR_MS" "无法解析 dry-run 预演输出，已按安全策略阻断同步" "DRY_RUN_UNPARSEABLE" "$STARTED_AT" "$DONE_TS" 10 "$SANITIZED_CMD" "$SRC_CNT" "$REMOTE_BEFORE" "$REMOTE_BEFORE" 0 true false
    cleanup_cycle
    trap - EXIT INT TERM
    return 10
  fi

  DELETE_BLOCKED=0
  if [ "$PLANNED_DELETES" -gt "$SYNC_MAX_DELETE" ] || [ "$PLANNED_DIR_DELETES" -gt "$SYNC_MAX_DELETE" ]; then
    DELETE_BLOCKED=1
  elif [ "$REMOTE_BEFORE" -ge 4 ] && [ $(( PLANNED_DELETES * 100 )) -gt $(( REMOTE_BEFORE * SYNC_MAX_DELETE_RATIO )) ]; then
    DELETE_BLOCKED=1
  fi
  if [ "$DELETE_BLOCKED" -eq 1 ]; then
    END_S=$(date +%s)
    DUR_MS=$(( (END_S - START_S) * 1000 ))
    DONE_TS=$(date -Iseconds)
    log_msg "SYNC BLOCKED [REMOTE_DELETE_THRESHOLD_EXCEEDED]: planned_file_deletes=$PLANNED_DELETES planned_dir_deletes=$PLANNED_DIR_DELETES remote_before=$REMOTE_BEFORE max_delete=$SYNC_MAX_DELETE" >&2
    write_state "$DONE_TS" "failed" 0 1 "$DUR_MS" "检测到远端异常批量删除风险 (待删 ${PLANNED_DELETES} 文件 / ${PLANNED_DIR_DELETES} 目录，远端共 ${REMOTE_BEFORE})，已熔断阻断" "REMOTE_DELETE_THRESHOLD_EXCEEDED" "$STARTED_AT" "$DONE_TS" 9 "$SANITIZED_CMD" "$SRC_CNT" "$REMOTE_BEFORE" "$REMOTE_BEFORE" 0 true false
    cleanup_cycle
    trap - EXIT INT TERM
    return 9
  fi

  # 4. Execute real rclone sync under timeout & fail-closed thresholds
  log_msg "Starting rclone ${ACTION} (source=${SRC_CNT}, remote_before=${REMOTE_BEFORE}, planned_file_deletes=${PLANNED_DELETES}, planned_dir_deletes=${PLANNED_DIR_DELETES})..."
  write_state "$STARTED_AT" "running" 0 0 0 "" "" "$STARTED_AT" "" 0 "$SANITIZED_CMD" "$SRC_CNT" "$REMOTE_BEFORE" -1 0 true true

  run_with_timeout "$SYNC_TIMEOUT_SEC" "$RCLONE_BIN" "$ACTION" "$SYNC_SOURCE_DIR" webdav:/ \
    --config "$SYNC_RCLONE_CONF" \
    --filter-from "$SYNC_FILTER_FILE" \
    --max-delete "$SYNC_MAX_DELETE" \
    --retries 3 \
    --retries-sleep 30s \
    --log-file "$TMP_RUN_LOG" \
    --log-level INFO \
    --backup-dir webdav:/.sync/archive \
    --suffix ".conflict-$(date +%Y%m%d%H%M%S)" \
    --suffix-keep-extension \
    --use-server-modtime \
    --update
  EXIT_CODE=$?

  if [ -f "$TMP_RUN_LOG" ]; then
    cat "$TMP_RUN_LOG" >> "$RCLONE_LOG"
  fi

  END_S=$(date +%s)
  DUR_MS=$(( (END_S - START_S) * 1000 ))
  DONE_TS=$(date -Iseconds)

  # Parse per-run failure/partial-failure/skipped counters
  ERR_LINES=$(grep -cE 'ERROR :|Failed to ' "$TMP_RUN_LOG" 2>/dev/null || true)
  [ -z "$ERR_LINES" ] && ERR_LINES=0
  STATS_ERRORS=$(sed -n 's/.*Errors:[[:space:]]*\([0-9][0-9]*\).*/\1/p' "$TMP_RUN_LOG" | tail -n 1)
  [ -z "$STATS_ERRORS" ] && STATS_ERRORS=0
  FILES_SKIPPED=$(grep -c 'Skipped' "$TMP_RUN_LOG" 2>/dev/null || true)
  [ -z "$FILES_SKIPPED" ] && FILES_SKIPPED=0

  FILES_FAILED="$ERR_LINES"
  if [ "$STATS_ERRORS" -gt "$FILES_FAILED" ]; then
    FILES_FAILED="$STATS_ERRORS"
  fi

  REMOTE_AFTER=$(count_remote_files)
  [ $? -ne 0 ] && REMOTE_AFTER=-1

  if [ "$EXIT_CODE" -eq 0 ] && [ "$FILES_FAILED" -eq 0 ] && {
    [ "$REMOTE_AFTER" -lt 0 ] || { [ "$ACTION" = copy ] && [ "$REMOTE_AFTER" -lt "$REMOTE_BEFORE" ]; }
  }; then
    log_msg "Sync failed [REMOTE_VERIFY_FAILED]: remote_before=$REMOTE_BEFORE remote_after=$REMOTE_AFTER" >&2
    write_state "$DONE_TS" "failed" 0 1 "$DUR_MS" "远端目录无法复核或上传后文件数减少，请检查连接和远端差异" "REMOTE_VERIFY_FAILED" "$STARTED_AT" "$DONE_TS" 12 "$SANITIZED_CMD" "$SRC_CNT" "$REMOTE_BEFORE" "$REMOTE_AFTER" 0 true false
    RC_OUT=12
  elif [ "$EXIT_CODE" -eq 0 ] && [ "$FILES_FAILED" -eq 0 ]; then
    log_msg "Sync completed successfully (source=${SRC_CNT}, remote_after=${REMOTE_AFTER}, skipped=${FILES_SKIPPED})."
    write_state "$DONE_TS" "success" "$SRC_CNT" 0 "$DUR_MS" "" "" "$STARTED_AT" "$DONE_TS" 0 "$SANITIZED_CMD" "$SRC_CNT" "$REMOTE_BEFORE" "$REMOTE_AFTER" "$FILES_SKIPPED" true true
    write_baseline "$SRC_CNT" "$DONE_TS"
    RC_OUT=0
  else
    [ "$FILES_FAILED" -eq 0 ] && FILES_FAILED=1
    if [ "$EXIT_CODE" -eq 124 ]; then
      ERR_CODE="SYNC_TIMEOUT"
      ERR_TEXT="同步超时 (>${SYNC_TIMEOUT_SEC}s)"
    elif [ "$EXIT_CODE" -eq 0 ] && [ "$FILES_FAILED" -gt 0 ]; then
      ERR_CODE="PARTIAL_FAILURE"
      ERR_TEXT="检测到部分文件同步失败 (错误数: ${FILES_FAILED})"
    else
      ERR_CODE="RCLONE_FAILED"
      ERR_TEXT="rclone 异常退出 (退出码 ${EXIT_CODE}，失败数 ${FILES_FAILED})"
    fi
    log_msg "Sync failed [${ERR_CODE}]: ${ERR_TEXT}" >&2
    write_state "$DONE_TS" "failed" "$SRC_CNT" "$FILES_FAILED" "$DUR_MS" "$ERR_TEXT" "$ERR_CODE" "$STARTED_AT" "$DONE_TS" "$EXIT_CODE" "$SANITIZED_CMD" "$SRC_CNT" "$REMOTE_BEFORE" "$REMOTE_AFTER" "$FILES_SKIPPED" true true
    RC_OUT=1
  fi

  cleanup_cycle
  trap - EXIT INT TERM
  return "$RC_OUT"
}

if [ "${SYNC_ENABLED:-false}" != "true" ] || [ -z "${WEBDAV_URL:-}" ]; then
  TS=$(date -Iseconds)
  log_msg "Sync disabled or WEBDAV_URL unset. Idling."
  write_state "$TS" "idle" 0 0 0 "SYNC_ENABLED 为 false 或未配置 WEBDAV_URL" "SYNC_DISABLED" "$TS" "$TS" 0 "" 0 -1 -1 0 false false
  if [ "$SYNC_RUN_ONCE" = "true" ]; then
    exit 0
  fi
  exec sleep infinity
fi

OBSCURED_PASS=$("$RCLONE_BIN" obscure "${WEBDAV_PASS:-}")
cat > "$SYNC_RCLONE_CONF" <<EOF
[webdav]
type = webdav
url = ${WEBDAV_URL}
vendor = other
user = ${WEBDAV_USER:-}
pass = ${OBSCURED_PASS}
EOF
chmod 600 "$SYNC_RCLONE_CONF"

INTERVAL="${SYNC_INTERVAL:-300}"
log_msg "Sync service started. Interval: ${INTERVAL}s"

if [ "$SYNC_RUN_ONCE" = "true" ]; then
  run_sync_cycle
  exit $?
fi

while true; do
  run_sync_cycle || true
  ELAPSED=0
  while [ "$ELAPSED" -lt "$INTERVAL" ]; do
    if [ -f "$TRIGGER_FILE" ]; then
      log_msg "Manual trigger detected."
      break
    fi
    sleep 2
    ELAPSED=$((ELAPSED + 2))
  done
done
