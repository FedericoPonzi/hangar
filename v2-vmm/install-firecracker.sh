#!/usr/bin/env bash
# install-firecracker.sh — download the Firecracker binary + guest
# kernel into this folder. Firecracker has no official apt/deb package; it ships
# as a single self-contained static binary, so "keeping it up to date" just
# means re-running this script.
#
#   ./install-firecracker.sh                 # latest release (default)
#   FC_VERSION=v1.10.1 ./install-firecracker.sh   # pin a specific version
#   CI_VERSION=v1.10 ./install-firecracker.sh    # select the guest kernel bucket
#   FC_SHA256=<hex> ./install-firecracker.sh       # pin/verify the FC tarball hash
#   KERNEL_SHA256=<hex> ./install-firecracker.sh   # pin/verify the guest kernel hash
#   SYSTEM_INSTALL=1 ./install-firecracker.sh      # also copy to /usr/local/bin
#
# The Firecracker tarball is always verified against its published SHA256. The CI
# guest kernel has no published checksum; set KERNEL_SHA256 to verify it.
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

# By default track the latest GitHub release so re-running upgrades in place.
# Pin with FC_VERSION=vX.Y.Z.
FC_VERSION=${FC_VERSION:-latest}
if [ "${FC_VERSION}" = "latest" ]; then
  echo "Resolving latest Firecracker release..."
  FC_VERSION=$(basename "$(curl -fsSLI -o /dev/null -w '%{url_effective}' \
    https://github.com/firecracker-microvm/firecracker/releases/latest)")
  if [ -z "${FC_VERSION}" ] || [ "${FC_VERSION}" = "latest" ]; then
    echo "Could not resolve the latest Firecracker version." >&2
    exit 1
  fi
fi

FC_INSTALLED=0
if [ -x "${SCRIPT_DIR}/firecracker" ]; then
  if INSTALLED_VERSION=$("${SCRIPT_DIR}/firecracker" --version); then
    if [ "${INSTALLED_VERSION%%$'\n'*}" = "Firecracker ${FC_VERSION}" ]; then
      FC_INSTALLED=1
      echo "Firecracker ${FC_VERSION} is already installed."
      if [ -f "${SCRIPT_DIR}/vmlinux" ] &&
         [ "${SYSTEM_INSTALL:-0}" != "1" ] &&
         [ -z "${CI_VERSION:-}${KERNEL_SERIES:-}${KERNEL_FILE:-}${KERNEL_SHA256:-}" ]; then
        exit 0
      fi
    fi
  else
    echo "WARNING: could not read the installed Firecracker version; reinstalling." >&2
  fi
fi

# Kernel artifacts are not published for every Firecracker release. Keep the
# default bucket independent of FC_VERSION; v1.10 has 5.10 kernels for both arches.
CI_VERSION=${CI_VERSION:-v1.10}
# Kernel series to pick from the CI bucket (latest patch is resolved at runtime).
# Set KERNEL_FILE to a full name (e.g. vmlinux-5.10.223) to pin an exact kernel.
KERNEL_SERIES=${KERNEL_SERIES:-5.10}
KERNEL_FILE=${KERNEL_FILE:-}

ARCH=$(uname -m)
if [ "${ARCH}" != "x86_64" ] && [ "${ARCH}" != "aarch64" ]; then
  echo "Unsupported architecture: ${ARCH} (need x86_64 or aarch64)" >&2
  exit 1
fi

# KVM sanity check ----------------------------------------------------------
if [ ! -e /dev/kvm ]; then
  echo "WARNING: /dev/kvm not found. Firecracker requires KVM to boot a VM." >&2
  echo "         (You can still download the binaries, but run.sh will fail." >&2
  echo "          See the README 'Prerequisites' section.)" >&2
elif [ ! -r /dev/kvm ] || [ ! -w /dev/kvm ]; then
  echo "WARNING: /dev/kvm exists but is not read/writable by you." >&2
  echo "         Add yourself to the 'kvm' group: sudo usermod -aG kvm \$USER" >&2
fi

cd "${SCRIPT_DIR}"

# Firecracker binary --------------------------------------------------------
if [ "${FC_INSTALLED}" != "1" ]; then
  FC_TARBALL="firecracker-${FC_VERSION}-${ARCH}.tgz"
  FC_URL="https://github.com/firecracker-microvm/firecracker/releases/download/${FC_VERSION}/${FC_TARBALL}"

  echo "Downloading Firecracker ${FC_VERSION} (${ARCH})..."
  curl -fsSL -o "${FC_TARBALL}" "${FC_URL}"

  # Integrity check. Firecracker publishes a <tarball>.sha256.txt next to each
  # asset; verify against it. For stronger (supply-chain) assurance you can pin a
  # known-good hash out-of-band:  FC_SHA256=<hex> ./install-firecracker.sh
  if [ -n "${FC_SHA256:-}" ]; then
    echo "Verifying Firecracker tarball against pinned FC_SHA256..."
    echo "${FC_SHA256}  ${FC_TARBALL}" | sha256sum -c - \
      || { echo "Firecracker checksum MISMATCH (pinned). Aborting." >&2; rm -f "${FC_TARBALL}"; exit 1; }
  else
    echo "Verifying Firecracker tarball against published SHA256..."
    if curl -fsSL -o "${FC_TARBALL}.sha256.txt" "${FC_URL}.sha256.txt"; then
      # The published file lists the bare tarball name; check it as-is.
      ( cd "${SCRIPT_DIR}" && sha256sum -c "${FC_TARBALL}.sha256.txt" ) \
        || { echo "Firecracker checksum MISMATCH. Aborting." >&2; rm -f "${FC_TARBALL}" "${FC_TARBALL}.sha256.txt"; exit 1; }
      rm -f "${FC_TARBALL}.sha256.txt"
    else
      if [ "${ALLOW_UNVERIFIED_FIRECRACKER:-}" = "1" ]; then
        echo "WARNING: no published SHA256 found for ${FC_TARBALL}; continuing UNVERIFIED (ALLOW_UNVERIFIED_FIRECRACKER=1)." >&2
      else
        echo "ERROR: could not download the published SHA256 for ${FC_TARBALL}; refusing to use an unverified binary." >&2
        echo "       Retry (network blip?), pin a known-good hash with FC_SHA256=<hex>, or" >&2
        echo "       override at your own risk with ALLOW_UNVERIFIED_FIRECRACKER=1." >&2
        rm -f "${FC_TARBALL}"
        exit 1
      fi
    fi
  fi

  tar -xzf "${FC_TARBALL}"
  cp "release-${FC_VERSION}-${ARCH}/firecracker-${FC_VERSION}-${ARCH}" ./firecracker
  chmod +x ./firecracker
  rm -rf "release-${FC_VERSION}-${ARCH}" "${FC_TARBALL}"
  echo "  -> $(./firecracker --version | head -n1)"
fi

# Guest kernel --------------------------------------------------------------
# Kernel filenames in the CI bucket include the full patch version (e.g.
# vmlinux-5.10.223), so resolve the latest one in the chosen series unless the
# caller pinned KERNEL_FILE explicitly.
BUCKET="https://s3.amazonaws.com/spec.ccfc.min"
KPREFIX="firecracker-ci/${CI_VERSION}/${ARCH}/vmlinux-${KERNEL_SERIES}"
if [ -z "${KERNEL_FILE}" ]; then
  echo "Resolving latest ${KERNEL_SERIES} kernel for ${ARCH}..."
  KERNEL_FILE=$(curl -fsSL "${BUCKET}?list-type=2&prefix=${KPREFIX}" \
    | tr '<' '\n' \
    | sed -n "s#^Key>firecracker-ci/${CI_VERSION}/${ARCH}/\(vmlinux-${KERNEL_SERIES}\.[0-9][0-9]*\)\$#\1#p" \
    | sort -V | tail -n1)
  [ -n "${KERNEL_FILE}" ] || { echo "Could not find a vmlinux-${KERNEL_SERIES}.* kernel in ${BUCKET}/firecracker-ci/${CI_VERSION}/${ARCH}/. Check CI_VERSION and KERNEL_SERIES." >&2; exit 1; }
fi
KERNEL_URL="${BUCKET}/firecracker-ci/${CI_VERSION}/${ARCH}/${KERNEL_FILE}"
echo "Downloading guest kernel ${KERNEL_FILE}..."
curl -fsSL -o ./vmlinux "${KERNEL_URL}"
# The CI kernel bucket publishes no checksum file. Pin one out-of-band for
# integrity:  KERNEL_SHA256=<hex> ./install-firecracker.sh
if [ -n "${KERNEL_SHA256:-}" ]; then
  echo "Verifying guest kernel against pinned KERNEL_SHA256..."
  echo "${KERNEL_SHA256}  vmlinux" | sha256sum -c - \
    || { echo "Kernel checksum MISMATCH (pinned). Aborting." >&2; rm -f ./vmlinux; exit 1; }
else
  echo "NOTE: the guest kernel has no published checksum and was NOT verified." >&2
  echo "      To pin it, re-run with KERNEL_SHA256=<sha256 of vmlinux>." >&2
fi
echo "  -> vmlinux ($(du -h ./vmlinux | cut -f1))"

echo
echo "Done. Installed into ${SCRIPT_DIR}:"
echo "  - firecracker  ($(./firecracker --version | head -n1))"
echo "  - vmlinux"

# Optional: also place the binary on PATH so `firecracker` works system-wide.
if [ "${SYSTEM_INSTALL:-0}" = "1" ]; then
  DEST=${SYSTEM_INSTALL_DIR:-/usr/local/bin}
  SUDO=""
  [ "$(id -u)" -ne 0 ] && SUDO="sudo"
  echo "Installing firecracker to ${DEST} (system-wide)..."
  ${SUDO} install -m 0755 ./firecracker "${DEST}/firecracker"
  echo "  -> $(command -v firecracker)"
fi

echo
echo "Tip: there is no apt package for Firecracker. To update later, just re-run"
echo "     ./install-firecracker.sh  (tracks the latest release by default)."

if [ ! -f "${SCRIPT_DIR}/rootfs.ext4" ]; then
  echo
  echo "NOTE: this only fetched the kernel + binary. Build the bootable rootfs"
  echo "      next:  ./build.sh"
fi

