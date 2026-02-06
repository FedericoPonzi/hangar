FROM node:20-slim

ENV DEBIAN_FRONTEND=noninteractive

ARG COPILOT_VERSION=latest

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl gpg git gosu ca-certificates \
  && curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg \
    | dd of=/usr/share/keyrings/githubcli-archive-keyring.gpg \
  && chmod go+r /usr/share/keyrings/githubcli-archive-keyring.gpg \
  && echo "deb [signed-by=/usr/share/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" \
    > /etc/apt/sources.list.d/github-cli.list \
  && apt-get update && apt-get install -y --no-install-recommends gh \
  && rm -rf /var/lib/apt/lists/*

RUN npm install -g @github/copilot@${COPILOT_VERSION}

RUN userdel -r node 2>/dev/null || true \
  && groupdel node 2>/dev/null || true \
  && useradd --uid 1000 --create-home --shell /bin/bash appuser \
  && mkdir -p /home/appuser/.copilot \
  && chown -R 1000:1000 /home/appuser

WORKDIR /work

COPY entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod +x /usr/local/bin/entrypoint.sh

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["copilot", "--banner"]