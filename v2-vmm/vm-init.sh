#!/bin/bash
# vm-init — PID1 inside the Firecracker microVM.
#
# Responsibilities:
#   0. Make the root writable: overlay the shared read-only rootfs (vda) with the
#      per-run scratch disk (vdd), pivot into the overlay and re-exec there.
#   1. Mount the kernel virtual filesystems (proc/sys/dev/pts).
#   2. Mount the per-run metadata disk and read project name + network + command.
#   3. Bring up networking (static IP + default route + DNS).
#   4. LIVE-mount the host project and the agent's config dir (e.g.
#      /home/appuser/.copilot) over NFSv4 — real shared filesystems, not copies.
#   5. Hand the serial console to the requested command running as `appuser`
#      with a real controlling terminal (so the agent's TUI is interactive).
#   6. Record the exit status, sync, unmount, and reset the VM (Firecracker exits).
#
# Network values here MUST match setup-net.sh; NFS server is the host gateway.
set +e

# PID1 is exec'd by the kernel with NO PATH in its environment; bash then falls
# back to a minimal default ("/bin:/usr/bin") that EXCLUDES /usr/sbin and /sbin.
# gosu (/usr/sbin/gosu), usermod/groupmod (/usr/sbin) and mount.nfs (/sbin) all
# live there, so without this `setsid -c gosu ...` fails with
# "failed to execute gosu: No such file or directory". Export a full PATH.
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin${PATH:+:${PATH}}"

GUEST_IP="172.16.0.2"
GUEST_CIDR="24"
GATEWAY_IP="172.16.0.1"
DEFAULT_DNS="8.8.8.8"
CONSOLE="/dev/ttyS0"

log() { echo "[vm-init] $*" >"${CONSOLE}" 2>/dev/null || echo "[vm-init] $*"; }
# vlog = verbose/informational log: silenced when the kernel was booted with `quiet`
# (run.sh adds it for QUIET=1). Warnings, errors and the rescue banner always use
# `log` so they're still visible even in quiet mode.
QUIET=""
vlog() { [ -n "${QUIET}" ] && return 0; log "$@"; }

# VMM_TIMING: `mark PHASE` records the guest uptime; write_timings DEV stores the
# marks after the exit-status sector of the status drive for run.sh to report.
TIMING=""
PRIVATE_DIR=""
TIMINGS=""
UPTIME_FILE=/proc/uptime
mark() {
  local up
  read -r up _ 2>/dev/null <"${UPTIME_FILE}" && TIMINGS+="$1 ${up}"$'\n'
}
write_timings() {
  [ "${TIMING}" = 1 ] && [ -n "${TIMINGS}" ] || return 0
  printf '%s' "${TIMINGS}" | dd of="$1" bs=512 seek=1 conv=notrunc,fsync status=none 2>/dev/null
}

# Reset the guest; Firecracker exits on it and hands the terminal back. Drain the
# console first: the UART sends ~16 bytes at a time and a reset discards the rest,
# cutting off the command's last output. `reboot=k` on the kernel cmdline makes
# this an i8042 reset, which Firecracker treats as exit; a halt would instead leave
# it running on a dead console where Ctrl-C can't get you out.
reset_vm() {
  timeout 5 python3 -c 'import termios; termios.tcdrain(0)' <"${CONSOLE}" >/dev/null 2>&1
  busybox reboot -f
  { echo b > /proc/sysrq-trigger; } 2>/dev/null   # sysrq reboot, as a fallback
  exec sleep infinity
}

# 0. Writable root overlay -------------------------------------------------
# The kernel mounted the shared rootfs read-only and devtmpfs on /dev. Writes land
# on the scratch disk and are discarded with it when the VM exits.
if [ -z "${VM_INIT_OVERLAY:-}" ]; then
  if mount --make-rprivate / \
     && mount -t tmpfs -o mode=0755 tmpfs /run \
     && mkdir -p /run/scratch /run/newroot \
     && mount -t ext4 /dev/vdd /run/scratch \
     && mkdir -p /run/scratch/upper /run/scratch/work \
     && mount -t overlay overlay \
          -o lowerdir=/,upperdir=/run/scratch/upper,workdir=/run/scratch/work /run/newroot \
     && mkdir -p /run/newroot/oldroot \
     && cd /run/newroot && pivot_root . oldroot; then
    export VM_INIT_OVERLAY=1
    exec chroot . /sbin/vm-init
  fi
  log "FATAL: could not overlay the read-only rootfs with the scratch disk (/dev/vdd)"
  printf '1\n' | dd of=/dev/vdc conv=fsync status=none 2>/dev/null
  reset_vm
fi
unset VM_INIT_OVERLAY
# The overlay keeps its own references to the layers; hide the old root.
umount -l /oldroot 2>/dev/null && rmdir /oldroot 2>/dev/null

# 1. Kernel virtual filesystems --------------------------------------------
mount -t proc     proc /proc            2>/dev/null
# /proc is up now, so we can honour the kernel `quiet` flag (set by run.sh QUIET=1)
# to silence the informational vlog lines below.
grep -qw quiet /proc/cmdline 2>/dev/null && QUIET=1
mount -t sysfs    sys  /sys             2>/dev/null
mount -t devtmpfs dev  /dev             2>/dev/null
# devtmpfs hides image-baked links; Bash process substitution needs this one.
ln -sfn /proc/self/fd /dev/fd || log "WARNING: could not restore /dev/fd; Bash process substitution may fail"
mkdir -p /dev/pts /run
mount -t devpts   devpts /dev/pts       2>/dev/null
mark init

# 2. Metadata disk (vdb, ephemeral, regenerated every run) ------------------
# Values are stored as raw file contents (never sourced) so unusual host
# directory names cannot inject commands into PID1.
PROJECT_PATH=""
AGENT_WORKDIR=""
COPILOT_DNS="${DEFAULT_DNS}"
GUEST_TERM="xterm-256color"
INSTANCE_ID="0"
NFS_SERVER="${GATEWAY_IP}"
PROJECT_EXPORT=""
CONFIG_EXPORT=""
HOST_UID="1000"
HOST_GID="1000"
TERM_ROWS="24"
TERM_COLS="80"
CLIPBOARD=""
HARNESS="copilot"
declare -a ARGV=()

mkdir -p /run/vm-meta
if mount -o ro /dev/vdb /run/vm-meta 2>/dev/null; then
  [ -s /run/vm-meta/project_path ]   && PROJECT_PATH=$(head -n1 /run/vm-meta/project_path)
  [ -s /run/vm-meta/workdir ]        && AGENT_WORKDIR=$(head -n1 /run/vm-meta/workdir)
  [ -s /run/vm-meta/harness ]        && HARNESS=$(head -n1 /run/vm-meta/harness)
  [ -s /run/vm-meta/dns ]            && COPILOT_DNS=$(head -n1 /run/vm-meta/dns)
  [ -s /run/vm-meta/term ]           && GUEST_TERM=$(head -n1 /run/vm-meta/term)
  [ -s /run/vm-meta/guest_ip ]       && GUEST_IP=$(head -n1 /run/vm-meta/guest_ip)
  [ -s /run/vm-meta/guest_cidr ]     && GUEST_CIDR=$(head -n1 /run/vm-meta/guest_cidr)
  [ -s /run/vm-meta/gateway ]        && GATEWAY_IP=$(head -n1 /run/vm-meta/gateway)
  [ -s /run/vm-meta/instance_id ]    && INSTANCE_ID=$(head -n1 /run/vm-meta/instance_id)
  [ -s /run/vm-meta/nfs_server ]     && NFS_SERVER=$(head -n1 /run/vm-meta/nfs_server)
  [ -f /run/vm-meta/project_export ] && PROJECT_EXPORT=$(head -n1 /run/vm-meta/project_export)
  [ -f /run/vm-meta/config_export ]  && CONFIG_EXPORT=$(head -n1 /run/vm-meta/config_export)
  [ -s /run/vm-meta/host_uid ]       && HOST_UID=$(head -n1 /run/vm-meta/host_uid)
  [ -s /run/vm-meta/host_gid ]       && HOST_GID=$(head -n1 /run/vm-meta/host_gid)
  [ -s /run/vm-meta/term_rows ]      && TERM_ROWS=$(head -n1 /run/vm-meta/term_rows)
  [ -s /run/vm-meta/term_cols ]      && TERM_COLS=$(head -n1 /run/vm-meta/term_cols)
  [ -s /run/vm-meta/clipboard ]      && CLIPBOARD=$(head -n1 /run/vm-meta/clipboard)
  [ -s /run/vm-meta/timing ]         && TIMING=$(head -n1 /run/vm-meta/timing)
  [ -s /run/vm-meta/private_dir ]    && PRIVATE_DIR=$(head -n1 /run/vm-meta/private_dir)
  if [ -f /run/vm-meta/cmd ]; then
    while IFS= read -r -d '' arg; do ARGV+=("$arg"); done < /run/vm-meta/cmd
  fi
else
  log "WARNING: no metadata disk (/dev/vdb); using defaults"
fi
[ -n "${COPILOT_DNS}" ]  || COPILOT_DNS="${DEFAULT_DNS}"
# shellcheck source=../common/harness.sh
. /usr/local/lib/copilot-wrapper/harness.sh
if ! harness_load "${HARNESS}" /home/appuser; then
  log "WARNING: unknown harness '${HARNESS}'; using copilot"
  HARNESS=copilot
  harness_load copilot /home/appuser
fi
CONFIG_MNT="/home/appuser/${HARNESS_CONFIG}"
[ "${#ARGV[@]}" -eq 0 ] && ARGV=("${HARNESS_CMD[@]}")
mark meta

# Unique hostname so concurrent VMs present distinct NFSv4 client identities.
GUEST_HOSTNAME="copilot-fc-${INSTANCE_ID}"
hostname "${GUEST_HOSTNAME}" 2>/dev/null

# Remap the guest user to the HOST user's UID/GID so files created over NFS are
# owned by you on the host and the guest can read your owner-only files. On the
# common Ubuntu first-user (1000) this is a no-op. `-o` lets the target UID/GID
# be reused even if another stock account already holds it (without it usermod
# would silently fail and your files would land as the wrong host user).
case "${HOST_GID}" in ''|*[!0-9]*) HOST_GID=1000 ;; esac
case "${HOST_UID}" in ''|*[!0-9]*) HOST_UID=1000 ;; esac
if [ "${HOST_GID}" != "$(id -g appuser 2>/dev/null)" ]; then
  groupmod -o -g "${HOST_GID}" appuser 2>/dev/null
fi
if [ "${HOST_UID}" != "$(id -u appuser 2>/dev/null)" ]; then
  usermod -o -u "${HOST_UID}" -g "${HOST_GID}" appuser 2>/dev/null
fi
if [ "$(id -u appuser 2>/dev/null)" != "${HOST_UID}" ] || \
   [ "$(id -g appuser 2>/dev/null)" != "${HOST_GID}" ]; then
  log "WARNING: could not remap appuser to ${HOST_UID}:${HOST_GID} (now $(id -u appuser 2>/dev/null):$(id -g appuser 2>/dev/null)); files may be owned by the wrong host user."
fi
chown -R "${HOST_UID}:${HOST_GID}" /home/appuser 2>/dev/null
mark user

# guest_dirs PROJECT WORKDIR: the project mounts at its host path (so git's
# absolute worktree paths resolve); the agent starts in WORKDIR if it is inside
# the project. Sets PROJECT_DIR and AGENT_CWD; fails if PROJECT can't be used.
guest_dirs() {
  sandbox_path_ok "$1" || return 1
  PROJECT_DIR=$1
  AGENT_CWD=$1
  if sandbox_path_ok "$2" && { [ "$2" = "$1" ] || [[ "$2" == "$1"/* ]]; }; then
    AGENT_CWD=$2
  fi
}
PROJECT_DIR=""
AGENT_CWD=""
PATH_OK=1
guest_dirs "${PROJECT_PATH}" "${AGENT_WORKDIR}" || PATH_OK=""

# 3. Networking -------------------------------------------------------------
# write_etc_hosts FILE GATEWAY HOSTNAME. host.docker.internal reaches host services,
# like `--add-host host.docker.internal:host-gateway` in v1, so the same configs
# (e.g. MCP server URLs) work in both.
write_etc_hosts() {
  {
    printf '127.0.0.1\tlocalhost\n'
    printf '::1\tlocalhost ip6-localhost ip6-loopback\n'
    printf '127.0.1.1\t%s\n' "$3"
    if [[ "$2" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]]; then
      printf '%s\thost.docker.internal\n' "$2"
    fi
  } > "$1"
}
IFACE=$(ip -o link show 2>/dev/null | awk -F': ' '$2 != "lo" {print $2; exit}')
IFACE="${IFACE%%@*}"
if [ -n "${IFACE}" ]; then
  ip addr add "${GUEST_IP}/${GUEST_CIDR}" dev "${IFACE}" 2>/dev/null
  ip link set "${IFACE}" up 2>/dev/null
  ip link set lo up 2>/dev/null
  ip route add default via "${GATEWAY_IP}" 2>/dev/null
  printf 'nameserver %s\n' "${COPILOT_DNS}" > /etc/resolv.conf
  write_etc_hosts /etc/hosts "${GATEWAY_IP}" "${GUEST_HOSTNAME}"
  vlog "network up on ${IFACE} (${GUEST_IP} -> ${GATEWAY_IP}, dns ${COPILOT_DNS})"
else
  log "WARNING: no network interface found; the VM will be offline"
fi
mark network

# 4. LIVE project + config mounts over NFSv4 ------------------------------
# Use numeric UID/GID mapping (no idmapd needed): guest appuser uid 1000 maps to
# host uid 1000. Hard mount so a transient host hiccup never silently drops
# writes to your code.
echo Y > /sys/module/nfs/parameters/nfs4_disable_idmapping 2>/dev/null
# mount.nfs resolves the transport via getprotobyname("tcp"), which reads
# /etc/protocols. If that file is missing the mount fails with
# "Failed to find 'tcp' protocol". netbase ships the full file; this is a
# belt-and-suspenders fallback so the live mount never breaks on a thin rootfs.
if ! grep -qE '^tcp[[:space:]]' /etc/protocols 2>/dev/null; then
  {
    printf 'ip\t0\tIP\n'
    printf 'icmp\t1\tICMP\n'
    printf 'tcp\t6\tTCP\n'
    printf 'udp\t17\tUDP\n'
  } >> /etc/protocols 2>/dev/null
fi
# Exports are absolute server paths (already start with /).
NFS_SRC="${NFS_SERVER}:${PROJECT_EXPORT}"
RESCUE=""
mounted=""
mnt_err=""
# nfs_mount EXPORT DIR. Retries briefly: just after `setup-nfs.sh` the host server
# can still be in its post-restart grace window, or run.sh's just-in-time export
# may need a moment.
nfs_mount() {
  local v
  case "$1" in /?*) ;; *) mnt_err="no export path from the host"; return 1 ;; esac
  mkdir -p "$2"
  for _ in 1 2 3 4 5; do
    for v in 4.1 4.0; do
      if mnt_err=$(mount -t nfs -o "vers=${v},proto=tcp,hard,timeo=600,retrans=2,port=2049,clientaddr=${GUEST_IP}" \
            "${NFS_SERVER}:$1" "$2" 2>&1); then
        mounted="${v}"
        return 0
      fi
    done
    sleep 1
  done
  return 1
}
# The agent's SQLite databases can't be shared with other VMs over NFS (WAL needs
# shared memory), so run.sh made this VM a private copy of each: bind it (and its
# -wal/-shm) over the real path. run.sh merges the copy back when the VM exits.
# bind_private_dbs MNT PRIVATE_DIR FILE...; empty PRIVATE_DIR = nothing to do.
BOUND_DBS=()
bind_private_dbs() {
  local mnt=$1 dir=$2 f s
  shift 2
  [ -n "${dir}" ] || return 0
  if ! [[ "${dir}" =~ ^\.copilot-wrapper-v2/run\.[A-Za-z0-9]+$ ]] || [ ! -d "${mnt}/${dir}" ]; then
    log "ERROR: bad private database dir from the host: '${dir}'"
    return 1
  fi
  for f in "$@"; do
    for s in "" -wal -shm; do
      # Bind targets must exist; >> creates them without touching any content.
      if ! { : >> "${mnt}/${dir}/${f}${s}" && : >> "${mnt}/${f}${s}" \
             && mount --bind "${mnt}/${dir}/${f}${s}" "${mnt}/${f}${s}"; }; then
        log "ERROR: could not give this VM its private copy of ${f}${s}"
        return 1
      fi
      BOUND_DBS=("${mnt}/${f}${s}" "${BOUND_DBS[@]}")
    done
  done
}
unbind_private_dbs() {
  local b
  for b in "${BOUND_DBS[@]}"; do
    umount "${b}" 2>/dev/null || umount -l "${b}" 2>/dev/null
  done
  BOUND_DBS=()
}

if [ -z "${PATH_OK}" ]; then
  RESCUE=1
  log "ERROR: unusable project path '${PROJECT_PATH}' (system dir or the agent's home)."
elif nfs_mount "${PROJECT_EXPORT}" "${PROJECT_DIR}"; then
  mark nfs-project
  vlog "project live-mounted over NFSv${mounted}: ${NFS_SRC} -> ${PROJECT_DIR}"
  # Never run the agent against a throwaway config: its logins/sessions would vanish.
  if nfs_mount "${CONFIG_EXPORT}" "${CONFIG_MNT}"; then
    mark nfs-config
    vlog "${HARNESS} config live-mounted: ${NFS_SERVER}:${CONFIG_EXPORT} -> ${CONFIG_MNT}"
    bind_private_dbs "${CONFIG_MNT}" "${PRIVATE_DIR}" "${HARNESS_SQLITE[@]}" || RESCUE=1
  else
    RESCUE=1
    log "ERROR: could not live-mount the ${HARNESS} config over NFS (${NFS_SERVER}:${CONFIG_EXPORT})."
    log "       last mount error: ${mnt_err:-<none>}"
  fi
else
  RESCUE=1
  log "ERROR: could not live-mount the project over NFS (${NFS_SRC})."
  # Surface the ACTUAL failure instead of hiding it — this is what makes the
  # difference diagnosable (server unreachable vs. export ACL vs. missing helper).
  log "       last mount error: ${mnt_err:-<none>}"
  if ! grep -qw nfs /proc/filesystems 2>/dev/null; then
    log "       the guest kernel reports NO nfs support in /proc/filesystems."
  fi
  if ! { command -v mount.nfs >/dev/null 2>&1 || [ -x /sbin/mount.nfs ]; }; then
    log "       /sbin/mount.nfs helper is MISSING from the rootfs — rebuild (nfs-common)."
  fi
  if ping -c1 -W2 "${NFS_SERVER}" >/dev/null 2>&1; then
    log "       host ${NFS_SERVER} is reachable (ping OK) -> likely a host export/firewall issue."
  else
    log "       host ${NFS_SERVER} is NOT reachable (ping failed) -> host networking/NAT issue."
  fi
  log "       On the HOST run:  sudo ./setup-nfs.sh   (and check the firewall / project permissions)."
fi

# 5. Run the command on the serial console with a controlling terminal ------
if [ -n "${RESCUE}" ]; then
  # Project is NOT mounted — do NOT run the requested command in an empty dir
  # where edits would silently vanish. Drop to a clearly-labelled rescue shell.
  RUN_DIR_GUEST="/home/appuser"
  ARGV=(bash)
  {
    echo
    echo "############################################################"
    echo "#  NFS MOUNT FAILED — rescue shell (see the error above).   #"
    echo "#  Your project and/or agent config are NOT mounted, so     #"
    echo "#  changes made here will NOT be saved. Fix NFS on the      #"
    echo "#  host, then exit and re-run.                              #"
    echo "############################################################"
    echo
  } >"${CONSOLE}" 2>/dev/null
else
  RUN_DIR_GUEST="${AGENT_CWD}"
fi

vlog "starting: ${ARGV[*]}  (cwd ${RUN_DIR_GUEST})"
# shellcheck disable=SC2094  # /dev/ttyS0 is a tty; reading + writing it is intended
exec <"${CONSOLE}" >"${CONSOLE}" 2>&1
# Give the serial console a sane line discipline + a REAL window size taken from
# your host terminal. Firecracker's serial port carries no winsize of its own, so
# without this the guest tty is 0x0 and full-screen TUIs (the Copilot CLI) render
# in a single column with a dead Enter key. `stty sane` restores cooked defaults
# (icrnl/opost/onlcr/echo); the child app re-enters raw mode for itself afterwards.
case "${TERM_ROWS}" in ''|*[!0-9]*) TERM_ROWS=24 ;; esac
case "${TERM_COLS}" in ''|*[!0-9]*) TERM_COLS=80 ;; esac
stty sane 2>/dev/null
stty rows "${TERM_ROWS}" cols "${TERM_COLS}" 2>/dev/null
if [ -z "${RESCUE}" ]; then
  # Make the Enter key reliably "submit" in Copilot's TUI. The TUI runs the tty in
  # raw mode and treats Carriage Return (\r) as submit / Line Feed (\n) as
  # insert-newline. Crucially, the raw mode it uses (libuv) clears ICRNL but does
  # NOT clear INLCR, so INLCR survives into the app's reads. Enabling `inlcr`
  # (translate input NL->CR) therefore guarantees Copilot receives \r for Enter
  # whether the upstream console delivers \r or \n — fixing "Enter just adds a
  # newline instead of sending". (The rescue bash below is line-cooked and relies
  # on the default icrnl from `stty sane`, so this is skipped there.)
  stty inlcr 2>/dev/null
fi
# Live resizes from the host arrive over vsock (port must match run.sh). Started
# only now so a newer forwarded size can't be overwritten by the stty above.
python3 /usr/local/lib/copilot-wrapper/winsize.py guest vsock:1024 "${CONSOLE}" \
  </dev/null >/dev/null 2>&1 &
# Copying: /usr/local/bin/xclip is the clip-shim; it reaches the host bridge on
# vsock port 1025 (must match run.sh). Copilot only tries xclip with a DISPLAY.
CLIP_ENV=()
[ "${CLIPBOARD:-}" = 1 ] && CLIP_ENV=("DISPLAY=:0" "COPILOT_CLIP_VSOCK=2:1025")
# The agent's session leader drains the console before exiting: when it exits the
# kernel hangs up ttyS0 and drops output still queued behind the 16-byte UART FIFO.
# Non-login, so ~/.bash_logout (clear_console) can't wipe the screen on exit.
# shellcheck disable=SC2016  # the inner bash must expand $@, not this shell
SESSION_SCRIPT='"$@"; rc=$?; timeout --foreground 5 python3 -c "import signal, termios; signal.signal(signal.SIGTTOU, signal.SIG_IGN); termios.tcdrain(1)" 2>/dev/null; exit "$rc"'
mark agent-start
# shellcheck disable=SC2016  # the inner bash must expand $1/$@, not this shell
setsid -w -c gosu appuser \
  env "TERM=${GUEST_TERM:-xterm-256color}" "HOME=/home/appuser" "${CLIP_ENV[@]}" "${HARNESS_ENV[@]}" \
  bash -lc 'cd "$1" 2>/dev/null || true; shift; exec "$@"' \
    bash "${RUN_DIR_GUEST}" bash -c "${SESSION_SCRIPT}" agent-session "${ARGV[@]}"
CMD_RC=$?
mark agent-exit
# The requested command never ran in rescue mode, so never report success.
[ -n "${RESCUE}" ] && [ "${CMD_RC}" -eq 0 ] && CMD_RC=1

# 6. Clean shutdown ---------------------------------------------------------
# Hand the exit status to run.sh via the raw status drive (vdc); fsync so it
# reaches the host file before the reset below.
write_timings /dev/vdc
printf '%s\n' "${CMD_RC}" | dd of=/dev/vdc conv=fsync status=none 2>/dev/null \
  || log "WARNING: could not record the command's exit status"
cd /
sync
[ -z "${PROJECT_DIR}" ] || umount "${PROJECT_DIR}" 2>/dev/null || umount -l "${PROJECT_DIR}" 2>/dev/null
unbind_private_dbs
umount "${CONFIG_MNT}"        2>/dev/null || umount -l "${CONFIG_MNT}" 2>/dev/null
umount /run/vm-meta           2>/dev/null
sync
vlog "command exited; shutting the VM down"
reset_vm
