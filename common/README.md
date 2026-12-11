# Shared code

## Clipboard bridge

[`clipboard/`](clipboard) lets the agent copy text to your host clipboard
without display access. The channel is one-way: the agent can set the
clipboard, never read it.

- `clip-bridge.py` runs on the host and pipes what it receives into `wl-copy`
  (or `xclip`/`xsel`).
- `clip-shim` is installed as `xclip` in the sandbox and forwards stdin to the
  bridge over a unix socket (`COPILOT_CLIP_SOCK`, Docker) or vsock
  (`COPILOT_CLIP_VSOCK=<cid>:<port>`, Firecracker).

## Agent harnesses

[`harness.sh`](harness.sh) defines each agent (`copilot`, `claude`, `gemini`,
`codex`): its npm package, state directory, default command and environment. To
add one, add a case there and its package to the `toolchain` stage of
[`Dockerfile`](Dockerfile), which builds both the `v1` and `v2` images.

## Project mounts, worktrees and the git check

[`project.sh`](project.sh), sourced by both `run.sh` scripts, manages `-w`
worktrees and runs [`git-guard.py`](git-guard.py), which snapshots `.git` config
and hooks at launch and reports changes at exit. `sandbox_path_ok` in
`harness.sh` rejects project paths that would shadow the sandbox's own
directories. Tests:

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s common/tests -v
```

## Docker Engine on Ubuntu

An optional helper that installs Docker Engine from Docker's official
repository. Neither sandbox runs it automatically. Review it first, then from
the repository root, as your normal user:

```bash
./common/install-docker-ubuntu.sh
```

It uses `sudo` to replace conflicting packages, install and start Docker, and
add you to the `docker` group (which grants root-equivalent access to the host),
then runs `hello-world`. Log in again or run `newgrp docker` for the group to
apply. Docker isn't explicitly enabled at boot.
