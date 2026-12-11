# v1-docker: Docker container

Runs the agent in a Docker container with your project bind-mounted. Commands
below run from `v1-docker/`.

## Requirements

Docker Engine, usable without `sudo` (`docker ps` works). On Ubuntu you can use
[`../common/install-docker-ubuntu.sh`](../common/README.md#docker-engine-on-ubuntu).

## Use

```bash
./build.sh                                        # build the image
./run.sh ~/my-project copilot auth login --device # first time: log in
./run.sh ~/my-project                             # start Copilot
```

Rebuild after changing `COPILOT_VERSION` or [`common/Dockerfile`](../common/Dockerfile).
Usage and settings (`HARNESS`, `AGENT_CONFIG_DIR`, `COPILOT_VERSION`) are described
in the [main README](../README.md); `HOST_COPILOT_HOME` also works for Copilot.

The clipboard bridge runs on the host, and the container gets an `xclip`
stand-in that can only *set* the clipboard, with no display access. Paste with
your terminal as usual.

## Troubleshooting

- **Root-owned files in your project or config:** always launch through `./run.sh`;
  fix with `sudo chown -R $(id -u):$(id -g) ~/dev/copilot_config`.
- **Asked to log in every time:** check that `AGENT_CONFIG_DIR` points at a
  persistent directory.
- **Copy does nothing:** install `wl-clipboard` (Wayland) or `xclip`/`xsel` (X11).

## Tests

Unit tests for `run.sh` use a fake `docker`, so nothing is started. From the
repository root:

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s v1-docker/tests -v
```
