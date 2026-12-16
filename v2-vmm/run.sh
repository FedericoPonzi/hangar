#!/usr/bin/env bash
# run.sh — boot an agent CLI (Copilot by default; see HARNESS) inside a Firecracker microVM.
#
#   ./run.sh                       # current dir, default `copilot --banner`
#   ./run.sh ~/my-project          # specific project dir
#   ./run.sh ~/my-project copilot suggest "..."   # custom command
#   ./run.sh ~/my-project bash     # drop into a shell in the VM
#   ./run.sh -w feat ~/my-repo     # in a git worktree of branch feat
#
# First-time auth:
#   ./run.sh ~/my-project copilot auth login --device
#
# Your project directory is LIVE-mounted into the VM over NFS: edits made by
# Copilot inside the VM appear on the host immediately (and vice-versa), exactly
# like a normal shared folder — no copy-in/out, no waiting for poweroff. Missing
# pieces (Firecracker, rootfs, per-boot network + NFS) are set up on first launch;
# `./doctor.sh` reports what's missing and `./doctor.sh --fix` sets it up ahead.
#
# The project can live ANYWHERE on your filesystem. run.sh exports ONLY that one
# folder, ONLY to this VM's IP, for the lifetime of the VM, then unexports it on
# exit. The agent's auth/config dir (see AGENT_CONFIG_DIR) is live-mounted the same
# way, so its state is saved as it's written. Nothing else is ever shared.
#
# Concurrency: run as many instances as the tap pool and the host memory budget
# (VMM_MEM_BUDGET_MIB) allow. Each gets
# its own scratch disk (over the shared read-only rootfs), tap + guest IP, and per-VM NFS export. NFS makes shared
# project access safe (it's a real shared filesystem).
#
# Root-only steps (the per-run NFS export/unexport, the per-boot setup) go through
# vmm-priv: the root-owned, passwordless copy from a one-time
# `sudo ./install-privileged.sh` if current, otherwise this repo's copy under
# `sudo` (one password prompt per launch).
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

ROOTFS="${SCRIPT_DIR}/rootfs.ext4"
KERNEL="${SCRIPT_DIR}/vmlinux"
# Prefer the local binary; fall back to a system-wide one on PATH.
FC_BIN="${SCRIPT_DIR}/firecracker"
[ -x "${FC_BIN}" ] || FC_BIN=$(command -v firecracker || echo "${SCRIPT_DIR}/firecracker")
FC_TEMPLATE="${SCRIPT_DIR}/firecracker.config.template.json"

# Network pool: every fc-tapN that setup-net.sh created is a VM slot.
TAP_PREFIX=${TAP_PREFIX:-fc-tap}
GATEWAY_IP=${GATEWAY_IP:-172.16.0.1}
GUEST_CIDR=${GUEST_CIDR:-24}
NFS_SERVER=${NFS_SERVER:-${GATEWAY_IP}}   # host bridge IP serves NFS
VCPUS=${VCPUS:-6}
MEM_MIB=${MEM_MIB:-8192}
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
case "${CONFIG_READONLY:-}" in
  0|false|no|off|"") ;;
  *) echo "run.sh: CONFIG_READONLY is no longer supported (the config dir is live-mounted); ignoring it." >&2 ;;
esac
CLIPBOARD=${CLIPBOARD-1}
case "${CLIPBOARD}" in 0|false|no|off|"") CLIPBOARD="" ;; *) CLIPBOARD=1 ;; esac
AUTO_TEARDOWN=${AUTO_TEARDOWN-}
case "${AUTO_TEARDOWN}" in 1|true|yes|on) AUTO_TEARDOWN=1 ;; *) AUTO_TEARDOWN="" ;; esac
# VMM_TIMING (default OFF; set VMM_TIMING=1) -> on exit, print to stderr how long each
#   launch phase took, host and guest (guest times are kernel uptime added to the
#   Firecracker start, marked "~").
VMM_TIMING=${VMM_TIMING-}
case "${VMM_TIMING}" in 1|true|yes|on) VMM_TIMING=1 ;; *) VMM_TIMING="" ;; esac
now_us() {
  if [ -n "${EPOCHREALTIME:-}" ]; then echo "${EPOCHREALTIME/[.,]/}"
  else echo $(( $(date +%s%N) / 1000 )); fi
}
TIMING_T0=$(now_us)
TIMING_LOG=""
# tmark PHASE [USEC_SINCE_START] [guest]
tmark() {
  [ -n "${VMM_TIMING}" ] || return 0
  TIMING_LOG+="${2:-$(( $(now_us) - TIMING_T0 ))} ${3:-host} $1"$'\n'
}
# Guest marks are "phase uptime" lines read back from the status drive; the guest is
# untrusted, so anything but a short name and a plain decimal is dropped.
tmark_guest() {
  local phase up int frac
  [ -n "${FC_START_US:-}" ] || return 0
  while read -r phase up; do
    [[ "${phase}" =~ ^[a-z][a-z0-9-]{0,31}$ && "${up}" =~ ^([0-9]{1,6})(\.([0-9]{1,6}))?$ ]] || continue
    int=${BASH_REMATCH[1]}; frac=${BASH_REMATCH[3]}000000
    tmark "${phase}" $(( FC_START_US + 10#${int} * 1000000 + 10#${frac:0:6} )) guest
  done
}
timing_report() {
  [ -n "${VMM_TIMING}" ] && [ -n "${TIMING_LOG}" ] || return 0
  local us who phase mark
  while read -r us who phase; do
    mark=""; [ "${who}" = guest ] && mark="~"
    printf '[timing] %-5s %s%d.%03ds %s\n' "${who}" "${mark}" $(( us / 1000000 )) $(( us % 1000000 / 1000 )) "${phase}"
  done <<< "${TIMING_LOG%$'\n'}" >&2
}
tmark start
if [ -n "${QUIET}" ]; then BOOT_EXTRA="quiet loglevel=0 "; else BOOT_EXTRA=""; fi

# Which agent CLI to run (see common/harness.sh); all are baked into the rootfs.
HARNESS=${HARNESS:-copilot}
# shellcheck source=../common/harness.sh
source "${SCRIPT_DIR}/../common/harness.sh"
source "${SCRIPT_DIR}/stamps.sh"
if ! harness_load "${HARNESS}" /home/appuser; then
  echo "Error: unknown HARNESS '${HARNESS}' (supported: ${HARNESSES})" >&2
  exit 1
fi

# Persistent agent auth/state — a plain host DIRECTORY per harness (inspectable,
# shared by all instances), live-mounted into the VM over NFS like the project.
if [ "${HARNESS}" = copilot ]; then
  CONFIG_DIR=${AGENT_CONFIG_DIR:-${HOST_COPILOT_HOME:-"${HOME}/dev/copilot_config"}}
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

BRANCH=""
if [ "${1:-}" = -w ]; then
  [ "$#" -ge 2 ] || { echo "Error: -w needs a branch name." >&2; exit 1; }
  BRANCH=$2
  shift 2
fi
HOST_WORKDIR=${1:-$(pwd)}
shift 1 2>/dev/null || true
HOST_WORKDIR=$(cd "${HOST_WORKDIR}" && pwd)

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
case "${MEM_MIB}" in
  ''|*[!0-9]*) MEM_MIB=0 ;;
  *) MEM_MIB=$(( 10#${MEM_MIB} )) ;;
esac
[ "${MEM_MIB}" -gt 0 ] || die "MEM_MIB must be a positive number of MiB."
# Host memory budget shared by ALL running VMs. A guest never hands RAM back to the
# host while it runs, so the sum of every live VM's MEM_MIB is what the host may be
# asked for; past that the desktop starves. Default: MemTotal minus the larger of
# 4 GiB or a quarter of it.
if [ -z "${VMM_MEM_BUDGET_MIB:-}" ]; then
  HOST_MEM_MIB=$(awk '/^MemTotal:/ { print int($2 / 1024) }' /proc/meminfo 2>/dev/null || true)
  case "${HOST_MEM_MIB}" in
    ''|*[!0-9]*) die "cannot read MemTotal from /proc/meminfo; set VMM_MEM_BUDGET_MIB." ;;
  esac
  HOST_MEM_RESERVE=$(( HOST_MEM_MIB / 4 ))
  [ "${HOST_MEM_RESERVE}" -ge 4096 ] || HOST_MEM_RESERVE=4096
  VMM_MEM_BUDGET_MIB=$(( HOST_MEM_MIB - HOST_MEM_RESERVE ))
fi
case "${VMM_MEM_BUDGET_MIB}" in
  ''|*[!0-9]*) die "VMM_MEM_BUDGET_MIB must be a number of MiB." ;;
  *) VMM_MEM_BUDGET_MIB=$(( 10#${VMM_MEM_BUDGET_MIB} )) ;;
esac
# VMM_CGROUP (default ON; set VMM_CGROUP=0 to opt out) -> run each Firecracker in a
# systemd user scope under one slice capped at the budget (see "Boot").
VMM_CGROUP=${VMM_CGROUP-1}
case "${VMM_CGROUP}" in 0|false|no|off|"") VMM_CGROUP="" ;; *) VMM_CGROUP=1 ;; esac

# Root-only steps (per-boot setup, per-run NFS export) go through the root-owned
# helper from install-privileged.sh when it's installed, current and allowed by
# sudoers: no password prompt. Otherwise fall back to plain sudo.
PRIV_DIR=${VMM_PRIV_DIR:-/usr/local/libexec/copilot-wrapper-v2}
PRIV_HELPER="${PRIV_DIR}/vmm-priv"
# MUST match install-privileged.sh's VERSION.
PRIV=""
if [ -x "${PRIV_HELPER}" ] && [ "$(cat "${PRIV_DIR}/VERSION" 2>/dev/null)" = "$(priv_stamp "${SCRIPT_DIR}" 2>/dev/null)" ] \
    && sudo -n -l "${PRIV_HELPER}" >/dev/null 2>&1; then
  PRIV=1
fi
priv_hint() {
  if [ -e "${PRIV_HELPER}" ]; then
    echo "run.sh: the passwordless helper is outdated or not allowed for you; re-run: sudo ./install-privileged.sh" >&2
  else
    echo "run.sh: tip: run 'sudo ./install-privileged.sh' once to never be asked for sudo here again." >&2
  fi
}
# Without it, the same steps run from the repo copy of vmm-priv under plain sudo.
if [ -n "${PRIV}" ]; then HELPER=${PRIV_HELPER}; else HELPER="${SCRIPT_DIR}/vmm-priv"; fi
run_setup() {
  if [ -n "${PRIV}" ]; then sudo -n "${HELPER}" "$@"; else sudo "${HELPER}" "$@"; fi
}

# --- Single-command setup: auto-provision anything that's missing ----------
# Goal: `./run.sh .` Just Works from a fresh checkout. Each step below is skipped
# when its output already exists, so steady-state runs are instant. To update a
# component, delete its output (or run its script directly); set NO_AUTO_SETUP=1
# to manage everything yourself.
#
# Stamp of the guest-baked sources; used both here (rebuild-if-stale) and as a
# hard precondition further down.
source_stamp() { rootfs_stamp "${SCRIPT_DIR}" 2>/dev/null; }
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
    echo "==> rootfs.ext4 is stale (guest build inputs changed) — rebuilding (./build.sh)"
    "${SCRIPT_DIR}/build.sh" || die "build.sh failed."
  fi
  # 3. Host networking: bridge + tap pool (gone after each host reboot).
  if ! ip link show "${TAP_PREFIX}0" >/dev/null 2>&1 || [ ! -f "${STAGING_ROOT}/lan-block-v2" ]; then
    say "==> Host network not set up — running setup-net.sh (sudo)"
    if [ -n "${QUIET}" ]; then
      run_setup setup-net ${TAP_POOL_SIZE:+"${TAP_POOL_SIZE}"} >/dev/null || die "setup-net.sh failed (re-run without QUIET to see details)."
    else
      run_setup setup-net ${TAP_POOL_SIZE:+"${TAP_POOL_SIZE}"} || die "setup-net.sh failed."
    fi
  fi
  # 4. NFS server (per host boot). Must come AFTER networking (its firewall rule
  #    references the VM subnet created by setup-net.sh).
  if [ ! -f "${NFS_READY_MARKER}" ]; then
    say "==> NFS server not ready — running setup-nfs.sh (sudo)"
    if [ -n "${QUIET}" ]; then
      run_setup setup-nfs >/dev/null || die "setup-nfs.sh failed (re-run without QUIET to see details)."
    else
      run_setup setup-nfs || die "setup-nfs.sh failed."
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
  tmark provisioned
fi

# --- Preconditions ---------------------------------------------------------
[ -f "${ROOTFS}" ]   || die "rootfs not found (${ROOTFS}). Run ./build.sh first."
# Refuse to boot a stale rootfs. build.sh stamps rootfs.ext4 with a hash of the
# guest build inputs. Auto-setup normally rebuilds it; this guards NO_AUTO_SETUP.
ROOTFS_STAMP_FILE="${ROOTFS}.buildinfo"
if [ ! -f "${ROOTFS_STAMP_FILE}" ]; then
  die "rootfs.ext4 has no build stamp — it was built by an older build.sh. Rebuild it: ./build.sh"
elif [ "$(cat "${ROOTFS_STAMP_FILE}" 2>/dev/null)" != "${EXPECTED_STAMP}" ]; then
  die "rootfs.ext4 is STALE: guest build inputs changed since it was built. Rebuild it: ./build.sh"
fi
[ -f "${KERNEL}" ]   || die "kernel not found (${KERNEL}). Run ./install-firecracker.sh."
[ -x "${FC_BIN}" ]   || die "firecracker binary not found (${FC_BIN}). Run ./install-firecracker.sh."
[ -e /dev/kvm ]      || die "/dev/kvm not found. Firecracker requires KVM (see README)."
if [ ! -r /dev/kvm ] || [ ! -w /dev/kvm ]; then
  die "/dev/kvm is not accessible. Add yourself: sudo usermod -aG kvm \$USER"
fi
command -v mkfs.ext4 >/dev/null || die "mkfs.ext4 (e2fsprogs) is required."
command -v flock     >/dev/null || die "flock (util-linux) is required."
command -v realpath  >/dev/null || die "realpath (coreutils) is required."
command -v sudo      >/dev/null || die "sudo is required (used to export your project over NFS)."
[ -f "${NFS_READY_MARKER}" ] || die "NFS server not ready. Run once per boot: sudo ./setup-nfs.sh"
[ -f "${STAGING_ROOT}/lan-block-v2" ] || die "LAN blocking is not set up. Run ./doctor.sh --fix before launching a VM."

# --- Resolve the project path (it may live anywhere) -----------------------
WORK_REAL=$(realpath "${HOST_WORKDIR}")
[ -d "${WORK_REAL}" ] || die "project '${WORK_REAL}' is not a directory."
# The VM mounts as root, which NFS root_squash maps to YOU (anonuid). So your
# user must be able to read+traverse the project directory itself.
if [ ! -r "${WORK_REAL}" ] || [ ! -x "${WORK_REAL}" ]; then
  die "project '${WORK_REAL}' must be readable and traversable by your user ($(id -un)).
       NFS squashes the VM's root to your UID/GID, so it can't enter a dir you can't."
fi
# shellcheck source=../common/project.sh
source "${SCRIPT_DIR}/../common/project.sh"
project_setup "${WORK_REAL}" "${BRANCH}" || exit 1
WORK_REAL=${PROJECT_MOUNT}
mkdir -p "${CONFIG_DIR}" || die "cannot create the ${HARNESS} config dir '${CONFIG_DIR}'."
CONFIG_REAL=$(realpath "${CONFIG_DIR}")
HOST_UID=$(id -u)
HOST_GID=$(id -g)

# --- Claim a free network slot (tap + guest IP) from the pool --------------
# Each slot is guarded by a lock file; the lock is held (via an open fd) for the
# whole VM lifetime and auto-released when this process exits.
TAP_INDEX=""
SLOTS=0
while [ "${SLOTS}" -lt 200 ] && ip link show "${TAP_PREFIX}${SLOTS}" >/dev/null 2>&1; do
  exec {fd}>"${LOCK_DIR}/${TAP_PREFIX}${SLOTS}.lock"
  if flock -n "${fd}"; then
    TAP_INDEX="${SLOTS}"
    break
  fi
  exec {fd}>&-
  SLOTS=$(( SLOTS + 1 ))
done
[ "${SLOTS}" -gt 0 ] || [ -n "${TAP_INDEX}" ] \
  || die "the VM network is not set up (no ${TAP_PREFIX}0). Run: ${SCRIPT_DIR}/doctor.sh --fix"
[ -n "${TAP_INDEX}" ] || die "all ${SLOTS} VM slots are busy. Wait for one to free up, or allow more VMs at once
       (each uses ${MEM_MIB} MiB of RAM): TAP_POOL_SIZE=$(( SLOTS * 2 )) ${SCRIPT_DIR}/doctor.sh --fix"

# --- Reserve this VM's RAM against the shared host budget -------------------
# Each VM records its MEM_MIB next to its slot lock. A reservation counts only while
# that slot lock is held (by run.sh, or by the Firecracker that inherits it), so
# crashed runs never leak budget. Checked before any sudo prompt or export.
MEM_RESERVATION="${LOCK_DIR}/${TAP_PREFIX}${TAP_INDEX}.mem"
rm -f "${MEM_RESERVATION}"
mem_reserve() {
  local budget_fd lock_fd f mib used=0
  exec {budget_fd}>"${LOCK_DIR}/mem-budget.lock"
  flock "${budget_fd}"
  for f in "${LOCK_DIR}/${TAP_PREFIX}"*.mem; do
    [ -e "${f}" ] && [ "${f}" != "${MEM_RESERVATION}" ] || continue
    exec {lock_fd}>"${f%.mem}.lock"
    if flock -n "${lock_fd}"; then
      rm -f "${f}"
      exec {lock_fd}>&-
      continue
    fi
    exec {lock_fd}>&-
    mib=$(cat "${f}" 2>/dev/null || true)
    case "${mib}" in ''|*[!0-9]*) continue ;; esac
    used=$(( used + 10#${mib} ))
  done
  if [ $(( used + MEM_MIB )) -gt "${VMM_MEM_BUDGET_MIB}" ]; then
    die "not enough host memory for another VM: ${used} MiB already reserved by running VMs
       + ${MEM_MIB} MiB for this one exceeds VMM_MEM_BUDGET_MIB=${VMM_MEM_BUDGET_MIB} MiB.
       Stop a VM, launch with a smaller MEM_MIB, or raise VMM_MEM_BUDGET_MIB."
  fi
  echo "${MEM_MIB}" > "${MEM_RESERVATION}"
  exec {budget_fd}>&-
}
mem_reserve

TAP_DEV="${TAP_PREFIX}${TAP_INDEX}"
GUEST_IP="172.16.0.$(( 10 + TAP_INDEX ))"
GUEST_MAC=$(printf 'AA:FC:00:00:00:%02x' "$(( TAP_INDEX + 1 ))")

# --- Export ONLY this project + the agent config, ONLY to this VM, over NFS --
# vmm-priv bind-mounts both under a root-owned, slot-keyed staging dir (so the
# guest never learns your real host paths) and exports them to just this VM's IP,
# squashing every guest user to you. Claiming a slot first clears any export a
# crashed run left behind.

# Without the installed helper: prime sudo once (prompts up front, before the VM
# takes over the console), then keep the credential fresh so the exit-time
# unexport never blocks on a password. The keepalive watches THIS process and
# self-terminates if run.sh is killed (e.g. SIGKILL skips the trap), so the
# passwordless-sudo window can't outlive the run by more than one refresh interval.
if [ -z "${PRIV}" ]; then
  say "==> Authorizing the per-project NFS export (sudo)"
  priv_hint
  sudo -v || die "sudo authorization failed; cannot export your project over NFS."
  MAIN_PID=$$
  ( while kill -0 "${MAIN_PID}" 2>/dev/null; do sleep 50; sudo -n -v 2>/dev/null || exit 0; done ) &
  SUDO_KEEPALIVE_PID=$!
fi

nfs_unexport() {
  sudo -n "${HELPER}" unexport "${TAP_INDEX}" >/dev/null 2>&1 || true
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
      sudo -n "${HELPER}" teardown >/dev/null 2>&1 || true
    fi
  )
}
EXPORTS=$(sudo -n "${HELPER}" export "${TAP_INDEX}" "${WORK_REAL}" "${CONFIG_REAL}") \
  && { read -r STAGING; read -r CONFIG_STAGING; } <<< "${EXPORTS}" \
  && [ -n "${STAGING}" ] && [ -n "${CONFIG_STAGING}" ] \
  || { [ -n "${SUDO_KEEPALIVE_PID:-}" ] && kill "${SUDO_KEEPALIVE_PID}" 2>/dev/null || true; nfs_unexport
       die "failed to export the project and ${HARNESS} config over NFS (is the NFS server running? try: sudo ./setup-nfs.sh)"; }
tmark exported

# From here on, ANY exit must tear the export/bind down and stop the keepalive.
cleanup() {
  [ -n "${CLEANED_UP:-}" ] && return 0
  CLEANED_UP=1
  local project_pid=""
  if [ -n "${HOST_STTY:-}" ]; then
    stty "${HOST_STTY}" <&3 || echo "Warning: could not restore host terminal settings." >&2
  fi
  trap 'pdb_cancel 130' INT
  trap 'pdb_cancel 143' TERM
  nfs_unexport
  tmark unexported
  # Remove our own pid + starting markers BEFORE the idle check so we don't count
  # ourselves as a still-running/launching VM. Then, if we were the last VM, tear
  # down NFS + networking (while the sudo keepalive is still alive so sudo -n works).
  [ -n "${FC_PID_FILE:-}" ] && rm -f "${FC_PID_FILE}"
  [ -n "${STARTING_MARKER:-}" ] && rm -f "${STARTING_MARKER}"
  infra_teardown_if_idle
  [ -n "${SUDO_KEEPALIVE_PID:-}" ] && kill "${SUDO_KEEPALIVE_PID}" 2>/dev/null || true
  if [ -n "${WINSIZE_PID:-}" ]; then
    kill "${WINSIZE_PID}" 2>/dev/null || true
    wait "${WINSIZE_PID}" 2>/dev/null || true
  fi
  if [ -n "${CLIP_PID:-}" ]; then
    kill "${CLIP_PID}" 2>/dev/null || true
    wait "${CLIP_PID}" 2>/dev/null || true
  fi
  tmark helpers-stopped
  git_guard_wait || echo "Warning: the .git snapshot did not finish successfully." >&2
  # Only once the VM is gone: it could still be changing the repo.
  if [ -z "${FC_PID:-}" ] || ! kill -0 "${FC_PID}" 2>/dev/null; then
    project_finish &
    project_pid=$!
  elif [ -n "${GIT_GUARD_STATE}" ]; then
    echo "Warning: the VM is still running; .git changes in ${WORK_REAL} were not checked." >&2
    rm -rf "${GIT_GUARD_STATE}"
  fi
  pdb_finish
  tmark history-saved
  if [ -n "${project_pid}" ]; then
    while kill -0 "${project_pid}" 2>/dev/null; do
      wait "${project_pid}" || true
    done
    wait "${project_pid}" || echo "Warning: project cleanup did not finish successfully." >&2
    GIT_GUARD_STATE=""
  fi
  tmark project-finished
  rm -rf "${RUN_DIR}"
  tmark cleaned-up
  timing_report
  if [ -n "${PDB_CANCEL_RC:-}" ]; then
    exit "${PDB_CANCEL_RC}"
  fi
}
trap cleanup EXIT

# --- Private copies of the agent's SQLite databases --------------------------
# WAL SQLite coordinates writers through shared memory, which separate VM kernels
# don't share over NFS: two VMs (or a VM and the host) writing one database get I/O
# errors and corrupt it. So this VM gets its own snapshot of each database (vm-init
# bind-mounts it over the real path) and session-db.py merges it back on exit, on
# the host where locking works. A launch first merges copies left by dead runs
# (owner.lock is free once their launcher AND Firecracker are gone).
PDB_ROOT="${CONFIG_REAL}/.copilot-wrapper-v2"
PDB_DIR=""
PDB_READY=""
PDB_PID=""
PDB_CANCEL_RC=""
pdb_report() {
  ( trap '' PIPE; printf '%s\n' "$*" >&2 ) || true
}
pdb_cancel() {
  if [ -z "${PDB_CANCEL_RC}" ]; then
    PDB_CANCEL_RC=$1
    pdb_report "==> Cancelling session history operation; unmerged copies will be kept."
  fi
  [ -z "${GIT_GUARD_PID}" ] || kill -TERM "${GIT_GUARD_PID}" 2>/dev/null || true
  [ -z "${PDB_PID}" ] || kill -TERM "${PDB_PID}" 2>/dev/null || true
}
pdb_task() {
  local rc=0
  [ -z "${PDB_CANCEL_RC}" ] || return "${PDB_CANCEL_RC}"
  "$@" &
  PDB_PID=$!
  if [ -n "${PDB_CANCEL_RC}" ]; then
    kill -TERM "${PDB_PID}" 2>/dev/null || true
  fi
  wait "${PDB_PID}" || rc=$?
  if [ -n "${PDB_CANCEL_RC}" ]; then
    # wait is interrupted by the trap; reap the child before releasing its owner lock.
    while kill -0 "${PDB_PID}" 2>/dev/null; do
      wait "${PDB_PID}" || true
    done
    wait "${PDB_PID}" && rc=0 || rc=$?
  fi
  PDB_PID=""
  return "${rc}"
}
trap 'pdb_cancel 130' INT
trap 'pdb_cancel 143' TERM
pdb_merge_dir() {
  local d=$1 db rc=0
  for db in "${HARNESS_SQLITE[@]}"; do
    [ -e "${d}/${db}" ] || continue
    # Drop each merged copy so a retry never adds its rows twice.
    if pdb_task python3 "${SCRIPT_DIR}/session-db.py" merge "${CONFIG_REAL}/${db}" "${d}/${db}"; then
      rm -f "${d}/${db}" "${d}/${db}-wal" "${d}/${db}-shm" "${d}/${db}.base.json"
    else
      rc=1
    fi
    [ -z "${PDB_CANCEL_RC}" ] || return "${PDB_CANCEL_RC}"
  done
  return "${rc}"
}
pdb_recover() {
  local d recovery_fd rc
  for d in "${PDB_ROOT}"/run.*; do
    [ -d "${d}" ] || continue
    exec {recovery_fd}>"${d}/owner.lock"
    if ! flock -n "${recovery_fd}"; then
      exec {recovery_fd}>&-
      continue
    fi
    pdb_report "==> Recovering session history from ${d}"
    rc=0
    pdb_merge_dir "${d}" || rc=$?
    if [ "${rc}" -eq 0 ]; then
      rm -rf "${d}"
    else
      pdb_report "Warning: could not merge ${d} (from an earlier run) into ${CONFIG_REAL}; kept for the next launch."
    fi
    exec {recovery_fd}>&-
    [ -z "${PDB_CANCEL_RC}" ] || return "${PDB_CANCEL_RC}"
  done
}
pdb_finish() {
  [ -n "${PDB_DIR}" ] || return 0
  if [ -n "${FC_PID:-}" ] && kill -0 "${FC_PID}" 2>/dev/null; then
    pdb_report "Warning: the VM is still running; its ${HARNESS} database copy is kept in ${PDB_DIR} and merged by a later launch."
    return 0
  fi
  if [ -n "${PDB_CANCEL_RC}" ] && [ -n "${PDB_READY}" ]; then
    pdb_report "Warning: this VM's ${HARNESS} session history was kept in ${PDB_DIR}; the next launch retries the merge."
    return 0
  fi
  [ -z "${PDB_READY}" ] || pdb_report "==> Saving ${HARNESS} session history"
  if [ -z "${PDB_READY}" ] || pdb_merge_dir "${PDB_DIR}"; then
    local finish_fd
    exec {finish_fd}>"${PDB_ROOT}/lock"
    if pdb_task flock "${finish_fd}"; then
      rm -rf "${PDB_DIR}"
    else
      pdb_report "Warning: session history directory ${PDB_DIR} was kept for cleanup on the next launch."
    fi
    exec {finish_fd}>&-
  else
    pdb_report "Warning: this VM's ${HARNESS} session history was kept in ${PDB_DIR}; the next launch retries the merge."
  fi
}
tmark git-guard-start
git_guard_start "${WORK_REAL}" async
if [ -n "${PDB_CANCEL_RC}" ]; then
  pdb_cancel "${PDB_CANCEL_RC}"
  exit "${PDB_CANCEL_RC}"
fi
if [ "${#HARNESS_SQLITE[@]}" -gt 0 ]; then
  command -v python3 >/dev/null 2>&1 \
    || die "python3 is required: it keeps ${HARNESS}'s session database safe when VMs run in parallel."
  mkdir -p "${PDB_ROOT}" && chmod 700 "${PDB_ROOT}" || die "cannot create '${PDB_ROOT}'."
  # The root lock orders creating a run dir (and taking its owner.lock) before any
  # recovery can look at it.
  exec {PDB_ROOT_FD}>"${PDB_ROOT}/lock"
  pdb_report "==> Waiting for session history recovery lock"
  pdb_task flock "${PDB_ROOT_FD}" || exit "${PDB_CANCEL_RC:-1}"
  tmark history-lock
  pdb_recover || exit "${PDB_CANCEL_RC:-1}"
  tmark history-recovered
  [ -z "${PDB_CANCEL_RC}" ] || exit "${PDB_CANCEL_RC}"
  PDB_DIR=$(mktemp -d "${PDB_ROOT}/run.XXXXXX") || die "cannot create a run dir in '${PDB_ROOT}'."
  # Held for the whole run, and inherited by Firecracker on purpose.
  exec {PDB_FD}>"${PDB_DIR}/owner.lock"
  flock -n "${PDB_FD}"
  exec {PDB_ROOT_FD}>&-
  for db in "${HARNESS_SQLITE[@]}"; do
    if ! pdb_task python3 "${SCRIPT_DIR}/session-db.py" snapshot "${CONFIG_REAL}/${db}" "${PDB_DIR}/${db}"; then
      [ -z "${PDB_CANCEL_RC}" ] || exit "${PDB_CANCEL_RC}"
      die "cannot copy '${CONFIG_REAL}/${db}' for this VM. If it is corrupt, close every ${HARNESS} session, move it aside and rebuild it (see the v2-vmm README)."
    fi
    [ -z "${PDB_CANCEL_RC}" ] || exit "${PDB_CANCEL_RC}"
  done
  PDB_READY=1
  tmark history-copied
fi

# --- Per-instance scratch disk ---------------------------------------------
# Every VM boots the SHARED rootfs.ext4 read-only (no per-run copy) and vm-init.sh
# overlays it with this fresh, sparse, journal-less scratch disk, so guest writes
# (apt installs, /tmp, ...) never touch the shared image and vanish on exit.
# A rebuild renames a new rootfs.ext4 into place; running VMs keep the old inode.
say "==> Preparing instance scratch disk (slot ${TAP_INDEX}, ${GUEST_IP})"
truncate -s "${SCRATCH_MB}M" "${SCRATCH_DISK}"
mkfs.ext4 -F -q -O ^has_journal "${SCRATCH_DISK}"

# --- Metadata disk: project name + network + NFS + command -----------------
# Each value is a raw file (read with `cat` in the guest, never sourced).
META_SRC=$(mktemp -d "${RUN_DIR}/meta-src.XXXXXX")
printf '%s\n' "${WORK_REAL}"               > "${META_SRC}/project_path"
printf '%s\n' "${AGENT_CWD}"               > "${META_SRC}/workdir"
printf '%s\n' "${HARNESS}"                 > "${META_SRC}/harness"
printf '%s\n' "${COPILOT_DNS}"             > "${META_SRC}/dns"
printf '%s\n' "${TERM:-xterm-256color}"    > "${META_SRC}/term"
printf '%s\n' "${GUEST_IP}"                > "${META_SRC}/guest_ip"
printf '%s\n' "${GUEST_CIDR}"              > "${META_SRC}/guest_cidr"
printf '%s\n' "${GATEWAY_IP}"              > "${META_SRC}/gateway"
printf '%s\n' "${TAP_INDEX}"               > "${META_SRC}/instance_id"
printf '%s\n' "${NFS_SERVER}"              > "${META_SRC}/nfs_server"
printf '%s\n' "${STAGING}"                 > "${META_SRC}/project_export"
printf '%s\n' "${CONFIG_STAGING}"          > "${META_SRC}/config_export"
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
[ -z "${VMM_TIMING}" ] || printf '1\n' > "${META_SRC}/timing"
[ -z "${PDB_DIR}" ] || printf '%s\n' "${PDB_DIR#"${CONFIG_REAL}/"}" > "${META_SRC}/private_dir"
# Command argv, NUL-terminated (args can't contain NUL, so this is lossless even
# for newlines). Empty file => guest default command.
: > "${META_SRC}/cmd"
for arg in "$@"; do printf '%s\0' "${arg}" >> "${META_SRC}/cmd"; done
truncate -s 16M "${META_DISK}"
mkfs.ext4 -F -q -d "${META_SRC}" "${META_DISK}"
rm -rf "${META_SRC}"
truncate -s 4K "${STATUS_DISK}"
tmark disks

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

# Every Firecracker runs in its own transient scope under one user slice capped just
# above the budget (headroom for VMM overhead and disk-image page cache). If the VMs
# outgrow it, the kernel reclaims and, past MemoryMax, OOM-kills inside the slice
# instead of starving the desktop. `systemd-run --scope` execs the command, so FC_PID
# stays Firecracker's own PID. The slice name has no '-' (that would nest it).
VMM_SLICE=copilot_wrapper_v2.slice
FC_SCOPE=()
fc_cgroup_setup() {
  local uid
  uid=$(id -u)
  command -v systemd-run >/dev/null 2>&1 && command -v systemctl >/dev/null 2>&1 || return 1
  # Without a delegated memory controller the limits would silently do nothing.
  grep -qw memory "/sys/fs/cgroup/user.slice/user-${uid}.slice/user@${uid}.service/cgroup.controllers" \
    2>/dev/null || return 1
  systemctl --user set-property --runtime "${VMM_SLICE}" \
    "MemoryHigh=$(( VMM_MEM_BUDGET_MIB + 512 ))M" "MemoryMax=$(( VMM_MEM_BUDGET_MIB + 1024 ))M" \
    >/dev/null 2>&1 || return 1
  FC_SCOPE=(systemd-run --user --scope --quiet --collect --slice="${VMM_SLICE}"
            --unit="copilot-wrapper-v2-slot${TAP_INDEX}-$$" --)
}
if [ -n "${VMM_CGROUP}" ] && ! fc_cgroup_setup; then
  echo "Warning: could not run Firecracker in the ${VMM_SLICE} systemd user slice; VM memory is not capped (VMM_CGROUP=0 silences this)." >&2
fi

say "==> Live-mounting '${WORK_REAL}' into the VM (exported only to ${GUEST_IP})"
say "==> Booting microVM (${VCPUS} vCPU, ${MEM_MIB} MiB). Exit the guest (or let the"
say "    command finish) to return — the VM reboots and Firecracker exits cleanly."
say "    If a guest ever WEDGES and the console won't respond, from ANOTHER terminal run:"
say "        ${SCRIPT_DIR}/stop.sh ${TAP_INDEX}"
git_guard_wait
tmark git-guard-ready
[ -z "${PDB_CANCEL_RC}" ] || exit "${PDB_CANCEL_RC}"
trap - INT TERM
exec 3<&0
# Firecracker's raw mode leaves IXON enabled, consuming Ctrl-Q/Ctrl-S on the host.
if [ -t 3 ]; then
  HOST_STTY=$(stty -g <&3) || die "could not read host terminal settings"
  stty -ixon <&3 || die "could not disable host terminal flow control"
fi
# When QUIET, Firecracker's logger writes to ${FC_LOG} and its stderr to ${FC_ERR}
# (separate files: the logger doesn't open in append mode, so sharing one file could
# overwrite stderr output). Both are dumped if Firecracker exits non-zero.
# It runs in RUN_DIR because the config's vsock uds_path is relative: an absolute
# path under a deep checkout could exceed the 108-byte unix socket limit.
if [ -n "${QUIET}" ]; then
  ( cd "${RUN_DIR}" && exec "${FC_SCOPE[@]}" "${FC_BIN}" --no-api --config-file "${VM_CONFIG}" \
    --log-path "${FC_LOG}" --level Warn ) <&3 2>"${FC_ERR}" &
else
  ( cd "${RUN_DIR}" && exec "${FC_SCOPE[@]}" "${FC_BIN}" --no-api --config-file "${VM_CONFIG}" ) <&3 &
fi
FC_PID=$!
FC_START_US=$(( $(now_us) - TIMING_T0 ))
tmark firecracker "${FC_START_US}"
# Guest vsock port 1025 reaches the host as <uds_path>_1025 (port must match
# vm-init.sh). setsid: Ctrl-C must not kill an in-flight copy or the clipboard
# owner wl-copy/xclip leave behind; the bridge exits on its own once we're gone.
CLIP_PID=""
if [ -n "${CLIP_TOOL}" ]; then
  ( exec {fd}>&- 3<&-; [ -z "${PDB_FD:-}" ] || exec {PDB_FD}>&-; cd "${RUN_DIR}" && exec setsid python3 "${CLIP_DIR}/clip-bridge.py" vsock.sock_1025 "$$" ) \
    </dev/null >/dev/null 2>&1 &
  CLIP_PID=$!
fi
# Forward live terminal resizes to the guest (winsize.py; port must match vm-init.sh).
# Optional: without python3 the guest just keeps the size it booted with.
WINSIZE_PID=""
if command -v python3 >/dev/null 2>&1; then
  # Drop the slot lock and console fds so it can't outlive us holding them.
  ( exec {fd}>&- 3<&-; [ -z "${PDB_FD:-}" ] || exec {PDB_FD}>&-; cd "${RUN_DIR}" && exec python3 "${SCRIPT_DIR}/winsize.py" host vsock.sock 1024 "$$" ) \
    </dev/null >/dev/null 2>&1 &
  WINSIZE_PID=$!
fi
echo "${FC_PID}" > "${FC_PID_FILE}"
# Boot reached: the fc-<slot>.pid is now the authoritative "this VM exists" record,
# so the pre-boot starting marker is no longer needed.
rm -f "${STARTING_MARKER}"
# If run.sh itself is signalled (e.g. an external `kill`), tear the VMM down and
# WAIT for it to fully exit before falling through to cleanup() — otherwise we'd
# unexport NFS / delete disks while Firecracker is still running.
terminate_fc() {
  trap - INT TERM
  kill -TERM "${FC_PID}" 2>/dev/null || true
  wait "${FC_PID}" 2>/dev/null || true
  exit 130
}
trap terminate_fc INT TERM
FC_RC=0
wait "${FC_PID}" || FC_RC=$?
if [ -n "${VMM_TIMING}" ]; then
  FC_EXIT_US=$(( $(now_us) - TIMING_T0 ))
  # Sector 0 holds the exit status; vm-init.sh writes its marks from byte 512.
  tmark_guest < <(dd if="${STATUS_DISK}" bs=512 skip=1 status=none 2>/dev/null | tr -d '\0')
  tmark exited "${FC_EXIT_US}"
fi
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
