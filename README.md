# Copilot Wrapper

Run an AI coding agent CLI (GitHub Copilot by default, or Claude Code, Gemini CLI
or Codex) in an isolated development environment, with tools and authentication
kept separate from your host installation. This repository
contains two implementations and optional host-side MCP integrations.

| Implementation | Runtime | Project access | Requirements |
|----------------|---------|----------------|--------------|
| [v1 Docker](v1-docker/README.md) | Docker container | Bind mount | Docker Engine |
| [v2 VMM](v2-vmm/README.md) | Firecracker microVM with a separate guest kernel | NFS live mount | Linux, accessible KVM, Docker for builds, NFS server (`doctor.sh --fix` sets up the rest) |

V1 is the simpler starting point. V2 gives each run its own guest kernel and
network stack, at the cost of KVM and a one-time host setup. Both keep the
agent's state in a live-mounted host directory and return the agent's exit status.
Both implementations give the agent writable access to the project you pass;
neither is a backup or a disposable copy of your working tree.

## Quick start

Run these commands from the repository root, replacing `~/my-project` with your
project directory.

### Docker

```bash
./v1-docker/build.sh
./v1-docker/run.sh ~/my-project copilot auth login --device
./v1-docker/run.sh ~/my-project
```

See the [Docker README](v1-docker/README.md) for configuration, clipboard support,
and troubleshooting.

### Firecracker microVM

See the [v2 requirements and setup](v2-vmm/README.md). `doctor.sh` checks the
host (KVM, tools, Firecracker, rootfs, helper, network, NFS); with `--fix` it also
sets up the missing parts, including the passwordless helper, so later runs never
prompt for `sudo`:

```bash
./v2-vmm/doctor.sh --fix              # checks the host and sets everything up
./v2-vmm/run.sh ~/my-project copilot auth login --device
./v2-vmm/run.sh ~/my-project
```

The optional [Ubuntu Docker installer](common/README.md) can install Docker for
either implementation. It is a host administration script, not part of normal
wrapper startup.

## Repository layout

| Directory | Purpose |
|-----------|---------|
| [`v1-docker/`](v1-docker/README.md) | Docker image and launcher |
| [`v2-vmm/`](v2-vmm/README.md) | Firecracker image, launcher, and host network/NFS helpers |
| [`mcps/`](mcps/README.md) | Optional MCP integrations, currently Godot with runtime-specific setup |
| [`common/`](common/README.md) | Shared clipboard bridge, agent definitions and host setup utilities |

Copilot is the default agent. Both versions can also run Claude Code, Gemini CLI
or Codex: set `HARNESS`, e.g. `HARNESS=claude ./v2-vmm/run.sh ~/project`.

## Migrating existing commands

The old paths have moved; there are no compatibility shims:

| Previous path | New path |
|---------------|----------|
| Root `build.sh`, `run.sh`, and Docker helpers | `v1-docker/` |
| `copilot-wrapper-v2/` | `v2-vmm/` |
| `godot/` | `mcps/godot/v1-docker/` |
| `copilot-wrapper-v2/godot/` | `mcps/godot/v2-vmm/` |
| `docker.sh` | `common/install-docker-ubuntu.sh` |

Update aliases and automation to use the new paths, for example:

```bash
alias copilot-wrapper='/absolute/path/to/copilot-wrapper/v1-docker/run.sh'
alias copilot-vm='/absolute/path/to/copilot-wrapper/v2-vmm/run.sh'
```

Image tags, environment variable names, and the default host config directory
(`~/dev/copilot_config`) are unchanged. V2's existing host runtime identifiers
(such as `/run/copilot-wrapper-v2`) are also unchanged.
