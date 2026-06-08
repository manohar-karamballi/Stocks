#!/bin/bash
# launchd (calendar): weekdays at 6:00 AM, 6:30 AM, 6:45 AM, 7:00 AM, 7:30 AM, 8:30 AM, 10:30 AM, and 1:30 PM local Mac time.
# Each slot has its own success marker so up to eight batches can run the same day.
#
# Usage:
#   run_daily_episodal_launch.sh pre600|pre630|pre645|pre700|am|early|mid|pm   # preferred (launchd plists pass slot)
#   run_daily_episodal_launch.sh                   # infers slot from local time (manual only)
#
# Exits immediately (no Robinhood / no Python) when:
# - Saturday or Sunday
# - This slot's marker already equals today's YYYYMMDD (success earlier in this slot)
#
# Do not export TZ here — use Mac local time for weekday and slot.
# Invoked as: /bin/bash /path/to/this/script <slot> (see com.stocks.dailyepisodal.*.plist).

set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

LAUNCH_LOG="${ROOT}/output/.daily_episodal_launch.log"
log() {
  echo "$(date '+%Y-%m-%d %H:%M:%S') $*" >> "${LAUNCH_LOG}"
}

clear_retry_state() {
  local slot="$1"
  rm -f "${ROOT}/output/.daily_episodal_retry_pending_${slot}"
  rm -f "${ROOT}/output/.daily_episodal_retry_attempted_${slot}"
}

mark_retry_pending() {
  local slot="$1" day="$2"
  local attempted="${ROOT}/output/.daily_episodal_retry_attempted_${slot}"
  if [[ -f "${attempted}" ]]; then
    local adate
    adate="$(tr -d '[:space:]' < "${attempted}" 2>/dev/null || true)"
    if [[ "${adate}" == "${day}" ]]; then
      return 0
    fi
  fi
  echo "${day}" > "${ROOT}/output/.daily_episodal_retry_pending_${slot}"
  log "retry_pending slot=${slot} for ${day} (will retry once when unlocked)"
}

dow="$(date +%u)"
if [[ "${dow}" -gt 5 ]]; then
  log "skip weekend (dow=${dow})"
  exit 0
fi

_slot_arg="${1:-}"
case "${_slot_arg}" in
  pre600|pre630|pre645|pre700|am|early|mid|pm) SLOT="${_slot_arg}" ;;
  "")
    now_min=$((10#$(date +%H) * 60 + 10#$(date +%M)))
    cutoff_pre630=$((6 * 60 + 20))
    cutoff_pre645=$((6 * 60 + 40))
    cutoff_pre700=$((6 * 60 + 50))
    cutoff_am=$((7 * 60 + 45))
    cutoff_early=$((8 * 60 + 30))
    cutoff_mid=$((10 * 60 + 30))
    # PM only from 13:15 so a noon manual run does not block the 13:30 job.
    cutoff_pm=$((13 * 60 + 15))
    if [[ "${now_min}" -lt "${cutoff_pre630}" ]]; then
      SLOT="pre600"
    elif [[ "${now_min}" -lt "${cutoff_pre645}" ]]; then
      SLOT="pre630"
    elif [[ "${now_min}" -lt "${cutoff_pre700}" ]]; then
      SLOT="pre645"
    elif [[ "${now_min}" -lt "${cutoff_am}" ]]; then
      SLOT="pre700"
    elif [[ "${now_min}" -lt "${cutoff_early}" ]]; then
      SLOT="am"
    elif [[ "${now_min}" -lt "${cutoff_mid}" ]]; then
      SLOT="early"
    elif [[ "${now_min}" -lt "${cutoff_pm}" ]]; then
      SLOT="mid"
    else
      SLOT="pm"
    fi
    ;;
  *)
    echo "Unknown slot ${_slot_arg!r}; use pre600, pre630, pre645, pre700, am, early, mid, or pm." >&2
    exit 2
    ;;
esac

case "${SLOT}" in
  pre600) MARKER_BASENAME=".daily_episodal_last_ok_pre600" ;;
  pre630) MARKER_BASENAME=".daily_episodal_last_ok_pre630" ;;
  pre645) MARKER_BASENAME=".daily_episodal_last_ok_pre645" ;;
  pre700) MARKER_BASENAME=".daily_episodal_last_ok_pre700" ;;
  am) MARKER_BASENAME=".daily_episodal_last_ok_am" ;;
  early) MARKER_BASENAME=".daily_episodal_last_ok_early" ;;
  mid) MARKER_BASENAME=".daily_episodal_last_ok_mid" ;;
  pm) MARKER_BASENAME=".daily_episodal_last_ok_pm" ;;
esac

MARKER="${ROOT}/output/${MARKER_BASENAME}"
export EPISODAL_OK_MARKER_PATH="${MARKER}"

today="$(date +%Y%m%d)"
if [[ -f "${MARKER}" ]]; then
  last="$(tr -d '[:space:]' < "${MARKER}" 2>/dev/null || true)"
  if [[ "${last}" == "${today}" ]]; then
    log "skip slot=${SLOT} marker=${MARKER_BASENAME} already ok for ${today}"
    exit 0
  fi
fi

PYTHON="${ROOT}/.venv/bin/python"
if [[ ! -x "${PYTHON}" ]]; then
  log "error slot=${SLOT} missing venv python at ${PYTHON}"
  echo "Missing venv Python at ${PYTHON}" >&2
  exit 127
fi

LOCK_DIR="${ROOT}/output/.daily_episodal_run.lock.d"
_acquire_lock() {
  if mkdir "${LOCK_DIR}" 2>/dev/null; then
    echo "$$" > "${LOCK_DIR}/pid"
    return 0
  fi
  local old_pid=""
  if [[ -f "${LOCK_DIR}/pid" ]]; then
    old_pid="$(tr -d '[:space:]' < "${LOCK_DIR}/pid" 2>/dev/null || true)"
  fi
  if [[ -n "${old_pid}" ]] && kill -0 "${old_pid}" 2>/dev/null; then
    return 1
  fi
  rm -rf "${LOCK_DIR}"
  mkdir "${LOCK_DIR}" 2>/dev/null && echo "$$" > "${LOCK_DIR}/pid"
}
_release_lock() {
  rm -rf "${LOCK_DIR}"
}
if ! _acquire_lock; then
  log "skip slot=${SLOT} another episodal run in progress"
  # 75 = deferred (not success); unlock-retry restores pending when it sees this.
  exit 75
fi
trap _release_lock EXIT INT TERM

_run_kind="scheduled"
if [[ "${EPISODAL_IS_UNLOCK_RETRY:-}" == "1" ]]; then
  _run_kind="unlock-retry"
fi
log "start slot=${SLOT} kind=${_run_kind} marker=${MARKER_BASENAME} pid=$$"

unset PLAYWRIGHT_BROWSERS_PATH 2>/dev/null || true
export PLAYWRIGHT_BROWSERS_PATH="$(
  "${PYTHON}" -c "import pathlib, playwright; print(pathlib.Path(playwright.__file__).resolve().parent / \"driver\" / \"package\" / \".local-browsers\")"
)"

# Hard cap so a hung Playwright job cannot leave launchd stuck for days (matches Python step timeout).
JOB_TIMEOUT_SEC="${EPISODAL_JOB_TIMEOUT_SEC:-7200}"
_run_jobs_with_timeout() {
  local secs="$1"
  "${PYTHON}" run_daily_episodal_jobs.py &
  local job_pid=$!
  (
    sleep "${secs}"
    if kill -0 "${job_pid}" 2>/dev/null; then
      log "timeout slot=${SLOT} after ${secs}s killing pid=${job_pid}"
      kill -TERM "${job_pid}" 2>/dev/null || true
      sleep 15
      kill -KILL "${job_pid}" 2>/dev/null || true
    fi
  ) &
  local watcher_pid=$!
  if wait "${job_pid}"; then
    kill "${watcher_pid}" 2>/dev/null || true
    wait "${watcher_pid}" 2>/dev/null || true
    return 0
  fi
  local code=$?
  kill "${watcher_pid}" 2>/dev/null || true
  wait "${watcher_pid}" 2>/dev/null || true
  if ! kill -0 "${job_pid}" 2>/dev/null && [[ "${code}" -eq 143 || "${code}" -eq 137 ]]; then
    return 124
  fi
  return "${code}"
}

if _run_jobs_with_timeout "${JOB_TIMEOUT_SEC}"; then
  clear_retry_state "${SLOT}"
  log "ok slot=${SLOT} kind=${_run_kind} marker=${MARKER_BASENAME}"
else
  code=$?
  log "fail slot=${SLOT} kind=${_run_kind} exit=${code}"
  if [[ "${_run_kind}" == "scheduled" ]]; then
    mark_retry_pending "${SLOT}" "${today}"
  fi
  exit "${code}"
fi
