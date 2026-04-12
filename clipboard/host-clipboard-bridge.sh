#!/usr/bin/env bash
set -euo pipefail

BRIDGE_DIR=${COPILOT_BRIDGE_DIR:-"${HOME}/.copilot-clipboard-bridge"}
FIFO_PATH=${COPILOT_CLIPBOARD_FIFO:-"${BRIDGE_DIR}/clipboard.fifo"}
PID_FILE="${BRIDGE_DIR}/bridge.pid"
LOCK_FILE="${BRIDGE_DIR}/bridge.lock"
LOG_FILE="${BRIDGE_DIR}/bridge.log"
REFCOUNT_FILE="${BRIDGE_DIR}/bridge.refcount"
LOG_MAX_BYTES=1048576  # 1 MB

detect_clipboard_cmd() {
  if command -v wl-copy >/dev/null 2>&1 && { [ "${XDG_SESSION_TYPE:-}" = "wayland" ] || [ -n "${WAYLAND_DISPLAY:-}" ]; }; then
    echo "wl-copy --type text/plain"
    return 0
  fi
  if command -v xclip >/dev/null 2>&1 && [ -n "${DISPLAY:-}" ]; then
    echo "xclip -in -selection clipboard"
    return 0
  fi
  if command -v pbcopy >/dev/null 2>&1; then
    echo "pbcopy"
    return 0
  fi
  return 1
}

clipboard_available() {
  detect_clipboard_cmd >/dev/null 2>&1
}

copy_to_clipboard() {
  local cmd
  cmd=$(detect_clipboard_cmd) || {
    echo "No supported host clipboard command found. Install wl-copy, xclip, or pbcopy." >&2
    exit 1
  }
  $cmd
}

is_running() {
  if [ ! -f "${PID_FILE}" ]; then
    return 1
  fi

  local pid
  pid=$(cat "${PID_FILE}" 2>/dev/null || true)
  [ -n "${pid}" ] && kill -0 "${pid}" 2>/dev/null
}

kill_stale() {
  if [ ! -f "${PID_FILE}" ]; then
    return
  fi
  local pid
  pid=$(cat "${PID_FILE}" 2>/dev/null || true)
  if [ -n "${pid}" ] && kill -0 "${pid}" 2>/dev/null; then
    kill -9 "${pid}" 2>/dev/null || true
  fi
  rm -f "${PID_FILE}"
}

cleanup() {
  rm -f "${FIFO_PATH}"
  if [ "$(cat "${PID_FILE}" 2>/dev/null || true)" = "$$" ]; then
    rm -f "${PID_FILE}"
  fi
}

cap_log() {
  if [ -f "${LOG_FILE}" ]; then
    local size
    size=$(wc -c < "${LOG_FILE}" 2>/dev/null || echo 0)
    if [ "${size}" -gt "${LOG_MAX_BYTES}" ]; then
      tail -c "${LOG_MAX_BYTES}" "${LOG_FILE}" > "${LOG_FILE}.tmp" 2>/dev/null && mv "${LOG_FILE}.tmp" "${LOG_FILE}" || rm -f "${LOG_FILE}.tmp"
    fi
  fi
}

read_refcount() {
  if [ ! -f "${REFCOUNT_FILE}" ]; then
    echo 0
    return
  fi
  local val
  val=$(cat "${REFCOUNT_FILE}" 2>/dev/null || echo 0)
  if [ -z "${val}" ] || ! [ "${val}" -eq "${val}" ] 2>/dev/null; then
    echo 0
    return
  fi
  echo "${val}"
}

locked_refcount_op() {
  local op=$1
  (
    exec 8>"${LOCK_FILE}"
    if command -v flock >/dev/null 2>&1; then
      flock 8
    fi
    local current
    current=$(read_refcount)
    case "${op}" in
      inc) echo $(( current + 1 )) > "${REFCOUNT_FILE}" ;;
      dec)
        local next=$(( current - 1 ))
        [ "${next}" -lt 0 ] && next=0
        echo "${next}" > "${REFCOUNT_FILE}"
        ;;
    esac
  )
}

serve() {
  mkdir -p "${BRIDGE_DIR}"
  cap_log
  rm -f "${FIFO_PATH}"
  mkfifo "${FIFO_PATH}"
  chmod 600 "${FIFO_PATH}"
  echo "$$" > "${PID_FILE}"
  trap cleanup EXIT
  trap 'exit 0' INT TERM
  # Don't trap HUP — let nohup's SIG_IGN stand so closing the
  # launching terminal doesn't trigger cleanup-then-spin.

  while [ -p "${FIFO_PATH}" ]; do
    if ! copy_to_clipboard < "${FIFO_PATH}"; then
      if [ "$(read_refcount)" -le 0 ]; then
        exit 0
      fi
      cap_log
      sleep 1
      continue
    fi

    local rc
    rc=$(read_refcount)
    if [ "${rc}" -le 0 ]; then
      exit 0
    fi
  done
}

ensure_running() {
  mkdir -p "${BRIDGE_DIR}"

  if ! clipboard_available; then
    return 1
  fi

  exec 9>"${LOCK_FILE}"
  if command -v flock >/dev/null 2>&1; then
    flock 9
  fi

  if is_running && [ -p "${FIFO_PATH}" ]; then
    return 0
  fi

  kill_stale
  rm -f "${FIFO_PATH}"
  cap_log

  COPILOT_BRIDGE_DIR="${BRIDGE_DIR}" COPILOT_CLIPBOARD_FIFO="${FIFO_PATH}" \
    nohup "$0" --serve 9>&- >> "${LOG_FILE}" 2>&1 < /dev/null &

  local pid=$!
  local _try
  for _try in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
    if kill -0 "${pid}" 2>/dev/null && [ -p "${FIFO_PATH}" ]; then
      return 0
    fi
    sleep 0.1
  done

  return 1
}

case "${1:-}" in
  --ensure-running)
    ensure_running
    ;;
  --serve)
    serve
    ;;
  --stop-if-idle)
    local rc
    rc=$(read_refcount)
    if [ "${rc}" -le 0 ] && is_running; then
      kill_stale
      rm -f "${FIFO_PATH}"
    fi
    ;;
  --inc-ref)
    locked_refcount_op inc
    ;;
  --dec-ref)
    locked_refcount_op dec
    ;;
  *)
    echo "Press Ctrl+C to stop the clipboard bridge."
    serve
    ;;
esac
