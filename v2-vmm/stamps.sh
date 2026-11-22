# shellcheck shell=bash
# Sourced by run.sh, build.sh, install-privileged.sh and doctor.sh: hashes that tie
# the built rootfs and the installed helper to the sources they came from.

# Baked into rootfs.ext4 (relative to v2-vmm/); a change means ./build.sh.
ROOTFS_SOURCES=(vm-init.sh ../common/Dockerfile ../.dockerignore winsize.py ../common/clipboard/clip-shim ../common/harness.sh)
# Installed by install-privileged.sh; a change means re-running it.
PRIV_SOURCES=(vmm-priv setup-net.sh setup-nfs.sh teardown-net.sh teardown-nfs.sh)

stamp_of() { local dir=$1; shift; ( cd "${dir}" && cat "$@" ) | sha256sum | cut -d' ' -f1; }
rootfs_stamp() { stamp_of "$1" "${ROOTFS_SOURCES[@]}"; }
priv_stamp() { stamp_of "$1" "${PRIV_SOURCES[@]}"; }
