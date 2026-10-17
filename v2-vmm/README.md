# Copilot CLI in a Firecracker microVM (v2)

Run the [GitHub Copilot CLI](https://docs.github.com/en/copilot/how-tos/copilot-cli/cli-getting-started)
inside a lightweight [Firecracker](https://firecracker-microvm.github.io/) microVM
instead of a Docker container (v1). Nothing is installed on the host and you never
log in to GitHub on the host. Your project is **live-mounted** over NFS, so edits
Copilot makes in the VM land on the host immediately (and vice-versa).

## Requirements

Linux + KVM only (Firecracker needs `/dev/kvm`).

| Need | Get it |
|------|--------|
| **KVM** | `ls -l /dev/kvm` must exist; add yourself with `sudo usermod -aG kvm $USER` then re-login. On a cloud VM, enable nested virtualization. |
| **Docker** | Used by `build.sh` to assemble the rootfs. |
| **Packages** | `sudo apt-get install -y e2fsprogs iproute2 iptables rsync util-linux nfs-kernel-server curl tar` |

> No `/dev/kvm`? Firecracker can't boot — use the
> [v1 Docker version](../v1-docker/README.md), or enable nested virtualization.

Both versions use Docker for image builds. If needed, an optional
[Ubuntu Docker installer](../common/README.md) is available.

## Overview

- `build.sh` assembles a toolchain (Node, gh, git, Copilot, Java/Python/Rust) into
  a bootable `rootfs.ext4`; `vm-init.sh` is its init (PID 1).
- `install-firecracker.sh` fetches the `firecracker` binary + matching kernel.
- `setup-net.sh` creates a bridge + tap pool + NAT so VMs reach the internet.
- `setup-nfs.sh` starts an NFS server. Each `run.sh` exports **only the project you
  pass, only to that VM's IP**, then unexports on exit — nothing else is shared.
- `run.sh` boots one microVM per run, runs Copilot on the console, and reboots the
  guest on exit (which makes Firecracker exit and hands your terminal back).
- Inside the VM, Copilot can install extra packages on demand with **passwordless
  `sudo` restricted to `apt`/`apt-get`** (`sudo apt-get update && sudo apt-get
  install -y <pkg>`). These installs live only in the running VM and are gone once
  it powers off — bake anything permanent into the rootfs via the `Dockerfile` +
  `./build.sh`.

Bridge/tap/NAT rules, per-run exports, and `/run` markers are runtime state;
the next run re-provisions missing setup after a reboot. Installed host packages
and NFS service enablement persist. Teardown scripts do not uninstall or disable
the NFS service.

## Usage

All commands in this README run from `v2-vmm/`:

```bash
cd v2-vmm   # from the repository root
```

**One command does everything:**

```bash
./run.sh .
```

On first use `run.sh` auto-provisions whatever is missing — fetches Firecracker +
kernel, builds the rootfs, sets up networking and NFS (prompts for `sudo`) — then
boots. Later runs skip all of that and boot immediately. Networking + NFS are left
up between runs (they clear on reboot).

**First-time auth** (device flow, inside the VM):

```bash
./run.sh ~/my-project copilot auth login --device
```

Credentials persist in `~/dev/copilot_config/` and are reused on future runs.

**Everyday use:**

```bash
./run.sh ~/my-project            # opens Copilot in that project
./run.sh                         # uses the current directory
```

Exit Copilot (or `exit` a shell) to return — the VM reboots and Firecracker exits
cleanly. If the console ever wedges, from another terminal run `./stop.sh` (or
`./stop.sh <slot>`).

**Optional alias:**

```bash
alias copilot-vm='/abs/path/to/copilot-wrapper/v2-vmm/run.sh'
```

### Common environment variables

| Variable | Default | Description |
|----------|---------|-------------|
| `COPILOT_VERSION` | `latest` | Copilot CLI version (or `./build.sh <version>`). |
| `ROOTFS_SIZE_MB` | `6144` | Rootfs image size (build time). |
| `HOST_COPILOT_DIR` | `~/dev/copilot_config` | Host dir holding Copilot auth/config. |
| `VCPUS` / `MEM_MIB` | `2` / `2048` | Guest CPU / memory. |
| `TAP_POOL_SIZE` | `8` | Max concurrent VMs (must match `setup-net.sh`). |
| `QUIET` | `1` | Hide kernel/Firecracker boot spam (`QUIET=0` for verbose). |
| `CONFIG_READONLY` | `1` | Skip writing auth/config back when already logged in (auth/login commands and first login always persist). |
| `AUTO_TEARDOWN` | off | Tear down networking + NFS when the last VM exits, instead of leaving them up. |
| `NO_AUTO_SETUP` | unset | Don't auto-run install/build/setup; manage each step yourself. |

To update a component, delete its output and re-run (e.g. `rm rootfs.ext4`, or
`rm firecracker vmlinux`). Tear down host setup with `sudo ./teardown-net.sh` and
`sudo ./teardown-nfs.sh`.

## Godot (optional)

To give the in-VM Copilot full [Godot](https://godotengine.org/) MCP tools
(launch editor, run scenes, read errors, edit scenes), see
[the v2 Godot integration](../mcps/godot/v2-vmm/README.md): from `v2-vmm/`, run
`../mcps/godot/v2-vmm/install-mcp.sh` once, then
`../mcps/godot/v2-vmm/start-mcp.sh` on the host while you use `run.sh`.
