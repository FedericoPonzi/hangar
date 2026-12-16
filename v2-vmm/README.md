# v2-vmm: Firecracker microVM

Runs the agent in a [Firecracker](https://firecracker-microvm.github.io/)
microVM with its own kernel, network and disk. Your project and the agent config
are live-mounted over NFS, exported only to that VM. Commands below run from
`v2-vmm/`.

## Requirements

- **Linux with KVM:** `/dev/kvm` must be usable by you
  (`sudo usermod -aG kvm $USER`, then log in again). On a cloud VM, enable nested
  virtualization. No KVM? Use [v1-docker](../v1-docker/README.md).
- **Docker**, to build the VM image (on Ubuntu:
  [`../common/install-docker-ubuntu.sh`](../common/README.md#docker-engine-on-ubuntu)).
- **Packages:** `sudo apt-get install -y e2fsprogs iproute2 iptables util-linux nfs-kernel-server curl tar python3`

## Setup (once)

```bash
./doctor.sh          # show what's ready and what's missing
./doctor.sh --fix    # set everything up (asks for sudo)
```

`--fix` downloads Firecracker and its kernel, builds the VM image
(`rootfs.ext4`), sets up the VM network and NFS server, and installs `vmm-priv`,
a small root-owned helper that is the only thing allowed to run without a
password. From then on `run.sh` never prompts, even after a reboot, when it
recreates the network and NFS setup itself. Anything `--fix` can't do (KVM,
packages) is reported with the command to run.

## Use

```bash
./run.sh ~/my-project copilot auth login --device   # first time: log in
./run.sh ~/my-project                               # start Copilot
```

Options shared with v1 are described in the [main README](../README.md).

- Exiting the agent shuts the VM down; `run.sh` exits with the command's status.
- A stuck VM: run `./stop.sh` from another terminal.
- Agents whose login needs a browser callback on `localhost` may need their
  device-code or paste-the-code login.
- `host.docker.internal` reaches host services listening on `172.16.0.1` (or
  `0.0.0.0`).
- Vim is installed for Copilot's Ctrl+G prompt editor.
- Changes outside your project and config (installed packages, Copilot
  self-updates) are discarded on exit. Run `./build.sh` to change the image.

## Network isolation

VMs can reach the public IPv4 internet, but the host firewall blocks private
networks (home LAN, VPNs), link-local and cloud metadata addresses,
shared-address space, multicast, networks directly connected to the host, and
all IPv6 to the host or out of the VM bridge.

The host is reachable only at `172.16.0.1` (`host.docker.internal`, including
NFS and host MCP servers) and at TCP `172.17.0.1:5555` for an Android emulator.
VMs on the shared bridge aren't isolated from each other, and the rules don't
stop uploads to the internet or a host service that proxies traffic.

`run.sh` and `doctor.sh --fix` install the rules. If your host's networks
change, rerun `sudo ./setup-net.sh`. Keep these rules when changing the host
firewall; flushing them removes the protection.

## Android emulator

Expose the emulator's `adbd` on the host at `172.17.0.1:5555`, accepting
connections from the VM subnet `172.16.0.0/24` (a listener on `127.0.0.1` only
won't work). The host ADB server on `5037` stays blocked; don't expose it.
Inside the VM:

```bash
adb connect 172.17.0.1:5555
adb -s 172.17.0.1:5555 shell getprop ro.product.model
adb -s 172.17.0.1:5555 exec-out screencap -p > emulator.png
```

Save screenshots inside the project so they survive the VM exiting.

## Running several VMs

Up to 8 VMs can run at once; allow more with `TAP_POOL_SIZE=16 ./doctor.sh --fix`.
Each gets `MEM_MIB` (8 GiB by default) of RAM. A guest doesn't give RAM back
while it runs, so all running VMs share one memory budget (`VMM_MEM_BUDGET_MIB`):
a launch whose `MEM_MIB` would push the total over it is refused before
anything is set up. Use a smaller `MEM_MIB` for light sessions to fit more VMs.

Each Firecracker also runs in a systemd user scope under
`copilot_wrapper_v2.slice`, capped just above the budget, so VMs that outgrow it
are throttled or killed instead of freezing the desktop. Check usage with
`systemctl --user status copilot_wrapper_v2.slice`. Without a systemd user
session (or its memory controller) the VM still boots, with a warning.

Copilot's history database (`session-store.db`) can't be shared over NFS, so
each VM works on a private copy that is merged back when it exits. A VM's
sessions show up in the others' `/resume` once it exits. If a VM is killed, the
next launch merges what it left behind. Ctrl+C during a merge cancels it safely
and keeps the private copy for the next launch.

Don't run v1-docker, or Copilot directly on the host, on the same config
directory while VMs are running: SQLite locking doesn't work between the host
and a VM, and overlapping writes can corrupt the database.

### Repairing corrupt history

Close **all** Hangar and host Copilot sessions, then run on the host, without
`sudo`, from the repository root:

```bash
python3 v2-vmm/repair.py --config-dir ~/dev/copilot_config --salvage-conflicts
```

It backs up the databases, rebuilds them, and installs the repaired copies only
after integrity checks pass. Keep the printed `history-repair-*` directory until
you've checked your history. `--salvage-conflicts` archives rejected records in
`conflicts.db`; omit it to abort on conflicts instead. Recovery is best effort.

Unreadable pages need a SQLite CLI with
[`.recover`](https://www.sqlite.org/recovery.html) support (some distro builds
lack it); pick one with `--sqlite3 /path/to/sqlite3`.

## Settings

| Variable | Default | |
|----------|---------|-|
| `HARNESS`, `AGENT_CONFIG_DIR`, `COPILOT_VERSION` | | See the [main README](../README.md); `HOST_COPILOT_HOME` also works for Copilot |
| `VCPUS` / `MEM_MIB` | `6` / `8192` | VM CPUs and memory in MiB |
| `VMM_MEM_BUDGET_MIB` | host RAM minus the larger of 4 GiB or 25% | Total `MEM_MIB` all running VMs may reserve |
| `VMM_CGROUP` | `1` | `0` runs Firecracker outside the capped systemd slice |
| `SCRATCH_MB` | `8192` | Writable space in the VM on top of the image, discarded on exit |
| `TAP_POOL_SIZE` | `8` | VMs that can run at once (applied by `doctor.sh --fix`) |
| `QUIET` | `1` | `0` shows kernel and Firecracker boot output |
| `CLIPBOARD` | `1` | `0` stops the VM from copying to your clipboard |
| `VMM_TIMING` | off | `1` prints how long each launch step took |
| `AUTO_TEARDOWN` | off | `1` removes the network and NFS exports when the last VM exits |

## Updating and removing

- Rebuild the image: `./build.sh` (running VMs keep the old one).
- After pulling changes: `./doctor.sh --fix` rebuilds the image or reinstalls
  the helper if needed; `run.sh` also tells you.
- Remove the helper: `sudo ./install-privileged.sh --uninstall`. Remove the
  network and NFS setup: `sudo ./teardown-net.sh && sudo ./teardown-nfs.sh`.

## Tests

Run from the repository root.

```bash
# Launcher and guest logic with fakes: no VM, sudo or NFS.
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s v2-vmm/tests -v

# Real VMs with temporary projects and configs. Run ./v2-vmm/doctor.sh --fix
# first, and don't start other VMs meanwhile.
VMM_HOST_SMOKE=1 PYTHONDONTWRITEBYTECODE=1 \
  python3 -m unittest discover -s v2-vmm/tests -p 'test_host_*.py' -v

# LAN firewall in temporary network namespaces. Needs root, but no VM or real
# LAN traffic, and leaves the host's network untouched.
sudo env VMM_NETWORK_TEST=1 PYTHONDONTWRITEBYTECODE=1 \
  python3 -m unittest discover -s v2-vmm/tests -p test_host_network.py -v
```

A failing smoke test keeps its files and prints their path and a command to stop
its VM.
