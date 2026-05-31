#!/usr/bin/env bash
# stop.sh — force-quit running copilot-wrapper-v2 microVMs.
#
#   ./stop.sh            # stop ALL running instances
#   ./stop.sh 0          # stop only the VM in slot 0
#
# You normally DON'T need this: exit the guest (or let the command finish) and the
# VM reboots, which makes Firecracker exit and returns you to your shell. Use this
# only when a guest is WEDGED and the console won't respond — Firecracker holds the
# terminal in raw mode, so Ctrl-C can't reach the host. run.sh records each VM's
# Firecracker PID in run/fc-<slot>.pid; this stops them (SIGTERM, then SIGKILL).
set -uo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
RUN_BASE="${SCRIPT_DIR}/run"
SLOT="${1:-}"
STAGING_ROOT="${STAGING_ROOT:-/run/copilot-wrapper-v2}"

# Best-effort cleanup of a slot's per-VM NFS export + bind-mount. Normally run.sh's
# own cleanup() does this, but if run.sh was itself SIGKILLed the export/bind can
# linger (with AUTO_TEARDOWN off the NFS server stays up, so a stale per-project
# export would keep that folder shared to the dead VM's IP). Slot -> IP and slot ->
# staging path are deterministic (must match run.sh), so we can clean by slot.
# Guarded by `[ -d ]` so we only invoke sudo when there's actually something to do.
unexport_slot() {
  local slot="$1" staging guest_ip
  staging="${STAGING_ROOT}/${slot}/project"
  guest_ip="172.16.0.$(( 10 + slot ))"
  [ -d "${staging}" ] || return 0
  echo "  cleaning up leftover NFS export for slot ${slot} (sudo)..."
  sudo exportfs -u "${guest_ip}:${staging}" 2>/dev/null || true
  sudo umount "${staging}" 2>/dev/null || sudo umount -l "${staging}" 2>/dev/null || true
  sudo rmdir "${staging}" 2>/dev/null || true
  sudo rmdir "$(dirname "${staging}")" 2>/dev/null || true
}

shopt -s nullglob
if [ -n "${SLOT}" ]; then
  files=("${RUN_BASE}/fc-${SLOT}.pid")
else
  files=("${RUN_BASE}"/fc-*.pid)
fi

found=0
for f in "${files[@]}"; do
  [ -f "${f}" ] || continue
  pid=$(cat "${f}" 2>/dev/null)
  if [ -z "${pid}" ] || ! kill -0 "${pid}" 2>/dev/null; then
    rm -f "${f}"            # stale pid file from a VM that already exited
    continue
  fi
  # Guard against PID reuse: only kill if this PID is really a Firecracker process.
  comm=$(cat "/proc/${pid}/comm" 2>/dev/null || true)
  if [ "${comm}" != "firecracker" ]; then
    echo "Skipping ${f##*/}: pid ${pid} is not firecracker (now '${comm:-gone}') — removing stale pid file."
    rm -f "${f}"
    continue
  fi
  found=1
  echo "Stopping Firecracker pid ${pid} (${f##*/})..."
  kill -TERM "${pid}" 2>/dev/null || true
  for _ in $(seq 1 25); do
    kill -0 "${pid}" 2>/dev/null || break
    sleep 0.2
  done
  if kill -0 "${pid}" 2>/dev/null; then
    echo "  still alive — sending SIGKILL"
    kill -KILL "${pid}" 2>/dev/null || true
  fi
  # Now that Firecracker is gone, clear any per-slot NFS export/bind it left behind
  # (no-op if a live run.sh already cleaned, or if AUTO_TEARDOWN handled it).
  base=${f##*/}; slot=${base#fc-}; slot=${slot%.pid}
  case "${slot}" in
    ''|*[!0-9]*) : ;;                 # not a numeric slot — skip
    *) unexport_slot "${slot}" ;;
  esac
done

if [ "${found}" -eq 0 ]; then
  echo "No running copilot-wrapper-v2 VMs found."
else
  echo "Done. (run.sh will finish its own cleanup — NFS unexport, config merge.)"
  echo "Tip: if your terminal looks garbled after a SIGKILL, run:  reset"
fi

# Auto-teardown of the shared per-host-boot infrastructure (NFS + bridge/tap/NAT)
# when no VMs remain. OFF by default (the infra is kept up so the next run skips the
# sudo setup; it all clears on a host reboot). Set AUTO_TEARDOWN=1 to opt in. A live
# run.sh normally owns this in its own cleanup(); this is a fallback for an ORPHANED
# Firecracker (run.sh already gone) that you stopped here. Give any live run.sh
# cleanups a moment to remove their pid files first, and serialize with run.sh via
# the same lock. A live run.sh mid-launch leaves a starting.<pid> marker, which
# counts as "busy" so we don't tear down under it.
case "${AUTO_TEARDOWN:-}" in 1|true|yes|on) auto_teardown=1 ;; *) auto_teardown="" ;; esac
if [ -n "${NO_AUTO_TEARDOWN:-}" ]; then auto_teardown=""; fi   # deprecated override
if [ -n "${auto_teardown}" ] && [ "${found}" -ne 0 ]; then
  sleep 1
  (
    exec 6>"${RUN_BASE}/infra-teardown.lock"; flock 6
    busy=0
    for f in "${RUN_BASE}"/fc-*.pid "${RUN_BASE}"/starting.*; do
      [ -e "${f}" ] || continue
      pid=$(cat "${f}" 2>/dev/null || true)
      if [ -z "${pid}" ] || ! kill -0 "${pid}" 2>/dev/null; then
        rm -f "${f}"; continue
      fi
      case "${f}" in
        *.pid)
          if [ "$(cat "/proc/${pid}/comm" 2>/dev/null || true)" = "firecracker" ]; then
            busy=1
          else
            rm -f "${f}"
          fi ;;
        *) busy=1 ;;
      esac
    done
    if [ "${busy}" -eq 0 ]; then
      echo "==> No VMs left — tearing down NFS + network (AUTO_TEARDOWN=1)"
      sudo "${SCRIPT_DIR}/teardown-nfs.sh" >/dev/null 2>&1 || true
      sudo "${SCRIPT_DIR}/teardown-net.sh" >/dev/null 2>&1 || true
    fi
  )
fi
