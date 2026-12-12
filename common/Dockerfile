FROM node:20-slim AS toolchain

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl gpg git gosu ca-certificates sudo ffmpeg \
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
RUN curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs/ \
      | sh -s -- -y --default-toolchain stable --profile minimal --component rustfmt \
  && chmod -R a+rw $RUSTUP_HOME $CARGO_HOME

# Other agent CLIs (HARNESS=claude|gemini|codex in run.sh; see common/harness.sh).
RUN npm install -g @anthropic-ai/claude-code @google/gemini-cli @openai/codex@0.169.0

RUN userdel -r node 2>/dev/null || true \
  && groupdel node 2>/dev/null || true \
  && useradd --uid 1000 --create-home --shell /bin/bash appuser \
  && mkdir -p /home/appuser/.copilot /home/appuser/.claude /home/appuser/.gemini /home/appuser/.codex \
  && chown -R 1000:1000 /home/appuser

# Allow Copilot (running as the non-root appuser) to install packages on demand.
# Least-privilege: passwordless sudo is restricted to apt/apt-get only.
RUN printf '%s\n' 'appuser ALL=(root) NOPASSWD: /usr/bin/apt-get, /usr/bin/apt' \
      > /etc/sudoers.d/appuser-apt \
  && chmod 0440 /etc/sudoers.d/appuser-apt \
  && visudo -cf /etc/sudoers.d/appuser-apt

WORKDIR /work

ARG COPILOT_VERSION=1.0.112

FROM toolchain AS v1

RUN npm install -g @github/copilot@${COPILOT_VERSION}

COPY --chmod=755 v1-docker/entrypoint.sh /usr/local/bin/entrypoint.sh

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["copilot", "--banner"]

FROM toolchain AS v2

# netbase supplies /etc/protocols and /etc/services for mount.nfs.
RUN apt-get update && apt-get install -y --no-install-recommends \
    netbase vim iproute2 iputils-ping procps busybox util-linux rsync nfs-common adb \
  && rm -rf /var/lib/apt/lists/*

# The build-time ENV does not carry into login shells in the exported rootfs.
RUN printf '%s\n' \
      'export RUSTUP_HOME=/usr/local/rustup' \
      'export CARGO_HOME=/usr/local/cargo' \
      'export PATH=/usr/local/cargo/bin:$PATH' \
      > /etc/profile.d/rust.sh && chmod 644 /etc/profile.d/rust.sh

# Keep Copilot's self-updater writable; vm-init remaps home ownership at boot.
RUN npm install -g --prefix /home/appuser/.local @github/copilot@${COPILOT_VERSION} \
  && chown -R appuser:appuser /home/appuser/.local \
  && ln -s /home/appuser/.local/bin/copilot /usr/local/bin/copilot

COPY --chmod=755 v2-vmm/vm-init.sh /sbin/vm-init
