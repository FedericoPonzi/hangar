#!/usr/bin/env bash
# build.sh — build the Copilot toolchain image and export it into an ext4
# root filesystem that Firecracker can boot.
#
#   ./build.sh                # latest copilot
#   ./build.sh 1.2.3          # specific copilot version
#   ROOTFS_SIZE_MB=8192 ./build.sh
#
# Needs: docker and mkfs.ext4 (e2fsprogs). Builds the rootfs straight from a
# staging directory with `mkfs.ext4 -d` (no loop-mount). Uses sudo automatically
# when not run as root, only to preserve file ownership during extraction.
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
IMAGE_TAG=${IMAGE_TAG:-fponzi-copilot-v2}
COPILOT_VERSION=${1:-${COPILOT_VERSION:-latest}}
ROOTFS=${ROOTFS:-"${SCRIPT_DIR}/rootfs.ext4"}
ROOTFS_SIZE_MB=${ROOTFS_SIZE_MB:-6144}

SUDO=""
[ "$(id -u)" -ne 0 ] && SUDO="sudo"

command -v docker >/dev/null || { echo "docker is required" >&2; exit 1; }
command -v mkfs.ext4 >/dev/null || { echo "mkfs.ext4 (e2fsprogs) is required" >&2; exit 1; }

# Stamp the rootfs with a hash of the guest-baked inputs (the guest init script,
# the Dockerfile, winsize.py, the clipboard shim and harness.sh). run.sh refuses to boot if this stamp doesn't match the
# current sources — that catches the #1 footgun: editing vm-init.sh (or the
# Dockerfile) but forgetting to re-run ./build.sh. Hashed before building so an
# edit made mid-build leaves the result stale rather than wrongly current.
CLIP_SHIM="${SCRIPT_DIR}/../common/clipboard/clip-shim"
HARNESS_SH="${SCRIPT_DIR}/../common/harness.sh"
ROOTFS_STAMP=$(cat "${SCRIPT_DIR}/vm-init.sh" "${SCRIPT_DIR}/Dockerfile" "${SCRIPT_DIR}/winsize.py" "${CLIP_SHIM}" "${HARNESS_SH}" | sha256sum | cut -d' ' -f1)

echo "==> Building image ${IMAGE_TAG} (copilot ${COPILOT_VERSION})"
docker build --build-arg COPILOT_VERSION="${COPILOT_VERSION}" \
  -t "${IMAGE_TAG}" "${SCRIPT_DIR}"

# Build next to ROOTFS and rename into place at the end: the existing image stays
# intact (and bootable) if the build fails, and launchers copying it mid-build
# never see a half-written file.
ROOTFS_TMP=""
STAMP_TMP=""
STAGING=""
CID=""
cleanup() {
  [ -z "${STAGING}" ] || ${SUDO} rm -rf "${STAGING}" 2>/dev/null || true
  rm -f "${ROOTFS_TMP}" "${STAMP_TMP}"
  if [ -n "${CID}" ]; then docker rm -f "${CID}" >/dev/null 2>&1 || true; fi
}
trap cleanup EXIT

echo "==> Creating ext4 rootfs (${ROOTFS_SIZE_MB} MiB) at ${ROOTFS}"
ROOTFS_TMP=$(mktemp "${ROOTFS}.tmp.XXXXXX")
STAMP_TMP=$(mktemp "${ROOTFS}.buildinfo.tmp.XXXXXX")
truncate -s "${ROOTFS_SIZE_MB}M" "${ROOTFS_TMP}"
STAGING=$(mktemp -d)

echo "==> Exporting container filesystem into a staging tree"
CID=$(docker create "${IMAGE_TAG}")
docker export "${CID}" | ${SUDO} tar -C "${STAGING}" -xpf - --numeric-owner
docker rm "${CID}" >/dev/null
CID=""

echo "==> Injecting guest init + base mountpoints"
${SUDO} install -m 0755 "${SCRIPT_DIR}/vm-init.sh" "${STAGING}/sbin/vm-init"
${SUDO} install -D -m 0755 "${SCRIPT_DIR}/winsize.py" "${STAGING}/usr/local/lib/copilot-wrapper/winsize.py"
${SUDO} install -D -m 0755 "${CLIP_SHIM}" "${STAGING}/usr/local/bin/xclip"
${SUDO} install -D -m 0644 "${HARNESS_SH}" "${STAGING}/usr/local/lib/copilot-wrapper/harness.sh"
${SUDO} mkdir -p \
  "${STAGING}/work" "${STAGING}/proc" "${STAGING}/sys" "${STAGING}/dev" "${STAGING}/dev/pts" \
  "${STAGING}/run" "${STAGING}/home/appuser/.copilot"
${SUDO} chown -R 1000:1000 "${STAGING}/home/appuser"
# resolv.conf is rewritten at boot by vm-init; seed a sane default.
echo "nameserver 8.8.8.8" | ${SUDO} tee "${STAGING}/etc/resolv.conf" >/dev/null

echo "==> Building the ext4 image from the staging tree (no loop-mount)"
${SUDO} mkfs.ext4 -F -q -d "${STAGING}" "${ROOTFS_TMP}"
${SUDO} chown "$(id -u):$(id -g)" "${ROOTFS_TMP}"
chmod 0644 "${ROOTFS_TMP}"

echo "${ROOTFS_STAMP}" > "${STAMP_TMP}"
chmod 0644 "${STAMP_TMP}"
mv -f "${ROOTFS_TMP}" "${ROOTFS}"
mv -f "${STAMP_TMP}" "${ROOTFS}.buildinfo"

echo
echo "Done: ${ROOTFS}"
if [ ! -f "${SCRIPT_DIR}/vmlinux" ] || [ ! -x "${SCRIPT_DIR}/firecracker" ]; then
  echo "Next: run ./install-firecracker.sh to fetch the kernel + firecracker binary."
fi
