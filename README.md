# Copilot CLI in Docker

A containerized [GitHub Copilot CLI](https://docs.github.com/en/copilot/how-tos/copilot-cli/cli-getting-started) environment. Authenticate once inside the container and the credentials persist across runs — no GitHub login needed on the host.

## What's Inside

- **Node.js 20** (slim) with `@github/copilot` installed globally
- **GitHub CLI** (`gh`) for authentication
- **Git** for version control
- Runs as a **non-root user** with UID/GID mapped to your host user, so files created in mounted directories have correct ownership

## Quick Start

### 1. Build the image

```bash
./build.sh fponzi-copilot          # latest copilot version
./build.sh fponzi-copilot 1.2.3    # specific version
```

### 2. Authenticate (first time only)

```bash
./run.sh fponzi-copilot ~/my-project copilot auth login --device
```

Follow the device-flow prompts. Credentials are saved to host-side volumes and reused on future runs.

### 3. Use Copilot

```bash
./run.sh fponzi-copilot ~/my-project copilot --banner
./run.sh fponzi-copilot ~/my-project copilot suggest "write a bash script that finds large files"
```

If you omit the command, it defaults to `copilot --banner`:

```bash
./run.sh fponzi-copilot ~/my-project
```

## How It Works

`run.sh` starts a container with three bind-mounts:

| Host path | Container path | Purpose |
|-----------|---------------|---------|
| Your project directory | `/work` | Working directory |
| `~/.config/gh-copilot` | `/home/appuser/.config/gh` | GitHub CLI auth tokens |
| `~/.config/github-copilot-cli-docker` | `/home/appuser/.config/github-copilot-cli` | Copilot CLI auth state |

On startup, the entrypoint remaps the container user's UID/GID to match yours (`id -u` / `id -g`), so all files written to mounted volumes have correct ownership on the host.

## Configuration

### Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `HOST_GH_CONFIG` | `~/.config/gh-copilot` | Host directory for GitHub CLI config |
| `HOST_COPILOT_CONFIG` | `~/.config/github-copilot-cli-docker` | Host directory for Copilot CLI config |
| `COPILOT_VERSION` | `latest` | Copilot CLI version to install at build time |

### Examples

```bash
# Build with a specific copilot version
COPILOT_VERSION=1.0.5 ./build.sh my-copilot

# Use custom config directories
HOST_GH_CONFIG=~/my-gh-config HOST_COPILOT_CONFIG=~/my-copilot-config \
  ./run.sh my-copilot ~/project

# Pass extra commands
./run.sh fponzi-copilot ~/project gh auth status
./run.sh fponzi-copilot ~/project bash   # drop into a shell
```

## Files

| File | Description |
|------|-------------|
| `Dockerfile` | Image definition: Node.js + gh + Copilot CLI |
| `entrypoint.sh` | UID/GID remapping, then drops to non-root user |
| `build.sh` | `docker build` wrapper |
| `run.sh` | `docker run` wrapper with proper mounts |
| `docker.sh` | Optional: installs Docker Engine on Ubuntu |

## Troubleshooting

**"Permission denied" or root-owned files**
Make sure you're using `./run.sh` (which passes `PUID`/`PGID`). If you ran without it, fix ownership: `sudo chown -R $(id -u):$(id -g) ~/.config/gh-copilot ~/.config/github-copilot-cli-docker`

**Need to re-authenticate every time**
The Copilot CLI stores tokens in `~/.config/github-copilot-cli/`. Verify `HOST_COPILOT_CONFIG` points to a persistent directory and that the mount is correct.

**Container user conflicts**
The entrypoint handles UID/GID collisions gracefully. If you still have issues, check `docker run` isn't overriding the entrypoint.
