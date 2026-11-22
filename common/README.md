# Shared host utilities

## Clipboard bridge

[`clipboard/`](clipboard) lets the agent copy text to your host clipboard
without any display access. Both wrappers use it:

- `clip-bridge.py` runs on the host, listens on a unix socket, and pipes what it
  receives into `wl-copy` (or `xclip`/`xsel`).
- `clip-shim` is installed as `xclip` inside the container or VM. It forwards
  stdin to the bridge over a unix socket (`COPILOT_CLIP_SOCK`, Docker) or over
  vsock (`COPILOT_CLIP_VSOCK=<cid>:<port>`, Firecracker).

The channel is one-way: the agent can set the clipboard, never read it.

## Agent harnesses

[`harness.sh`](harness.sh) defines the agent CLIs the wrappers can run (`copilot`,
`claude`, `gemini`, `codex`): the npm package, the state directory under `$HOME`,
the default command and any env needed to keep state in that directory. To add a
harness, add a case there and its npm package to the `toolchain` stage in
[`Dockerfile`](Dockerfile). The wrapper build scripts select the `v1` container
or `v2` microVM target, keeping runtime-specific packages and setup separate.

## Project mounts, worktrees and the git check

[`project.sh`](project.sh) (sourced by both `run.sh`) creates and cleans up `-w`
worktrees and runs [`git-guard.py`](git-guard.py), which snapshots `.git` config
and hooks at launch and reports changes at exit. `sandbox_path_ok` in
`harness.sh` refuses project paths that would shadow the sandbox's own dirs.
Their tests:

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s common/tests -v
```

## Docker Engine on Ubuntu

Both runtime implementations use Docker to build their images. If Docker is not
already installed, this optional helper installs Docker Engine from Docker's
official Ubuntu repository:

```bash
# From the repository root, as your normal user:
./common/install-docker-ubuntu.sh
```

The script uses `sudo` to remove conflicting Docker packages, configure the
package repository, install Docker, start its service, and add your user to the
`docker` group. That group grants privileged access to the host through Docker.
It also runs a `hello-world` container. Review the script before running it.

It starts Docker now but does not explicitly enable it at boot. Group membership
changes require a new login or `newgrp docker`. For other operating systems,
install Docker using the appropriate platform instructions.

After setup, follow the [Docker](../v1-docker/README.md) or
[Firecracker](../v2-vmm/README.md) README. This installer is never invoked
automatically by either wrapper.
