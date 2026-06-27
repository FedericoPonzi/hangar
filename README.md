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
./build.sh                         # latest copilot version
./build.sh 1.2.3                   # specific version
```

Re-run `build.sh` at any time to update Copilot CLI and other packages to the latest versions.

### 2. Authenticate (first time only)

```bash
./run.sh ~/my-project copilot auth login --device
```

Follow the device-flow prompts. Credentials are saved to host-side volumes and reused on future runs.

### 3. Use Copilot

```bash
./run.sh ~/my-project
./run.sh ~/my-project copilot suggest "write a bash script that finds large files"
```

If you omit the command, it defaults to:

```bash
copilot --banner
```

Without arguments, it uses the current directory:

```bash
./run.sh
```

### 4. (Optional) Create a shell alias

Add to your `~/.bashrc` or `~/.bash_aliases`:

```bash
alias copilot-wrapper='/absolute/path/to/run.sh'
```

Then reload with `source ~/.bashrc`. Now you can run from any directory:

```bash
copilot-wrapper                        # uses current directory
copilot-wrapper ~/my-project           # uses specific directory
```

## How It Works

`run.sh` starts a container with two bind-mounts:

| Host path | Container path | Purpose |
|-----------|---------------|---------|
| Your project directory | `/work/<project-folder>` | Working directory |
| `~/dev/copilot_config` | `/home/appuser/.copilot` | Copilot CLI auth & config |

On startup, the entrypoint remaps the container user's UID/GID to match yours (`id -u` / `id -g`), so all files written to mounted volumes have correct ownership on the host.

## Clipboard (copy to host clipboard)

Copying from Copilot to your **host** clipboard works by forwarding your host display
into the container. Copilot CLI's clipboard backend is native and connects to an X11
(or XWayland) display server; a bare container has none, so the copy silently fails.

On Linux, `run.sh` automatically forwards the X11 display when `DISPLAY` is set:

- mounts the X11 socket (`/tmp/.X11-unix`) and passes `DISPLAY`, and
- generates a hostname-independent `Xauthority` cookie (via `xauth`) so the X server
  accepts connections from inside the container.

This works on both pure X11 sessions and Wayland sessions that run **XWayland** (the
default on Ubuntu GNOME — `DISPLAY` is set to e.g. `:0`). The X11 clipboard is bridged to
the Wayland clipboard by your compositor, so the copied text lands in your normal clipboard.

Requirements / notes:

- `xauth` must be installed on the host (it usually is: `sudo apt install xauth`). If it's
  missing, run `xhost +local:` on the host once per session as a fallback.
- Terminals that natively honor the [OSC 52 escape sequence](https://chromium.googlesource.com/apps/libapps/+/HEAD/hterm/doc/ControlSequences.md#osc-52)
  (iTerm2, WezTerm, kitty, Ghostty, Alacritty, Windows Terminal, …) also work without
  display forwarding, since Copilot emits OSC 52 too. Note that **GNOME VTE terminals
  (GNOME Terminal, Terminator, Tilix) do not honor OSC 52** — display forwarding is what
  makes copy work there.

This covers copy **out** of Copilot. Pasting host-copied text **into** Copilot uses your
terminal's normal paste (e.g. <kbd>Ctrl/Cmd+Shift+V</kbd>) and needs no special setup.

## Configuration

### Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `HOST_COPILOT_HOME` | `~/dev/copilot_config` | Host directory for Copilot CLI auth & config |
| `COPILOT_VERSION` | `latest` | Copilot CLI version to install at build time |

### Examples

```bash
# Build with a specific copilot version
COPILOT_VERSION=1.0.5 ./build.sh

# Use custom config directory
HOST_COPILOT_HOME=~/my-copilot-config \
  ./run.sh ~/project

# Pass extra commands
./run.sh ~/project bash   # drop into a shell
```

## Files

| File | Description |
|------|-------------|
| `Dockerfile` | Image definition: Node.js + gh + Copilot CLI |
| `entrypoint.sh` | UID/GID remapping, then drops to non-root user  |
| `build.sh` | `docker build` wrapper |
| `run.sh` | `docker run` wrapper with proper mounts |
| `docker.sh` | Optional: installs Docker Engine on Ubuntu |

## Godot Integration

Use Copilot CLI with Godot projects via the [Godot MCP server](https://github.com/Coding-Solo/godot-mcp). Copilot can launch the editor, run scenes, capture errors, and manage your project.

See [`godot/README.md`](godot/README.md) for full setup instructions. Quick version:

```bash
# One-time: install MCP deps and register the godot server with Copilot
./godot/install-mcp.sh

# Start the MCP server on the host (leave running)
./godot/start-mcp.sh    # defaults to /opt/godot/godot

# Run Copilot with your Godot project
./run.sh ~/dev/my-godot-project
```

## Troubleshooting

**"Permission denied" or root-owned files**
Make sure you're using `./run.sh` (which passes `PUID`/`PGID`). If you ran without it, fix ownership: `sudo chown -R $(id -u):$(id -g) ~/dev/copilot_config`

**Need to re-authenticate every time**
The Copilot CLI stores tokens in `~/.copilot/config.json`. Verify `HOST_COPILOT_HOME` points to a persistent directory and that the mount is correct.

**Container user conflicts**
The entrypoint handles UID/GID collisions gracefully. If you still have issues, check `docker run` isn't overriding the entrypoint.

**Copy to clipboard does nothing**
Copy-out forwards your X11/XWayland display into the container (handled by `run.sh`). Make sure `DISPLAY` is set on the host and `xauth` is installed (`sudo apt install xauth`); if `xauth` is missing, run `xhost +local:` once. See [Clipboard](#clipboard-copy-to-host-clipboard).
