#!/usr/bin/env bash
# run.sh — boot the Copilot CLI inside a Firecracker microVM.
#
#   ./run.sh                       # current dir, default `copilot --banner`
#   ./run.sh ~/my-project          # specific project dir
#   ./run.sh ~/my-project copilot suggest "..."   # custom command
#   ./run.sh ~/my-project bash     # drop into a shell in the VM
#
# First-time auth:
#   ./run.sh ~/my-project copilot auth login --device
#
# Your project directory is LIVE-mounted into the VM over NFS: edits made by
# Copilot inside the VM appear on the host immediately (and vice-versa), exactly
# like a normal shared folder — no copy-in/out, no waiting for poweroff. This
# requires a one-time (per host boot) `sudo ./setup-net.sh` and `sudo ./setup-nfs.sh`.
#
# The project can live ANYWHERE on your filesystem. run.sh exports ONLY that one
# folder, ONLY to this VM's IP, for the lifetime of the VM, then unexports it on
# exit. Nothing else is ever shared. Copilot's auth/config persists in its own
# small disk image, copied in on start and merged back on exit.
#
# Concurrency: run as many instances as the tap pool allows (default 8). Each gets
# its own scratch disk (over the shared read-only rootfs), tap + guest IP, and per-VM NFS export. NFS makes shared
# project access safe (it's a real shared filesystem).
#
# run.sh uses `sudo` for the per-project NFS export/unexport (it prompts once, up
# front). The setup scripts also use sudo.
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

ROOTFS="${SCRIPT_DIR}/rootfs.ext4"
KERNEL="${SCRIPT_DIR}/vmlinux"
# Prefer the local binary; fall back to a system-wide one on PATH.
FC_BIN="${SCRIPT_DIR}/firecracker"
[ -x "${FC_BIN}" ] || FC_BIN=$(command -v firecracker || echo "${SCRIPT_DIR}/firecracker")
FC_TEMPLATE="${SCRIPT_DIR}/firecracker.config.template.json"

# Network pool — MUST match setup-net.sh.
TAP_PREFIX=${TAP_PREFIX:-fc-tap}
TAP_POOL_SIZE=${TAP_POOL_SIZE:-8}
GATEWAY_IP=${GATEWAY_IP:-172.16.0.1}
GUEST_CIDR=${GUEST_CIDR:-24}
NFS_SERVER=${NFS_SERVER:-${GATEWAY_IP}}   # host bridge IP serves NFS
VCPUS=${VCPUS:-2}
MEM_MIB=${MEM_MIB:-2048}
# Guest-writable space on top of the shared read-only rootfs (sparse: the host only
# pays for what the guest actually writes; discarded when the VM exits).
SCRATCH_MB=${SCRATCH_MB:-8192}
COPILOT_DNS=${COPILOT_DNS:-8.8.8.8}
CLIP_DIR="${SCRIPT_DIR}/../common/clipboard"

# QUIET (default ON; set QUIET=0 to opt out) -> suppress kernel boot/shutdown spam
#   (adds `quiet loglevel=0` to the kernel cmdline), Firecracker's own operational
#   logging, and the chatty host-/guest-side progress lines. Real errors, warnings
#   and the NFS rescue banner are still shown (Firecracker's log is dumped if it
#   exits abnormally).
# CONFIG_READONLY (default OFF; set CONFIG_READONLY=1 to opt in) -> don't write the
#   VM's Copilot state (sessions, history, settings, auth) back to the host on exit
#   IF the host config dir was non-empty when the VM started. The very first time
#   you authenticate (host config empty), or when argv contains an auth/login word,
#   it IS written back so the login persists. By default everything is merged back.
# CLIPBOARD (default ON; set CLIPBOARD=0 to opt out) -> let the guest copy text to
#   your host clipboard: its `xclip` forwards over vsock to clip-bridge.py, which
#   pipes into wl-copy/xclip/xsel. One-way: the guest can never read your clipboard.
# AUTO_TEARDOWN (default OFF; set AUTO_TEARDOWN=1 to opt in) -> when the LAST microVM
#   exits, tear the shared per-host-boot infra (NFS server + bridge/tap/NAT) back
#   down. Default OFF keeps it up so subsequent runs skip the (sudo) setup; it all
#   lives in kernel runtime + /run, so a host REBOOT clears it and the next run
#   re-provisions automatically. (The deprecated NO_AUTO_TEARDOWN is still honoured.)
QUIET=${QUIET-1}
case "${QUIET}" in 0|false|no|off|"") QUIET="" ;; *) QUIET=1 ;; esac
CONFIG_READONLY=${CONFIG_READONLY-}
case "${CONFIG_READONLY}" in 0|false|no|off|"") CONFIG_READONLY="" ;; *) CONFIG_READONLY=1 ;; esac
CLIPBOARD=${CLIPBOARD-1}
case "${CLIPBOARD}" in 0|false|no|off|"") CLIPBOARD="" ;; *) CLIPBOARD=1 ;; esac
AUTO_TEARDOWN=${AUTO_TEARDOWN-}
case "${AUTO_TEARDOWN}" in 1|true|yes|on) AUTO_TEARDOWN=1 ;; *) AUTO_TEARDOWN="" ;; esac
if [ -n "${QUIET}" ]; then BOOT_EXTRA="quiet loglevel=0 "; else BOOT_EXTRA=""; fi

# Which agent CLI to run (see common/harness.sh); all are baked into the rootfs.
HARNESS=${HARNESS:-copilot}
# shellcheck source=../common/harness.sh
source "${SCRIPT_DIR}/../common/harness.sh"
if ! harness_load "${HARNESS}" /home/appuser; then
  echo "Error: unknown HARNESS '${HARNESS}' (supported: ${HARNESSES})" >&2
  exit 1
fi

# Persistent agent auth/state — a plain host DIRECTORY per harness (inspectable,
# shared by all instances). Copied into a per-VM disk on start, merged back on exit.
if [ "${HARNESS}" = copilot ]; then
  CONFIG_DIR=${AGENT_CONFIG_DIR:-${HOST_COPILOT_DIR:-"${HOME}/dev/copilot_config"}}
else
  CONFIG_DIR=${AGENT_CONFIG_DIR:-"${HOME}/dev/${HARNESS}_config"}
fi

# Per-VM project exports are bind-mounted here (root-owned, tmpfs, clears on
# reboot) so the guest never sees your real host path and cleanup is slot-keyed.
STAGING_ROOT=${STAGING_ROOT:-/run/copilot-wrapper-v2}
# NFS server readiness marker (written by setup-nfs.sh). Kept under /run (tmpfs)
# on purpose: the NFS service, firewall rule and sysctls it sets up are all lost
# on host reboot, so the marker MUST vanish on reboot too — otherwise run.sh's
# auto-setup would wrongly think NFS is still ready after a reboot.
NFS_READY_MARKER="${STAGING_ROOT}/nfs-ready"

HOST_WORKDIR=${1:-$(pwd)}
shift 1 2>/dev/null || true
HOST_WORKDIR=$(cd "${HOST_WORKDIR}" && pwd)
PROJECT_NAME=$(basename "${HOST_WORKDIR}")

# Per-run scratch dir (unique per invocation so concurrent runs don't collide).
RUN_BASE="${SCRIPT_DIR}/run"
LOCK_DIR="${RUN_BASE}/locks"
mkdir -p "${RUN_BASE}" "${LOCK_DIR}"
# Lifecycle marker: present from process start until our Firecracker pid file
# exists (written just before boot, removed in cleanup). The auto-teardown
# idle-check treats any LIVE starter as "a VM is using the shared infra", so a
# concurrently-exiting VM can't tear net/NFS down out from under a launch that has
# already (re)provisioned + exported but not yet booted. Keyed by PID, not slot,
# so it covers the whole run including the pre-slot setup phase.
STARTING_MARKER="${RUN_BASE}/starting.$$"
echo "$$" > "${STARTING_MARKER}"
RUN_DIR=$(mktemp -d "${RUN_BASE}/run.XXXXXX")
# Remove the scratch dir + starting marker on ANY early exit (a failed
# precondition, slot claim or export below would otherwise leak them). Superseded
# by the full cleanup() trap once the NFS export is live.
trap 'rm -rf "${RUN_DIR}"; rm -f "${STARTING_MARKER}"' EXIT
SCRATCH_DISK="${RUN_DIR}/scratch.ext4"
CONFIG_DISK="${RUN_DIR}/config.ext4"
CONFIG_MANIFEST="${RUN_DIR}/config.manifest"
META_DISK="${RUN_DIR}/meta.ext4"
# Raw (no filesystem) drive the guest writes the command's exit status to.
STATUS_DISK="${RUN_DIR}/status.img"
VM_CONFIG="${RUN_DIR}/vm-config.json"
FC_LOG="${RUN_DIR}/firecracker.log"
FC_ERR="${RUN_DIR}/firecracker.stderr"

die() { echo "Error: $*" >&2; exit 1; }
# Informational chatter — silenced by QUIET=1 (errors/warnings use echo/die directly).
say() { [ -n "${QUIET:-}" ] && return 0; echo "$@"; }
case "${SCRATCH_MB}" in
  ''|*[!0-9]*) SCRATCH_MB=0 ;;
  *) SCRATCH_MB=$(( 10#${SCRATCH_MB} )) ;;
esac
[ "${SCRATCH_MB}" -gt 0 ] || die "SCRATCH_MB must be a positive number of MiB."

# --- Single-command setup: auto-provision anything that's missing ----------
# Goal: `./run.sh .` Just Works from a fresh checkout. Each step below is skipped
# when its output already exists, so steady-state runs are instant. To update a
# component, delete its output (or run its script directly); set NO_AUTO_SETUP=1
# to manage everything yourself.
#
# Stamp of the guest-baked sources; used both here (rebuild-if-stale) and as a
# hard precondition further down.
source_stamp() { cat "${SCRIPT_DIR}/vm-init.sh" "${SCRIPT_DIR}/Dockerfile" "${SCRIPT_DIR}/winsize.py" "${CLIP_DIR}/clip-shim" "${SCRIPT_DIR}/../common/harness.sh" 2>/dev/null | sha256sum | cut -d' ' -f1; }
EXPECTED_STAMP=$(source_stamp)

ensure_prereqs() {
  # 1. Firecracker binary + guest kernel (fetch only if missing — delete to update).
  local have_fc=""
  { [ -x "${FC_BIN}" ] || command -v firecracker >/dev/null 2>&1; } && have_fc=1
  if [ -z "${have_fc}" ] || [ ! -f "${KERNEL}" ]; then
    echo "==> Firecracker binary/kernel missing — running install-firecracker.sh"
    "${SCRIPT_DIR}/install-firecracker.sh" || die "install-firecracker.sh failed."
  fi
  # 2. Root filesystem (build if missing OR stale vs the guest-baked sources).
  local have_stamp=""
  [ -f "${ROOTFS}.buildinfo" ] && have_stamp=$(cat "${ROOTFS}.buildinfo" 2>/dev/null)
  if [ ! -f "${ROOTFS}" ]; then
    echo "==> rootfs.ext4 missing — building it (./build.sh; this takes a few minutes)"
    "${SCRIPT_DIR}/build.sh" || die "build.sh failed."
  elif [ "${have_stamp}" != "${EXPECTED_STAMP}" ]; then
    echo "==> rootfs.ext4 is stale (vm-init.sh/Dockerfile/winsize.py/clip-shim/harness.sh changed) — rebuilding (./build.sh)"
    "${SCRIPT_DIR}/build.sh" || die "build.sh failed."
  fi
  # 3. Host networking: bridge + tap pool (gone after each host reboot).
  if ! ip link show "${TAP_PREFIX}0" >/dev/null 2>&1; then
    say "==> Host network not set up — running setup-net.sh (sudo)"
    if [ -n "${QUIET}" ]; then
      sudo "${SCRIPT_DIR}/setup-net.sh" >/dev/null || die "setup-net.sh failed (re-run without QUIET to see details)."
    else
      sudo "${SCRIPT_DIR}/setup-net.sh" || die "setup-net.sh failed."
    fi
  fi
  # 4. NFS server (per host boot). Must come AFTER networking (its firewall rule
  #    references the VM subnet created by setup-net.sh).
  if [ ! -f "${NFS_READY_MARKER}" ]; then
    say "==> NFS server not ready — running setup-nfs.sh (sudo)"
    if [ -n "${QUIET}" ]; then
      sudo "${SCRIPT_DIR}/setup-nfs.sh" >/dev/null || die "setup-nfs.sh failed (re-run without QUIET to see details)."
    else
      sudo "${SCRIPT_DIR}/setup-nfs.sh" || die "setup-nfs.sh failed."
    fi
  fi
}
# Serialize provisioning across concurrent launchers: the first one builds/sets up,
# the rest wait and then find everything already in place (the checks re-run
# inside the lock). Brief contention from another launcher's no-op checks is
# normal, so only long waits are announced.
if [ -z "${NO_AUTO_SETUP:-}" ]; then
  exec {PROVISION_FD}>"${LOCK_DIR}/provision.lock"
  if ! flock -w 3 "${PROVISION_FD}"; then
    echo "==> Waiting for another run.sh to finish provisioning (build/setup)..." >&2
    flock "${PROVISION_FD}"
  fi
  # Hold off an in-flight AUTO_TEARDOWN; once we release, it sees our starting marker.
  exec {TEARDOWN_FD}>"${RUN_BASE}/infra-teardown.lock"
  flock "${TEARDOWN_FD}"
  # Sources may have been edited (and rebuilt) while we waited.
  EXPECTED_STAMP=$(source_stamp)
  # Don't let build/setup children (e.g. daemons) inherit and pin the locks.
  ( exec {PROVISION_FD}>&- {TEARDOWN_FD}>&-; ensure_prereqs ) || exit $?
  exec {PROVISION_FD}>&- {TEARDOWN_FD}>&-
fi

# --- Preconditions ---------------------------------------------------------
[ -f "${ROOTFS}" ]   || die "rootfs not found (${ROOTFS}). Run ./build.sh first."
# Refuse to boot a stale rootfs. build.sh stamps rootfs.ext4 with a hash of the
# guest-baked sources (vm-init.sh, Dockerfile, winsize.py, clip-shim, harness.sh); if you changed any and did
# not rebuild, the boot would silently use the OLD guest init. (Auto-setup above
# normally rebuilds for you; this guards the NO_AUTO_SETUP path.)
ROOTFS_STAMP_FILE="${ROOTFS}.buildinfo"
if [ ! -f "${ROOTFS_STAMP_FILE}" ]; then
  die "rootfs.ext4 has no build stamp — it was built by an older build.sh. Rebuild it: ./build.sh"
elif [ "$(cat "${ROOTFS_STAMP_FILE}" 2>/dev/null)" != "${EXPECTED_STAMP}" ]; then
  die "rootfs.ext4 is STALE: vm-init.sh, the Dockerfile, winsize.py, clip-shim or harness.sh changed since it was built. Rebuild it: ./build.sh"
fi
[ -f "${KERNEL}" ]   || die "kernel not found (${KERNEL}). Run ./install-firecracker.sh."
[ -x "${FC_BIN}" ]   || die "firecracker binary not found (${FC_BIN}). Run ./install-firecracker.sh."
[ -e /dev/kvm ]      || die "/dev/kvm not found. Firecracker requires KVM (see README)."
if [ ! -r /dev/kvm ] || [ ! -w /dev/kvm ]; then
  die "/dev/kvm is not accessible. Add yourself: sudo usermod -aG kvm \$USER"
fi
command -v mkfs.ext4 >/dev/null || die "mkfs.ext4 (e2fsprogs) is required."
command -v debugfs   >/dev/null || die "debugfs (e2fsprogs) is required."
command -v rsync     >/dev/null || die "rsync is required (used to persist auth/config)."
command -v flock     >/dev/null || die "flock (util-linux) is required."
command -v realpath  >/dev/null || die "realpath (coreutils) is required."
command -v sudo      >/dev/null || die "sudo is required (used to export your project over NFS)."
[ -f "${NFS_READY_MARKER}" ] || die "NFS server not ready. Run once per boot: sudo ./setup-nfs.sh"

# --- Resolve the project path (it may live anywhere) -----------------------
WORK_REAL=$(realpath "${HOST_WORKDIR}")
[ -d "${WORK_REAL}" ] || die "project '${WORK_REAL}' is not a directory."
# The VM mounts as root, which NFS root_squash maps to YOU (anonuid). So your
# user must be able to read+traverse the project directory itself.
if [ ! -r "${WORK_REAL}" ] || [ ! -x "${WORK_REAL}" ]; then
  die "project '${WORK_REAL}' must be readable and traversable by your user ($(id -un)).
       NFS squashes the VM's root to your UID/GID, so it can't enter a dir you can't."
fi
HOST_UID=$(id -u)
HOST_GID=$(id -g)

# --- Claim a free network slot (tap + guest IP) from the pool --------------
# Each slot is guarded by a lock file; the lock is held (via an open fd) for the
# whole VM lifetime and auto-released when this process exits.
TAP_INDEX=""
for i in $(seq 0 $(( TAP_POOL_SIZE - 1 ))); do
  exec {fd}>"${LOCK_DIR}/${TAP_PREFIX}${i}.lock"
  if flock -n "${fd}"; then
    TAP_INDEX="${i}"
    break
  fi
  exec {fd}>&-
done
[ -n "${TAP_INDEX}" ] || die "all ${TAP_POOL_SIZE} VM slots are busy. Wait for one to free up, or grow the pool: sudo TAP_POOL_SIZE=N ./setup-net.sh"

TAP_DEV="${TAP_PREFIX}${TAP_INDEX}"
GUEST_IP="172.16.0.$(( 10 + TAP_INDEX ))"
GUEST_MAC=$(printf 'AA:FC:00:00:00:%02x' "$(( TAP_INDEX + 1 ))")
ip link show "${TAP_DEV}" >/dev/null 2>&1 || die "tap '${TAP_DEV}' missing. Run: sudo ./setup-net.sh"

# --- Export ONLY this project, ONLY to this VM, over NFS --------------------
# Slot -> IP and slot -> staging path are both deterministic, so cleanup is
# slot-keyed: claiming a slot first clears any export a crashed run left behind.
# The project is bind-mounted under a root-owned staging dir (so the guest never
# learns your real host path) and exported to just this VM's IP with a unique
# fsid (one export per slot => no fsid collisions).
STAGING="${STAGING_ROOT}/${TAP_INDEX}/project"
NFS_FSID=$(( 100 + TAP_INDEX ))
# all_squash maps EVERY guest UID/GID (not just root) to the host user, so a
# compromised or misbehaving in-VM process can only ever touch the share as you —
# matching the "the VM acts solely as the host user" trust model. (root_squash
# would still trust non-root guest UIDs, which the guest fully controls.)
NFS_EXPORT_OPTS="rw,sync,no_subtree_check,sec=sys,all_squash,anonuid=${HOST_UID},anongid=${HOST_GID},fsid=${NFS_FSID}"
NFS_LOCK="${RUN_BASE}/nfs-export.lock"

# Prime sudo once (prompts up front, before the VM takes over the console), then
# keep the credential fresh so the exit-time unexport never blocks on a password.
# The keepalive watches THIS process and self-terminates if run.sh is killed
# (e.g. SIGKILL skips the trap), so the passwordless-sudo window can't outlive the
# run by more than one refresh interval.
say "==> Authorizing the per-project NFS export (sudo)"
sudo -v || die "sudo authorization failed; cannot export your project over NFS."
MAIN_PID=$$
( while kill -0 "${MAIN_PID}" 2>/dev/null; do sleep 50; sudo -n -v 2>/dev/null || exit 0; done ) &
SUDO_KEEPALIVE_PID=$!

nfs_unexport() {
  (
    exec 9>"${NFS_LOCK}"; flock 9
    sudo -n exportfs -u "${GUEST_IP}:${STAGING}" 2>/dev/null || true
    sudo -n umount "${STAGING}" 2>/dev/null || sudo -n umount -l "${STAGING}" 2>/dev/null || true
    sudo -n rmdir "${STAGING}" 2>/dev/null || true
    sudo -n rmdir "$(dirname "${STAGING}")" 2>/dev/null || true
  )
}

# When the LAST microVM exits, OPTIONALLY tear the shared per-host-boot
# infrastructure (NFS server + bridge/tap/NAT) back down. Default: KEEP it up
# (AUTO_TEARDOWN unset) so the next run skips the sudo setup; it all clears on a host
# reboot anyway. Set AUTO_TEARDOWN=1 to tear down on last exit instead. Skipped while
# ANY other Firecracker is alive OR any run.sh is mid-launch (a live starting.<pid>
# marker). Serialized via a lock so two VMs exiting together don't both act, and so a
# starting VM that holds this lock around its own provisioning isn't raced. MUST run
# while the sudo keepalive is still alive (uses sudo -n). This VM's own fc-<slot>.pid
# and starting marker must already be removed before calling.
infra_teardown_if_idle() {
  [ -n "${AUTO_TEARDOWN}" ] || return 0           # default: keep infra up
  [ -n "${NO_AUTO_TEARDOWN:-}" ] && return 0       # deprecated override, still honoured
  (
    exec 6>"${RUN_BASE}/infra-teardown.lock"; flock 6
    local f pid busy=0
    for f in "${RUN_BASE}"/fc-*.pid "${RUN_BASE}"/starting.*; do
      [ -e "${f}" ] || continue
      pid=$(cat "${f}" 2>/dev/null || true)
      if [ -z "${pid}" ] || ! kill -0 "${pid}" 2>/dev/null; then
        rm -f "${f}"; continue          # empty or dead -> stale, prune it
      fi
      case "${f}" in
        *.pid)
          # Guard against PID reuse: only a real firecracker counts.
          if [ "$(cat "/proc/${pid}/comm" 2>/dev/null || true)" = "firecracker" ]; then
            busy=1
          else
            rm -f "${f}"
          fi ;;
        *)  busy=1 ;;                    # starting.<pid>: a launch is in progress
      esac
    done
    if [ "${busy}" -eq 0 ]; then
      say "==> Last microVM exited — tearing down NFS + network (AUTO_TEARDOWN=1)"
      sudo -n "${SCRIPT_DIR}/teardown-nfs.sh" >/dev/null 2>&1 || true
      sudo -n "${SCRIPT_DIR}/teardown-net.sh" >/dev/null 2>&1 || true
    fi
  )
}
(
  exec 9>"${NFS_LOCK}"; flock 9 || exit 1
  # Clear any stale export/bind left on this slot by a previous crashed run
  # (best-effort; failures here are fine — there may be nothing to clear).
  sudo -n exportfs -u "${GUEST_IP}:${STAGING}" 2>/dev/null || true
  sudo -n umount "${STAGING}" 2>/dev/null || true
  # The real work: every step must succeed, so &&-chain it (note: `set -e` does
  # NOT apply inside a subshell on the left of `||`, hence the explicit chain).
  sudo -n mkdir -p "${STAGING}" \
    && sudo -n mount --bind "${WORK_REAL}" "${STAGING}" \
    && sudo -n exportfs -o "${NFS_EXPORT_OPTS}" "${GUEST_IP}:${STAGING}"
) || { kill "${SUDO_KEEPALIVE_PID}" 2>/dev/null; nfs_unexport; die "failed to export project over NFS (is the NFS server running? try: sudo ./setup-nfs.sh)"; }

# Apply deletions made inside the VM: a path the VM was given (CONFIG_MANIFEST) but
# no longer has is removed from the host — but only if the host copy is unchanged
# since launch, so another VM's newer write is never lost. Caller holds the lock.
propagate_config_deletions() {
  local guest=$1 path meta i dirs=()
  [ -s "${CONFIG_MANIFEST}" ] || return 0
  if [ -z "$(find "${guest}" -mindepth 1 -print -quit)" ]; then
    echo "WARNING: the VM's config came back empty; not propagating deletions." >&2
    return 0
  fi
  while IFS= read -r -d '' path && IFS= read -r -d '' meta; do
    if [ -e "${guest}/${path}" ] || [ -L "${guest}/${path}" ]; then continue; fi
    if [ "${meta##* }" = d ]; then
      dirs+=("${path}")
    elif [ "$(find "${CONFIG_DIR}/${path}" -maxdepth 0 -printf '%T@ %s %y' 2>/dev/null)" = "${meta}" ]; then
      rm -f "${CONFIG_DIR}/${path}"
    fi
  done < "${CONFIG_MANIFEST}"
  # Deepest first; rmdir keeps any directory that still holds something.
  for (( i=${#dirs[@]}-1; i>=0; i-- )); do
    rmdir "${CONFIG_DIR}/${dirs[i]}" 2>/dev/null || true
  done
}

# From here on, ANY exit must tear the export/bind down and stop the keepalive.
# (Also merges Copilot auth/config back out — but only once that disk exists.)
cleanup() {
  [ -n "${CLEANED_UP:-}" ] && return 0
  CLEANED_UP=1
  nfs_unexport
  # Remove our own pid + starting markers BEFORE the idle check so we don't count
  # ourselves as a still-running/launching VM. Then, if we were the last VM, tear
  # down NFS + networking (while the sudo keepalive is still alive so sudo -n works).
  [ -n "${FC_PID_FILE:-}" ] && rm -f "${FC_PID_FILE}"
  [ -n "${STARTING_MARKER:-}" ] && rm -f "${STARTING_MARKER}"
  infra_teardown_if_idle
  [ -n "${SUDO_KEEPALIVE_PID:-}" ] && kill "${SUDO_KEEPALIVE_PID}" 2>/dev/null
  if [ -n "${WINSIZE_PID:-}" ]; then
    kill "${WINSIZE_PID}" 2>/dev/null || true
    wait "${WINSIZE_PID}" 2>/dev/null || true
  fi
  if [ -n "${CLIP_PID:-}" ]; then
    kill "${CLIP_PID}" 2>/dev/null || true
    wait "${CLIP_PID}" 2>/dev/null || true
  fi
  if [ -f "${CONFIG_DISK}" ]; then
    if [ -n "${CONFIG_READONLY:-}" ] && [ -n "${CONFIG_PREEXISTING:-}" ] && [ -z "${CONFIG_FORCE_WRITEBACK:-}" ]; then
      # Host was already authenticated at launch and the user asked for read-only
      # config — skip the write-back to save time. (First-time auth, or an explicit
      # auth/login command, still falls through to the merge below, so logins are
      # never lost.)
      say "==> Skipping ${HARNESS} auth/config write-back (CONFIG_READONLY=1; host already authenticated)"
    else
      say ""
      say "==> Merging ${HARNESS} auth/config back to ${CONFIG_DIR}"
      local cout
      cout=$(mktemp -d)
      if debugfs -R "rdump / ${cout}" "${CONFIG_DISK}" >/dev/null 2>&1; then
        rm -rf "${cout}/lost+found"
        # Short lock so two finishing VMs don't interleave merges. -u keeps the NEWER
        # file (mtimes are preserved end-to-end), so a stale snapshot can't clobber a
        # freshly refreshed token.
        (
          exec 8>"${CONFIG_DIR}.lock"
          flock 8
          propagate_config_deletions "${cout}"
          rsync -au --exclude 'lost+found' "${cout}/" "${CONFIG_DIR}/"
        )
      else
        echo "WARNING: could not read the config disk back (auth changes may be lost)." >&2
      fi
      rm -rf "${cout}"
    fi
  fi
  rm -rf "${RUN_DIR}"
}
trap cleanup EXIT

# --- Per-instance scratch disk ---------------------------------------------
# Every VM boots the SHARED rootfs.ext4 read-only (no per-run copy) and vm-init.sh
# overlays it with this fresh, sparse, journal-less scratch disk, so guest writes
# (apt installs, /tmp, ...) never touch the shared image and vanish on exit.
# A rebuild renames a new rootfs.ext4 into place; running VMs keep the old inode.
say "==> Preparing instance scratch disk (slot ${TAP_INDEX}, ${GUEST_IP})"
truncate -s "${SCRATCH_MB}M" "${SCRATCH_DISK}"
mkfs.ext4 -F -q -O ^has_journal "${SCRATCH_DISK}"

# --- Copilot config: copy the host directory IN ----------------------------
# Lock against a concurrent VM's merge-back (cleanup() rsyncs into CONFIG_DIR
# under the same lock) so we never snapshot a half-written config directory.
mkdir -p "${CONFIG_DIR}"
# Record whether the host config already holds auth BEFORE this VM runs. Used by
# CONFIG_READONLY=1 to decide if the exit-time write-back can be skipped (it only
# skips when auth already existed; first-time logins are always written back).
CONFIG_PREEXISTING=""
if [ -n "$(find "${CONFIG_DIR}" -mindepth 1 ! -name 'lost+found' -print -quit 2>/dev/null)" ]; then
  CONFIG_PREEXISTING=1
fi
# If the user explicitly invoked an auth/login command, always write the config
# back even under CONFIG_READONLY — otherwise a deliberate (re)login would be
# silently discarded just because the config dir was already non-empty.
CONFIG_FORCE_WRITEBACK=""
for _arg in "$@"; do
  case "${_arg}" in
    auth|login|logout|signin|sign-in) CONFIG_FORCE_WRITEBACK=1 ;;
  esac
done
(
  exec 8>"${CONFIG_DIR}.lock"
  flock 8
  find "${CONFIG_DIR}" -mindepth 1 -path "${CONFIG_DIR}/lost+found" -prune -o \
    -printf '%P\0%T@ %s %y\0' > "${CONFIG_MANIFEST}"
  cfg_mb=$(du -sm "${CONFIG_DIR}" 2>/dev/null | cut -f1)
  cfg_mb=$(( cfg_mb * 2 + 256 ))
  truncate -s "${cfg_mb}M" "${CONFIG_DISK}"
  mkfs.ext4 -F -q -d "${CONFIG_DIR}" "${CONFIG_DISK}"
)

# --- Metadata disk: project name + network + NFS + command -----------------
# Each value is a raw file (read with `cat` in the guest, never sourced).
META_SRC=$(mktemp -d "${RUN_DIR}/meta-src.XXXXXX")
printf '%s\n' "${PROJECT_NAME}"            > "${META_SRC}/project_name"
printf '%s\n' "${HARNESS}"                 > "${META_SRC}/harness"
printf '%s\n' "${COPILOT_DNS}"             > "${META_SRC}/dns"
printf '%s\n' "${TERM:-xterm-256color}"    > "${META_SRC}/term"
printf '%s\n' "${GUEST_IP}"                > "${META_SRC}/guest_ip"
printf '%s\n' "${GUEST_CIDR}"              > "${META_SRC}/guest_cidr"
printf '%s\n' "${GATEWAY_IP}"              > "${META_SRC}/gateway"
printf '%s\n' "${TAP_INDEX}"               > "${META_SRC}/instance_id"
printf '%s\n' "${NFS_SERVER}"              > "${META_SRC}/nfs_server"
printf '%s\n' "${STAGING}"                 > "${META_SRC}/project_export"
printf '%s\n' "${HOST_UID}"                > "${META_SRC}/host_uid"
printf '%s\n' "${HOST_GID}"                > "${META_SRC}/host_gid"
# Host terminal size -> the guest serial console gets a real winsize. Without it
# the console winsize is 0x0 and the Copilot TUI (ink) lays out at width 0:
# single-column text, broken redraws, and a dead Enter key.
TERM_ROWS=24; TERM_COLS=80
if _sz=$(stty size 2>/dev/null </dev/tty); then
  TERM_ROWS=${_sz%% *}; TERM_COLS=${_sz##* }
fi
case "${TERM_ROWS}" in ''|*[!0-9]*) TERM_ROWS=24 ;; esac
case "${TERM_COLS}" in ''|*[!0-9]*) TERM_COLS=80 ;; esac
printf '%s\n' "${TERM_ROWS}"               > "${META_SRC}/term_rows"
printf '%s\n' "${TERM_COLS}"               > "${META_SRC}/term_cols"
# Host clipboard bridge (see CLIPBOARD above); the guest's xclip only targets it
# when this flag is set.
CLIP_TOOL=""
if [ -n "${CLIPBOARD}" ] && command -v python3 >/dev/null 2>&1; then
  CLIP_TOOL=$(command -v wl-copy || command -v xclip || command -v xsel || true)
  [ -n "${CLIP_TOOL}" ] || say "==> Clipboard: no wl-copy/xclip/xsel on the host — copying from the VM is disabled"
fi
[ -z "${CLIP_TOOL}" ] || printf '1\n' > "${META_SRC}/clipboard"
# Command argv, NUL-terminated (args can't contain NUL, so this is lossless even
# for newlines). Empty file => guest default command.
: > "${META_SRC}/cmd"
for arg in "$@"; do printf '%s\0' "${arg}" >> "${META_SRC}/cmd"; done
truncate -s 16M "${META_DISK}"
mkfs.ext4 -F -q -d "${META_SRC}" "${META_DISK}"
rm -rf "${META_SRC}"
truncate -s 4K "${STATUS_DISK}"

# --- Render the Firecracker config -----------------------------------------
# Firecracker writes its OWN operational logs (version banner, vCPU/IO notices, "Vmm
# is stopping", etc.) to the process stdout — the very fd the guest serial console
# uses — so they can't be redirected away with a shell `2>`. When QUIET, the
# logger is pointed at a per-run file with CLI flags at launch (see "Boot"): unlike
# a config-JSON logger, those apply before the version banner is printed.
# Escape characters that are special on the REPLACEMENT side of a sed `s|...|...|`
# command (backslash, the `&` whole-match reference, and the `|` delimiter) so a
# path or value containing any of them can't corrupt the generated JSON.
sed_rep() { printf '%s' "$1" | sed -e 's/[\\&|]/\\&/g'; }
sed -e "s|@KERNEL@|$(sed_rep "${KERNEL}")|g" \
    -e "s|@ROOTFS@|$(sed_rep "${ROOTFS}")|g" \
    -e "s|@SCRATCH_DISK@|$(sed_rep "${SCRATCH_DISK}")|g" \
    -e "s|@CONFIG_DISK@|$(sed_rep "${CONFIG_DISK}")|g" \
    -e "s|@META_DISK@|$(sed_rep "${META_DISK}")|g" \
    -e "s|@STATUS_DISK@|$(sed_rep "${STATUS_DISK}")|g" \
    -e "s|@TAP_DEV@|$(sed_rep "${TAP_DEV}")|g" \
    -e "s|@GUEST_MAC@|$(sed_rep "${GUEST_MAC}")|g" \
    -e "s|@BOOT_EXTRA@|$(sed_rep "${BOOT_EXTRA}")|g" \
    -e "s|@VCPUS@|$(sed_rep "${VCPUS}")|g" \
    -e "s|@MEM_MIB@|$(sed_rep "${MEM_MIB}")|g" \
    "${FC_TEMPLATE}" > "${VM_CONFIG}"

# --- Boot ------------------------------------------------------------------
# Run Firecracker in the background so we can record its PID (for stop.sh) and
# forward termination signals to it. In a non-interactive script there is no job
# control, so the backgrounded VMM stays in our process group and keeps the serial
# console interactive. One catch: bash redirects an async command's stdin from
# /dev/null, which would make the console unusable — so we explicitly hand it the
# real terminal stdin (fd 3).
FC_PID_FILE="${RUN_BASE}/fc-${TAP_INDEX}.pid"

say "==> Live-mounting '${WORK_REAL}' into the VM (exported only to ${GUEST_IP})"
say "==> Booting microVM (${VCPUS} vCPU, ${MEM_MIB} MiB). Exit the guest (or let the"
say "    command finish) to return — the VM reboots and Firecracker exits cleanly."
say "    If a guest ever WEDGES and the console won't respond, from ANOTHER terminal run:"
say "        ${SCRIPT_DIR}/stop.sh ${TAP_INDEX}"
exec 3<&0
# When QUIET, Firecracker's logger writes to ${FC_LOG} and its stderr to ${FC_ERR}
# (separate files: the logger doesn't open in append mode, so sharing one file could
# overwrite stderr output). Both are dumped if Firecracker exits non-zero.
# It runs in RUN_DIR because the config's vsock uds_path is relative: an absolute
# path under a deep checkout could exceed the 108-byte unix socket limit.
if [ -n "${QUIET}" ]; then
  ( cd "${RUN_DIR}" && exec "${FC_BIN}" --no-api --config-file "${VM_CONFIG}" \
    --log-path "${FC_LOG}" --level Warn ) <&3 2>"${FC_ERR}" &
else
  ( cd "${RUN_DIR}" && exec "${FC_BIN}" --no-api --config-file "${VM_CONFIG}" ) <&3 &
fi
FC_PID=$!
# Guest vsock port 1025 reaches the host as <uds_path>_1025 (port must match
# vm-init.sh). setsid: Ctrl-C must not kill an in-flight copy or the clipboard
# owner wl-copy/xclip leave behind; the bridge exits on its own once we're gone.
CLIP_PID=""
if [ -n "${CLIP_TOOL}" ]; then
  ( exec {fd}>&- 3<&-; cd "${RUN_DIR}" && exec setsid python3 "${CLIP_DIR}/clip-bridge.py" vsock.sock_1025 "$$" ) \
    </dev/null >/dev/null 2>&1 &
  CLIP_PID=$!
fi
# Forward live terminal resizes to the guest (winsize.py; port must match vm-init.sh).
# Optional: without python3 the guest just keeps the size it booted with.
WINSIZE_PID=""
if command -v python3 >/dev/null 2>&1; then
  # Drop the slot lock and console fds so it can't outlive us holding them.
  ( exec {fd}>&- 3<&-; cd "${RUN_DIR}" && exec python3 "${SCRIPT_DIR}/winsize.py" host vsock.sock 1024 "$$" ) \
    </dev/null >/dev/null 2>&1 &
  WINSIZE_PID=$!
fi
echo "${FC_PID}" > "${FC_PID_FILE}"
# Boot reached: the fc-<slot>.pid is now the authoritative "this VM exists" record,
# so the pre-boot starting marker is no longer needed.
rm -f "${STARTING_MARKER}"
# If run.sh itself is signalled (e.g. an external `kill`), tear the VMM down and
# WAIT for it to fully exit before falling through to cleanup() — otherwise we'd
# unexport NFS / merge config / delete disks while Firecracker is still running.
terminate_fc() {
  trap - INT TERM
  kill -TERM "${FC_PID}" 2>/dev/null || true
  wait "${FC_PID}" 2>/dev/null || true
  exit 130
}
trap terminate_fc INT TERM
FC_RC=0
wait "${FC_PID}" || FC_RC=$?
# Surface Firecracker's diverted log if it died abnormally (so QUIET never swallows
# a real boot/VMM failure).
if [ "${FC_RC}" -ne 0 ] && { [ -s "${FC_LOG}" ] || [ -s "${FC_ERR}" ]; }; then
  echo "Error: Firecracker exited with status ${FC_RC}. Its log:" >&2
  cat "${FC_LOG}" "${FC_ERR}" >&2 2>/dev/null || true
fi
[ "${FC_RC}" -eq 0 ] || exit "${FC_RC}"
# The VMM exited cleanly: return the guest command's status (see vm-init.sh).
GUEST_RC=$(head -c 16 "${STATUS_DISK}" | tr -d '\0' | head -n 1)
case "${GUEST_RC}" in
  [0-9]|[1-9][0-9]|1[0-9][0-9]|2[0-4][0-9]|25[0-5]) exit "${GUEST_RC}" ;;
esac
echo "Error: the guest did not report the command's exit status (crash or forced stop?)." >&2
exit 1
