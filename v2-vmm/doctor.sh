#!/bin/bash
# doctor.sh — check that this host can run v2, and optionally set it up.
#
#   ./doctor.sh         report; exits 1 if something needs your action first
#   ./doctor.sh --fix   also fetch Firecracker + kernel, build the rootfs, install
#                       the passwordless helper and start networking + NFS (sudo)
#   TAP_POOL_SIZE=16 ./doctor.sh --fix   also allow up to 16 VMs at once
#
# ok | todo (--fix does it; run.sh does most on first launch) | warn (an optional
# feature is off) | FAIL (only you can fix it).
set -uo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
HERE=$(dirname "$0")
source "${SCRIPT_DIR}/stamps.sh"
# exportfs, iptables, mkfs.ext4 and ip often live in sbin, outside a user's PATH.
SBIN_PATH=${SBIN_PATH-/usr/sbin:/sbin}
[ -z "${SBIN_PATH}" ] || PATH="${PATH}:${SBIN_PATH}"

FIX=""
case "$#:${1:-}" in
  0:) ;;
  1:--fix) FIX=1 ;;
  *) echo "usage: $0 [--fix]" >&2; exit 2 ;;
esac
if [ "$(id -u)" -eq 0 ]; then
  echo "doctor.sh: run it as the user who will use run.sh, not as root (it calls sudo where needed)." >&2
  exit 2
fi

ROOTFS="${SCRIPT_DIR}/rootfs.ext4"
KERNEL="${SCRIPT_DIR}/vmlinux"
TAP_PREFIX=${TAP_PREFIX:-fc-tap}
STAGING_ROOT=${STAGING_ROOT:-/run/copilot-wrapper-v2}
PRIV_DIR=${VMM_PRIV_DIR:-/usr/local/libexec/copilot-wrapper-v2}
PRIV_HELPER="${PRIV_DIR}/vmm-priv"

have() { command -v "$1" >/dev/null 2>&1; }
valid_pool_size() { [[ "${TAP_POOL_SIZE}" =~ ^[1-9][0-9]{0,2}$ ]] && [ "${TAP_POOL_SIZE}" -le 200 ]; }
have_fc() { [ -x "${SCRIPT_DIR}/firecracker" ] || have firecracker; }
rootfs_state() {
  [ -f "${ROOTFS}" ] || { echo missing; return; }
  if [ "$(cat "${ROOTFS}.buildinfo" 2>/dev/null)" = "$(rootfs_stamp "${SCRIPT_DIR}")" ]; then
    echo current
  else
    echo stale
  fi
}
# Same test as run.sh: installed, matching this checkout, and allowed by sudoers.
helper_state() {
  [ -x "${PRIV_HELPER}" ] || { echo missing; return; }
  [ "$(cat "${PRIV_DIR}/VERSION" 2>/dev/null)" = "$(priv_stamp "${SCRIPT_DIR}")" ] || { echo stale; return; }
  if sudo -n -l "${PRIV_HELPER}" >/dev/null 2>&1; then echo current; else echo denied; fi
}
slot_count() {
  local n=0
  while [ "${n}" -lt 200 ] && ip link show "${TAP_PREFIX}${n}" >/dev/null 2>&1; do n=$((n + 1)); done
  echo "${n}"
}
net_up() { [ "$(slot_count)" -gt 0 ] && [ -f "${STAGING_ROOT}/lan-block-v2" ]; }
# Slots asked for with TAP_POOL_SIZE that don't exist yet (setup-net.sh only adds).
pool_short() {
  [ -n "${TAP_POOL_SIZE:-}" ] && [ "$(slot_count)" -lt "${TAP_POOL_SIZE}" ]
}
nfs_up() { [ -f "${STAGING_ROOT}/nfs-ready" ]; }

line() { printf '%-5s %s\n' "$1" "$2"; [ -z "${3:-}" ] || printf '      -> %s\n' "$3"; }
ok()   { line ok "$1"; }
todo() { line todo "$1" "$2"; TODO=$((TODO + 1)); }
warn() { line warn "$1" "$2"; }
fail() { line FAIL "$1" "$2"; FAILED=$((FAILED + 1)); }

report() {
  FAILED=0 TODO=0
  if [ ! -e /dev/kvm ]; then
    fail "KVM: /dev/kvm is missing" \
      "enable virtualization (VT-x/AMD-V) in firmware, or nested virtualization if this host is a VM"
  elif [ ! -r /dev/kvm ] || [ ! -w /dev/kvm ]; then
    fail "KVM: /dev/kvm is not accessible to $(id -un)" "sudo usermod -aG kvm \$USER, then log in again"
  else
    ok "KVM"
  fi

  local missing="" tool
  for tool in flock:util-linux realpath:coreutils mkfs.ext4:e2fsprogs sudo:sudo ip:iproute2 iptables:iptables ip6tables:iptables \
      "exportfs:nfs-kernel-server or nfs-utils"; do
    have "${tool%%:*}" || missing+="${missing:+, }${tool%%:*} (${tool#*:})"
  done
  if [ -n "${missing}" ]; then
    fail "missing host tools: ${missing}" "install them with your package manager"
  else
    ok "host tools"
  fi

  if have_fc && [ -f "${KERNEL}" ]; then
    ok "Firecracker + guest kernel"
  elif have curl; then
    todo "Firecracker + guest kernel are not installed" "${HERE}/install-firecracker.sh"
  else
    fail "Firecracker + guest kernel are not installed, and curl is missing" "install curl"
  fi

  local state
  state=$(rootfs_state)
  if [ "${state}" = current ]; then
    ok "rootfs.ext4 is up to date"
    have docker || warn "docker is missing" "needed to rebuild the rootfs after an update"
  elif have docker; then
    todo "rootfs.ext4 is ${state}" "${HERE}/build.sh (takes a few minutes)"
  else
    fail "rootfs.ext4 is ${state} and docker is missing" "install docker (used to build the rootfs)"
  fi

  case "$(helper_state)" in
    current) ok "passwordless helper" ;;
    missing) todo "passwordless helper is not installed: every run asks for sudo" "sudo ${HERE}/install-privileged.sh" ;;
    stale) todo "passwordless helper is outdated" "sudo ${HERE}/install-privileged.sh" ;;
    denied) todo "passwordless helper is not allowed for $(id -un)" "sudo ${HERE}/install-privileged.sh" ;;
  esac

  local hint="needed once per host boot: run.sh does it on launch, or ${HERE}/doctor.sh --fix"
  local slots
  slots=$(slot_count)
  if [ -n "${TAP_POOL_SIZE:-}" ] && ! valid_pool_size; then
    fail "TAP_POOL_SIZE='${TAP_POOL_SIZE}' is not a number from 1 to 200" "unset it or pick e.g. TAP_POOL_SIZE=16"
  elif [ "${slots}" -eq 0 ]; then
    todo "VM network is not set up" "${hint}"
  elif [ ! -f "${STAGING_ROOT}/lan-block-v2" ]; then
    todo "VM network needs LAN blocking" "${hint}"
  elif pool_short; then
    todo "VM network has ${slots} slots; TAP_POOL_SIZE asks for ${TAP_POOL_SIZE}" "TAP_POOL_SIZE=${TAP_POOL_SIZE} ${HERE}/doctor.sh --fix"
  else
    ok "VM network (${slots} slot$([ "${slots}" -eq 1 ] || echo s))"
  fi
  if nfs_up; then ok "NFS server"; else todo "NFS server is not set up" "${hint}"; fi

  if have python3; then
    ok "python3"
  else
    warn "python3 is missing" "Copilot won't start (its session history needs it); resize and clipboard are off"
  fi
  if have wl-copy || have xclip || have xsel; then
    ok "host clipboard tool"
  else
    warn "no host clipboard tool" "install wl-clipboard (Wayland) or xclip/xsel (X11) to copy out of the VM"
  fi
}

# Same split as run.sh: the installed helper if usable, else the repo copy under sudo.
setup() {
  if [ "$(helper_state)" = current ]; then
    sudo -n "${PRIV_HELPER}" "$@"
  else
    sudo "${SCRIPT_DIR}/vmm-priv" "$@"
  fi
}
step() { echo "==> $1"; shift; "$@" || echo "    failed; see above"; }
fix() {
  { have_fc && [ -f "${KERNEL}" ]; } || step "Fetching Firecracker + guest kernel" "${SCRIPT_DIR}/install-firecracker.sh"
  [ "$(rootfs_state)" = current ] || step "Building rootfs.ext4 (a few minutes)" "${SCRIPT_DIR}/build.sh"
  [ "$(helper_state)" = current ] || step "Installing the passwordless helper (sudo)" sudo "${SCRIPT_DIR}/install-privileged.sh"
  { net_up && ! pool_short; } || step "Setting up the VM network (sudo)" setup setup-net ${TAP_POOL_SIZE:+"${TAP_POOL_SIZE}"}
  nfs_up || step "Starting the NFS server (sudo)" setup setup-nfs
}

report
if [ -n "${FIX}" ] && [ "${FAILED}" -eq 0 ] && [ "${TODO}" -gt 0 ]; then
  echo
  fix
  echo
  echo "==> Re-checking"
  report
fi
echo
if [ "${FAILED}" -gt 0 ]; then
  echo "Fix the FAIL items above first."
  exit 1
elif [ -n "${FIX}" ] && [ "${TODO}" -gt 0 ]; then
  echo "Some setup steps failed; see their output above."
  exit 1
elif [ "${TODO}" -gt 0 ]; then
  echo "Nothing blocks run.sh. To set up the rest now: ${HERE}/doctor.sh --fix"
else
  echo "Ready: ${HERE}/run.sh <project>"
fi
