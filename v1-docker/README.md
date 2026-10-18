# v1-docker: agent CLIs in a Docker container

Runs Copilot CLI (or Claude Code, Gemini CLI, Codex) in a container with your
project bind-mounted. Commands below run from `v1-docker/`.

## What you need

- Docker Engine, usable without `sudo` (`docker ps` works). On Ubuntu you can use
  [`../common/install-docker-ubuntu.sh`](../common/README.md).

## Get started

```bash
./build.sh                                        # build the image (re-run to update the CLIs)
./run.sh ~/my-project copilot auth login --device # first time: log in
./run.sh ~/my-project                             # start Copilot in that project
```

Usage, project path, worktrees, the git check, config dir, extra packages, clipboard
and versions work as described in the [main README](../README.md).

## Settings

`HARNESS`, `AGENT_CONFIG_DIR` and `COPILOT_VERSION` are described in the
[main README](../README.md); `HOST_COPILOT_HOME` also works for Copilot.

## Clipboard

`run.sh` starts [`clip-bridge.py`](../common/clipboard/clip-bridge.py) on the
host and mounts an `xclip` stand-in into the container that can only *set* the
clipboard — the container gets no display access. Pasting uses your terminal's
normal paste.

## Troubleshooting

- **Root-owned files in your project or config:** always launch through `./run.sh`;
  fix with `sudo chown -R $(id -u):$(id -g) ~/dev/copilot_config`.
- **Asked to log in every time:** check `AGENT_CONFIG_DIR` points at a directory that persists.
- **Copy does nothing:** install `wl-clipboard` (Wayland) or `xclip`/`xsel` (X11).

## Tests

Unit tests for `run.sh` (arguments, mounts, agent selection). They use a fake
`docker`, so nothing is started. From the repository root:

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s v1-docker/tests -v
```
