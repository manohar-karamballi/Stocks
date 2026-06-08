#!/bin/bash
# Poll for failed episodal slots and re-run once after the Mac is unlocked (weekdays only).
# Installed via scripts/com.stocks.dailyepisodal.retry.plist (StartInterval ~2 min).

set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

IOREG="/usr/sbin/ioreg"
LAUNCH_LOG="${ROOT}/output/.daily_episodal_launch.log"
log() {
  echo "$(date '+%Y-%m-%d %H:%M:%S') $*" >> "${LAUNCH_LOG}"
}

dow="$(date +%u)"
if [[ "${dow}" -gt 5 ]]; then
  exit 0
fi

today="$(date +%Y%m%d)"

# Unlocked if any console session reports No; locked only when every line is Yes.
# Empty ioreg output must not block retries (launchd often cannot read lock state).
is_screen_unlocked() {
  local line locked=0 unlocked=0
  while IFS= read -r line; do
    [[ -z "${line}" ]] && continue
    if [[ "${line}" == *"= Yes"* ]]; then
      locked=$((locked + 1))
    elif [[ "${line}" == *"= No"* ]]; then
      unlocked=$((unlocked + 1))
    fi
  done < <("${IOREG}" -n IOConsoleUsers -r 2>/dev/null | grep 'CGSSessionScreenIsLocked' || true)

  if [[ "${locked}" -eq 0 && "${unlocked}" -eq 0 ]]; then
    return 0
  fi
  [[ "${unlocked}" -gt 0 ]]
}

_has_pending_today() {
  local slot pending pdate
  for slot in pre600 pre630 pre645 pre700 am early mid pm; do
    pending="${ROOT}/output/.daily_episodal_retry_pending_${slot}"
    if [[ -f "${pending}" ]]; then
      pdate="$(tr -d '[:space:]' < "${pending}" 2>/dev/null || true)"
      if [[ "${pdate}" == "${today}" ]]; then
        return 0
      fi
    fi
  done
  return 1
}

_log_screen_locked_skip() {
  local throttle="${ROOT}/output/.daily_episodal_retry_lock_log_throttle"
  local now last=0
  now="$(date +%s)"
  if [[ -f "${throttle}" ]]; then
    last="$(tr -d '[:space:]' < "${throttle}" 2>/dev/null || echo 0)"
  fi
  if [[ $((now - last)) -lt 600 ]]; then
    return 0
  fi
  echo "${now}" > "${throttle}"
  log "retry_skip reason=screen_locked (pending retries waiting; will retry when unlocked)"
}

if ! is_screen_unlocked; then
  if _has_pending_today; then
    _log_screen_locked_skip
  fi
  exit 0
fi

# Later slots first when multiple slots failed the same day.
for SLOT in pm mid early am pre700 pre645 pre630 pre600; do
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

  PENDING="${ROOT}/output/.daily_episodal_retry_pending_${SLOT}"
  ATTEMPTED="${ROOT}/output/.daily_episodal_retry_attempted_${SLOT}"
  MARKER="${ROOT}/output/${MARKER_BASENAME}"

  if [[ -f "${PENDING}" ]]; then
    pdate="$(tr -d '[:space:]' < "${PENDING}" 2>/dev/null || true)"
    if [[ "${pdate}" != "${today}" ]]; then
      rm -f "${PENDING}"
      continue
    fi
  else
    continue
  fi

  if [[ -f "${ATTEMPTED}" ]]; then
    adate="$(tr -d '[:space:]' < "${ATTEMPTED}" 2>/dev/null || true)"
    if [[ "${adate}" == "${today}" ]]; then
      continue
    fi
  fi

  if [[ -f "${MARKER}" ]]; then
    last="$(tr -d '[:space:]' < "${MARKER}" 2>/dev/null || true)"
    if [[ "${last}" == "${today}" ]]; then
      rm -f "${PENDING}"
      continue
    fi
  fi

  echo "${today}" > "${ATTEMPTED}"
  rm -f "${PENDING}"
  log "unlock-retry start slot=${SLOT} marker=${MARKER_BASENAME}"
  set +e
  EPISODAL_IS_UNLOCK_RETRY=1 /bin/bash "${ROOT}/scripts/run_daily_episodal_launch.sh" "${SLOT}"
  code=$?
  set -e
  if [[ "${code}" -eq 0 ]]; then
    log "unlock-retry ok slot=${SLOT}"
  elif [[ "${code}" -eq 75 ]]; then
    rm -f "${ATTEMPTED}"
    echo "${today}" > "${PENDING}"
    log "unlock-retry defer slot=${SLOT} reason=run_in_progress"
  else
    log "unlock-retry fail slot=${SLOT} exit=${code}"
  fi
  exit 0
done

exit 0
