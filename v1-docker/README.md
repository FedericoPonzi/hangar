# Agent CLIs in Docker (v1)

A containerized [GitHub Copilot CLI](https://docs.github.com/en/copilot/how-tos/copilot-cli/cli-getting-started) environment (Claude Code, Gemini CLI and Codex are included too; see `HARNESS`). Authenticate once inside the container and the credentials persist across runs — no login needed on the host.

## What's Inside

- **Node.js 20** (slim) with `@github/copilot`, `@anthropic-ai/claude-code`, `@google/gemini-cli` and `@openai/codex` installed globally
- **GitHub CLI** (`gh`) for authentication
- **Git** for version control
- Runs as a **non-root user** with UID/GID mapped to your host user, so files created in mounted directories have correct ownership
- The agent can install extra packages on demand with **passwordless `sudo` restricted to `apt`/`apt-get`** (e.g. `sudo apt-get update && sudo apt-get install -y <pkg>`). These installs are ephemeral and are lost when the container is removed.

## Quick Start

Commands in this README run from `v1-docker/` unless stated otherwise:

```bash
cd v1-docker   # from the repository root
```

Docker Engine must already be installed. An optional
[Ubuntu installer](../common/README.md) is available in `common/`.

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

**Other agents:** the image also ships Claude Code, Gemini CLI and Codex. Pick one
with `HARNESS`; each keeps its own auth/state in `~/dev/<harness>_config/`:

```bash
HARNESS=claude ./run.sh ~/my-project     # also: gemini, codex (default: copilot)
```

### 4. (Optional) Create a shell alias

Add to your `~/.bashrc` or `~/.bash_aliases`:

```bash
alias copilot-wrapper='/absolute/path/to/copilot-wrapper/v1-docker/run.sh'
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
| `~/dev/<harness>_config` | `/home/appuser/.<harness>` | Agent auth & config (`~/dev/copilot_config` → `.copilot` by default) |

On startup, the entrypoint remaps the container user's UID/GID to match yours (`id -u` / `id -g`), so all files written to mounted volumes have correct ownership on the host.

## Clipboard (copy to host clipboard)

Copying from Copilot to your **host** clipboard works through a small **clipboard bridge**.
Copilot CLI's clipboard backend needs an X11/Wayland display, which a container doesn't
have. Rather than expose your display to the container (which would also let it read the
clipboard, snoop keystrokes, and screenshot), the wrapper opens only a one-way
"set clipboard text" channel:

```
copilot (container)  ──spawn──>  xclip shim  ──unix socket──>  host bridge  ──>  wl-copy
```

- A tiny `xclip` shim ([`clip-shim`](../common/clipboard/clip-shim)) is mounted into the container. Copilot
  invokes it to copy; it forwards the text over a bind-mounted unix socket. The container
  gets **no display access** — the socket can only set the clipboard, nothing else.
- A host-side daemon ([`clip-bridge.py`](../common/clipboard/clip-bridge.py)) listens on that socket and pipes
  whatever it receives into your real clipboard tool (`wl-copy`, falling back to
  `xclip`/`xsel`).

`run.sh` starts the bridge automatically on first use and **reuses** it afterwards (a
per-user daemon guarded by an `flock`; it forks per connection, so multiple
`copilot-wrapper` instances copying at once all work). It is **shut down automatically
once the last `copilot-wrapper` exits**. No systemd unit, no manual setup.

Requirements / notes:

- A host clipboard tool is required. On Wayland install **wl-clipboard**
  (`sudo apt install wl-clipboard`); on X11 `xclip` or `xsel` works. If none is found,
  `run.sh` prints a hint and copy is simply disabled (nothing else breaks).
- The bridge listens on a `0600` socket in `$XDG_RUNTIME_DIR` (your user only).
- Terminals that natively honor the [OSC 52 escape sequence](https://chromium.googlesource.com/apps/libapps/+/HEAD/hterm/doc/ControlSequences.md#osc-52)
  (iTerm2, WezTerm, kitty, Ghostty, Alacritty, Windows Terminal, …) also copy without the
  bridge, since Copilot emits OSC 52 too. **GNOME VTE terminals (GNOME Terminal, Terminator,
  Tilix) ignore OSC 52**, which is why the bridge is the reliable path there.

This covers copy **out** of Copilot. Pasting host-copied text **into** Copilot uses your
terminal's normal paste (e.g. <kbd>Ctrl/Cmd+Shift+V</kbd>) and needs no special setup.

## Configuration

### Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `HARNESS` | `copilot` | Agent CLI to run: `copilot`, `claude`, `gemini` or `codex` |
| `AGENT_CONFIG_DIR` | `~/dev/<harness>_config` | Host directory for the agent's auth & config |
| `HOST_COPILOT_HOME` | `~/dev/copilot_config` | Older name for `AGENT_CONFIG_DIR`, Copilot only |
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
| `Dockerfile` | Image definition: Node.js + gh + agent CLIs |
| `entrypoint.sh` | UID/GID remapping, then drops to non-root user  |
| `build.sh` | `docker build` wrapper |
| `run.sh` | `docker run` wrapper with proper mounts |
| [`../common/clipboard/clip-bridge.py`](../common/clipboard/clip-bridge.py) | Host-side clipboard bridge daemon (started by `run.sh`) |
| [`../common/clipboard/clip-shim`](../common/clipboard/clip-shim) | In-container `xclip` replacement that forwards copies to the bridge |
| [`../common/install-docker-ubuntu.sh`](../common/install-docker-ubuntu.sh) | Optional: installs Docker Engine on Ubuntu |

## Godot Integration

Use Copilot CLI with Godot projects via the [Godot MCP server](https://github.com/Coding-Solo/godot-mcp). Copilot can launch the editor, run scenes, capture errors, and manage your project.

See the [Docker Godot integration](../mcps/godot/v1-docker/README.md) for full
setup instructions. Quick version (from `v1-docker/`):

```bash
# One-time: install MCP deps and register the godot server with Copilot
../mcps/godot/v1-docker/install-mcp.sh

# Start the MCP server on the host (leave running)
../mcps/godot/v1-docker/start-mcp.sh    # defaults to /opt/godot/godot

# Run Copilot with your Godot project
./run.sh ~/dev/my-godot-project
```

## Tests

Launcher tests use a fake `docker` (no Docker daemon or image needed). From the
repository root:

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s v1-docker/tests -v
```

## Troubleshooting

**"Permission denied" or root-owned files**
Make sure you're using `./run.sh` (which passes `PUID`/`PGID`). If you ran without it, fix ownership: `sudo chown -R $(id -u):$(id -g) ~/dev/copilot_config`

**Need to re-authenticate every time**
The Copilot CLI stores tokens in `~/.copilot/config.json`. Verify `HOST_COPILOT_HOME` points to a persistent directory and that the mount is correct.

**Container user conflicts**
The entrypoint handles UID/GID collisions gracefully. If you still have issues, check `docker run` isn't overriding the entrypoint.

**Copy to clipboard does nothing**
Copy-out uses a host-side clipboard bridge (started automatically by `run.sh`). Make sure a
host clipboard tool is installed — on Wayland: `sudo apt install wl-clipboard`; on X11:
`xclip` or `xsel`. See [Clipboard](#clipboard-copy-to-host-clipboard).
