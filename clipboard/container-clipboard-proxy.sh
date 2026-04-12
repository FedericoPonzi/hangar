#!/usr/bin/env bash
set -euo pipefail

TOOL=$(basename "$0")

has_flag() {
  local expected=$1
  shift
  local arg
  for arg in "$@"; do
    if [ "$arg" = "$expected" ]; then
      return 0
    fi
  done
  return 1
}

write_to_fifo() {
  local fifo=$1
  shift

  if [ -t 0 ]; then
    local payload=""
    local after_double_dash=0
    local arg
    for arg in "$@"; do
      if [ "$after_double_dash" = "1" ]; then
        payload+="${payload:+ }${arg}"
        continue
      fi
      if [ "$arg" = "--" ]; then
        after_double_dash=1
        continue
      fi
      case "$arg" in
        -*) ;;
        *) payload+="${payload:+ }${arg}" ;;
      esac
    done
    printf '%s' "$payload" > "$fifo"
  else
    cat > "$fifo"
  fi
}

if [ -n "${COPILOT_CLIPBOARD_FIFO:-}" ] && [ -p "${COPILOT_CLIPBOARD_FIFO}" ]; then
  case "$TOOL" in
    wl-paste)
      echo "Clipboard reads are disabled while using the safe clipboard bridge." >&2
      exit 1
      ;;
    xclip)
      if has_flag -o "$@" || has_flag -out "$@" || has_flag --output "$@"; then
        echo "Clipboard reads are disabled while using the safe clipboard bridge." >&2
        exit 1
      fi
      ;;
    xsel)
      if ! has_flag -i "$@" && ! has_flag --input "$@" && ! has_flag -a "$@" && ! has_flag --append "$@"; then
        echo "Clipboard reads are disabled while using the safe clipboard bridge." >&2
        exit 1
      fi
      ;;
  esac

  write_to_fifo "${COPILOT_CLIPBOARD_FIFO}" "$@"
  exit 0
fi

if [ ! -x "/usr/bin/${TOOL}" ]; then
  echo "${TOOL} is not installed in this image." >&2
  exit 1
fi

exec "/usr/bin/${TOOL}" "$@"
