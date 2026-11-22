FROM node:20-slim

ENV DEBIAN_FRONTEND=noninteractive

# Base toolchain + guest runtime helpers.
# iproute2  -> `ip` for in-VM networking
# util-linux-> `setsid` (controlling-tty for the interactive agent TUI)
# busybox   -> `reboot -f` to reset the VM on exit (Firecracker then exits)
# gosu      -> drop from PID1/root to the non-root appuser inside the VM
# nfs-common-> /sbin/mount.nfs so the guest can LIVE-mount the project over NFSv4
# netbase   -> /etc/protocols + /etc/services; without it mount.nfs fails with
#              "Failed to find 'tcp' protocol" (getprotobyname can't resolve tcp)
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl gpg git gosu ca-certificates netbase sudo vim \
    iproute2 iputils-ping procps busybox util-linux rsync nfs-common adb \
    gcc g++ make libc6-dev linux-libc-dev libclang-dev pkg-config \
  && curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg \
    | dd of=/usr/share/keyrings/githubcli-archive-keyring.gpg \
  && chmod go+r /usr/share/keyrings/githubcli-archive-keyring.gpg \
  && echo "deb [signed-by=/usr/share/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" \
    > /etc/apt/sources.list.d/github-cli.list \
  && apt-get update && apt-get install -y --no-install-recommends gh \
  && rm -rf /var/lib/apt/lists/*

# Java SDK 23 (Eclipse Temurin, latest patch via Adoptium repo)
RUN curl -fsSL https://packages.adoptium.net/artifactory/api/gpg/key/public \
      | gpg --dearmor -o /usr/share/keyrings/adoptium.gpg \
  && echo "deb [signed-by=/usr/share/keyrings/adoptium.gpg] https://packages.adoptium.net/artifactory/deb $(. /etc/os-release && echo "$VERSION_CODENAME") main" \
      > /etc/apt/sources.list.d/adoptium.list \
  && apt-get update && apt-get install -y --no-install-recommends temurin-23-jdk \
  && rm -rf /var/lib/apt/lists/*

# Python 3 (latest available in distro)
RUN apt-get update && apt-get install -y --no-install-recommends \
      python3 python3-pip python3-venv \
  && rm -rf /var/lib/apt/lists/*

# Rust (latest stable via rustup, installed system-wide)
ENV RUSTUP_HOME=/usr/local/rustup \
    CARGO_HOME=/usr/local/cargo \
    PATH="/usr/local/cargo/bin:${PATH}"
RUN curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs \
      | sh -s -- -y --default-toolchain stable --profile minimal --component rustfmt \
  && chmod -R a+rw $RUSTUP_HOME $CARGO_HOME

# Other agent CLIs (HARNESS=claude|gemini|codex in run.sh; see common/harness.sh).
RUN npm install -g @anthropic-ai/claude-code @google/gemini-cli @openai/codex@0.169.0

# Make the system-wide Rust toolchain visible to login shells inside the VM
# (the build-time ENV does not carry into the guest's interactive session).
RUN printf '%s\n' \
      'export RUSTUP_HOME=/usr/local/rustup' \
      'export CARGO_HOME=/usr/local/cargo' \
      'export PATH=/usr/local/cargo/bin:$PATH' \
      > /etc/profile.d/rust.sh && chmod 644 /etc/profile.d/rust.sh

# Non-root user. Files it writes over NFS are owned by you on the host whatever
# its uid: vmm-priv exports with all_squash + your uid/gid.
RUN userdel -r node 2>/dev/null || true \
  && groupdel node 2>/dev/null || true \
  && useradd --uid 1000 --create-home --shell /bin/bash appuser \
  && mkdir -p /home/appuser/.copilot /home/appuser/.claude /home/appuser/.gemini /home/appuser/.codex \
  && chown -R 1000:1000 /home/appuser

# Keep Copilot's self-updater writable; vm-init remaps home ownership at boot.
ARG COPILOT_VERSION=1.0.112
RUN npm install -g --prefix /home/appuser/.local @github/copilot@${COPILOT_VERSION} \
  && chown -R appuser:appuser /home/appuser/.local \
  && ln -s /home/appuser/.local/bin/copilot /usr/local/bin/copilot

# Allow the agent (running as the non-root appuser) to install packages on demand.
# Least-privilege: passwordless sudo is restricted to apt/apt-get only. This file
# is baked into the exported rootfs by build.sh.
RUN printf '%s\n' 'appuser ALL=(root) NOPASSWD: /usr/bin/apt-get, /usr/bin/apt' \
      > /etc/sudoers.d/appuser-apt \
  && chmod 0440 /etc/sudoers.d/appuser-apt \
  && visudo -cf /etc/sudoers.d/appuser-apt

# Guest init (PID1 inside the microVM). build.sh also copies this into the
# exported rootfs, but baking it in keeps the image self-describing.
COPY --chmod=755 vm-init.sh /sbin/vm-init

WORKDIR /work
