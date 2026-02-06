#!/usr/bin/env bash
# Install Docker Engine on Ubuntu (official Docker repo)
# - Starts the docker service now, but DOES NOT enable it at boot.
# - Adds your user to the docker group so you can run docker without sudo (requires logout/login).
#
# Usage:
#   chmod +x install-docker-ubuntu.sh
#   ./install-docker-ubuntu.sh
#
# Run as a normal user (script will use sudo where needed). If you run as root, it will not call sudo.

set -euo pipefail

# Detect sudo usage / target user for group modification
if [ "$(id -u)" -eq 0 ]; then
  SUDO=""
  TARGET_USER="${SUDO_USER:-root}"
else
  SUDO="sudo"
  TARGET_USER="${SUDO_USER:-$(id -un)}"
fi

echo "Installing Docker Engine on Ubuntu..."
echo "Target non-root user for 'docker' group: ${TARGET_USER}"
echo

# Remove old docker packages if present (safe to run)
${SUDO} apt-get remove -y docker docker-engine docker.io containerd runc >/dev/null 2>&1 || true

# Install prerequisites
${SUDO} apt-get update -y
${SUDO} apt-get install -y ca-certificates curl gnupg lsb-release apt-transport-https >/dev/null

# Create keyrings dir (recommended by Docker)
${SUDO} install -m 0755 -d /etc/apt/keyrings

# Fetch Docker GPG key and write the dearmored key
curl -fsSL https://download.docker.com/linux/ubuntu/gpg | ${SUDO} gpg --dearmor -o /etc/apt/keyrings/docker.gpg

# Ensure the key is readable
${SUDO} chmod a+r /etc/apt/keyrings/docker.gpg

# Setup the stable repository
ARCH=$(dpkg --print-architecture)
CODENAME=$(lsb_release -cs)
echo "deb [arch=${ARCH} signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/ubuntu ${CODENAME} stable" \
  | ${SUDO} tee /etc/apt/sources.list.d/docker.list > /dev/null

# Update apt and install docker packages
${SUDO} apt-get update -y
${SUDO} apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin

# Start docker now but do NOT enable it at boot
echo "Starting the docker service (will NOT enable it at boot)..."
${SUDO} systemctl start docker

# Add the target user to the docker group so they can run docker without sudo
if [ "${TARGET_USER}" != "root" ]; then
  echo "Adding user '${TARGET_USER}' to the docker group..."
  ${SUDO} usermod -aG docker "${TARGET_USER}"
  echo "User '${TARGET_USER}' added to group 'docker'. You will need to log out and log back in (or run 'newgrp docker') for this to take effect."
else
  echo "Running as root; skipping adding root to docker group."
fi

# Quick verification: print docker version and run hello-world (using sudo to be safe)
echo
echo "Docker version:"
${SUDO} docker --version || true

echo
echo "Running hello-world container (this requires network access)..."
${SUDO} docker run --rm hello-world || true

cat <<'EOF'

Done.

Notes:
- Docker has been installed and the service has been started for this session, but it has NOT been enabled to start at boot.
  To enable it at boot later:
    sudo systemctl enable --now docker
  To start it manually when you need it:
    sudo systemctl start docker

- If you want to run docker commands as your normal user without sudo right away, either:
  - Log out and log back in (or reboot), or
  - Run: newgrp docker
  Note: newgrp only lasts for the shell session where you run it.

EOF
