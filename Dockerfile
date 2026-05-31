FROM node:20-slim

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl gpg git gosu ca-certificates \
    xclip xsel wl-clipboard \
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
      | sh -s -- -y --default-toolchain stable --profile minimal \
  && chmod -R a+rw $RUSTUP_HOME $CARGO_HOME

ARG COPILOT_VERSION=latest
RUN npm install -g @github/copilot@${COPILOT_VERSION}

# Copilot CLI >=1.0.41 uses a native Rust clipboard addon
# (@teddyzhu/clipboard) instead of shelling out to wl-copy/xclip/xsel.
# That bypasses the container's safe clipboard proxy, so we replace the
# addon's entrypoint with a JS shim that routes writes through the host
# bridge FIFO and returns empty results for reads.
COPY --chmod=644 clipboard/teddyzhu-shim.js \
  /usr/local/lib/node_modules/@github/copilot/clipboard/node_modules/@teddyzhu/clipboard/index.js

RUN userdel -r node 2>/dev/null || true \
  && groupdel node 2>/dev/null || true \
  && useradd --uid 1000 --create-home --shell /bin/bash appuser \
  && mkdir -p /home/appuser/.copilot \
  && chown -R 1000:1000 /home/appuser

WORKDIR /work

COPY --chmod=755 clipboard/container-clipboard-proxy.sh /usr/local/bin/copilot-clipboard-proxy.sh
COPY --chmod=755 entrypoint.sh /usr/local/bin/entrypoint.sh
RUN ln -sf /usr/local/bin/copilot-clipboard-proxy.sh /usr/local/bin/xclip \
  && ln -sf /usr/local/bin/copilot-clipboard-proxy.sh /usr/local/bin/xsel \
  && ln -sf /usr/local/bin/copilot-clipboard-proxy.sh /usr/local/bin/wl-copy \
  && ln -sf /usr/local/bin/copilot-clipboard-proxy.sh /usr/local/bin/wl-paste

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["copilot", "--banner"]
