# v2-vmm: agent CLIs in a Firecracker microVM

Runs Copilot CLI (or Claude Code, Gemini CLI, Codex) in a
[Firecracker](https://firecracker-microvm.github.io/) microVM: its own kernel,
network and disk. Your project and the agent's config directory are live-mounted
into the VM over NFS, exported only to that VM, so edits show up on both sides
immediately. Commands below run from `v2-vmm/`.

## What you need

- **Linux with KVM:** `/dev/kvm` must exist and be usable by you
  (`sudo usermod -aG kvm $USER`, then log in again). On a cloud VM, enable nested
  virtualization. No KVM? Use [v1-docker](../v1-docker/README.md).
- **Docker**, to build the VM image (on Ubuntu:
  [`../common/install-docker-ubuntu.sh`](../common/README.md)).
- **Packages:** `sudo apt-get install -y e2fsprogs iproute2 iptables util-linux nfs-kernel-server curl tar python3`

## Set up (once)

```bash
./doctor.sh          # what's ready, and what's missing
./doctor.sh --fix    # set everything up (asks for sudo)
```

`--fix` downloads Firecracker and its kernel, builds the VM image
(`rootfs.ext4`), sets up the VM network and the NFS server, and installs a small
root-owned helper (`vmm-priv`) with a sudoers rule so that **only it** runs
without a password — `run.sh` then never prompts. Anything only you can fix
(KVM, packages) is reported with the command to run.

After a host reboot, the network and NFS exports are gone; `run.sh` (or
`./doctor.sh --fix`) sets them up again without a password.

## Use

```bash
./run.sh ~/my-project copilot auth login --device   # first time: log in
./run.sh ~/my-project                               # start Copilot in that project
```

Usage, project path, worktrees, the git check, config dir, extra packages, clipboard
and versions work as described in the [main README](../README.md).

- Agents that need a browser callback on `localhost` may need their device-code
  or paste-the-code login.
- Exiting the agent shuts the VM down; `run.sh` exits with the command's status.
- A stuck VM: run `./stop.sh` from another terminal.
- Config changes are saved as they happen.
- `host.docker.internal` reaches services on your host, which must listen on
  `172.16.0.1` (or `0.0.0.0`).

Copilot is installed under `/home/appuser/.local` so its self-updater can write
without root permissions. To apply this to an existing image, run `./build.sh`
on the host and restart your sessions. In-VM updates are discarded when the VM
exits; rebuild the image to update the version used by future sessions.

Vim is included for Copilot's **Ctrl+G** prompt editor (`vi` defaults to Vim).
For an existing image, rebuild with `./build.sh` on the host and restart.
To enable it in a running guest without restarting, run `sudo apt-get update`
and `sudo apt-get install -y vim` inside the guest. This installation lasts only
until the VM exits.

### LAN isolation (automatic)

The host firewall blocks VM connections to private IPv4 networks (including
home LANs and VPNs), link-local/metadata addresses, shared-address space,
multicast and directly connected IPv4 networks. Public IPv4 internet access
still works. IPv6 traffic to the host or routed out of the VM bridge is blocked,
even if the agent configures IPv6 inside the VM. There is no general exception switch.
This is v2-only; Docker v1 networking is unchanged.

NFS and existing host services/MCPs remain reachable at `172.16.0.1`
(`host.docker.internal`), but not via the host's LAN address. Isolation between
VMs on their shared bridge is not guaranteed. This does not restrict public
internet uploads or prevent an allowed host service from proxying traffic.

The one additional host endpoint allowed is **TCP `172.17.0.1:5555`** for an
Android emulator's `adbd` (see below). Other ports on that address, including the
host ADB server on `5037`, remain blocked. The exception applies only when the
address belongs to the host, not to forwarded LAN traffic.

`run.sh` and `doctor.sh --fix` install the rules automatically, including when
upgrading an already-created VM network. After updating, close existing VMs and
run `./doctor.sh --fix` to reinstall the privileged helper and apply the rules;
no rootfs rebuild is needed. If your host network changes, rerun
`sudo ./setup-net.sh` to refresh directly connected networks. Keep these rules
when changing the host firewall; flushing them removes this protection.

### Host Android emulator and screenshots

Expose the emulator's **adbd** endpoint on the host at `172.17.0.1:5555`.
It must accept connections from the VM subnet (`172.16.0.0/24`); a listener
bound only to `127.0.0.1` is not reachable. Any additional host firewall must
also permit this connection. Do not expose the host ADB server on `5037`.

The guest includes `adb` and runs its own ADB server. Inside the VM:

```bash
adb connect 172.17.0.1:5555
adb -s 172.17.0.1:5555 shell getprop ro.product.model
adb -s 172.17.0.1:5555 exec-out screencap -p > emulator.png
```

Save captures under the mounted project to retain them after the VM exits.
Guest boot restores `/dev/fd -> /proc/self/fd` after mounting devtmpfs, enabling
Bash process substitution (`<(...)`) used by screenshot scripts.

To apply these changes, close existing sessions and run **on the host**:

```bash
cd /path/to/copilot-wrapper/v2-vmm
./build.sh
./doctor.sh --fix
./run.sh /path/to/project
```

`doctor.sh --fix` reinstalls the updated helper and upgrades existing firewall
rules automatically. Existing VMs retain their old guest image until restarted.

### Running many sessions at once

Up to 8 VMs can run at once; allow more with `TAP_POOL_SIZE=16 ./doctor.sh --fix`.
Each VM has `MEM_MIB` (8 GiB by default) of guest RAM. Host RAM is allocated
on demand, but simultaneous peaks can exhaust it; leave room for host workloads.

Copilot's session history database (`session-store.db`) can't be shared between
VMs over NFS, so each VM works on a private copy that is merged back when it
exits. Sessions from one VM appear in the others' `/resume` once it exits, and
nothing is lost if a VM is killed: the next launch merges what it left behind.
History recovery and merging print their current phase and elapsed time, even
with `QUIET=1`. Search-index changes are prepared before taking the shared
database's write lock. Ctrl+C during recovery or merging cancels the operation,
rolls back unfinished writes, and keeps the private history for the next launch;
it does not discard sessions.
Don't run v1-docker, or Copilot directly on the host, on the same config
directory while VMs are running: they write the database in place, and SQLite's
locking doesn't work between a host process and a VM, so a write that overlaps
a VM's merge can corrupt it.

### Repairing corrupt history offline

Close **all** wrapper and host Copilot sessions, then run on the host without
`sudo`, from the repository root:

```bash
python3 v2-vmm/repair.py --config-dir ~/dev/copilot_config --salvage-conflicts
```

This backs up the master and leftover private databases, rebuilds their search
indexes, and installs repaired copies only after integrity checks pass. Keep the
printed `history-repair-*` directory until you have checked your history.
`--salvage-conflicts` archives rejected records in `conflicts.db`; omit it to abort
on conflicts instead. Recovery is best effort: some history may remain archived
or unavailable in `/resume`. No VM image rebuild is needed.

Unreadable pages require a SQLite CLI with working
[`.recover`](https://www.sqlite.org/recovery.html) support; select one with
`--sqlite3 /path/to/sqlite3`. Some distro builds lack it. Raw recovery SQL is
retained alongside the backups.

## Settings

| Variable | Default | |
|----------|---------|-|
| `HARNESS`, `AGENT_CONFIG_DIR`, `COPILOT_VERSION` | | See the [main README](../README.md); `HOST_COPILOT_HOME` also works for Copilot |
| `VCPUS` / `MEM_MIB` | `6` / `8192` | VM CPUs and memory in MiB |
| `SCRATCH_MB` | `8192` | Writable space in the VM on top of the image, discarded on exit |
| `TAP_POOL_SIZE` | `8` | VMs that can run at once (applied by `doctor.sh --fix`) |
| `QUIET` | `1` | `0` shows kernel and Firecracker boot output |
| `CLIPBOARD` | `1` | `0` stops the VM from copying to your clipboard |
| `VMM_TIMING` | off | `1` prints how long each launch step took |
| `AUTO_TEARDOWN` | off | `1` removes the network and NFS exports when the last VM exits |

## Updating and removing

- Update the agent CLIs: `./build.sh` (running VMs keep the old image).
- After pulling changes: `./doctor.sh --fix` rebuilds the image or reinstalls
  the helper if needed (`run.sh` also tells you).
- Remove the helper: `sudo ./install-privileged.sh --uninstall`. Remove the
  network and NFS setup: `sudo ./teardown-net.sh && sudo ./teardown-nfs.sh`.

## Tests

Two suites, run from the repository root. The first checks the launcher and
guest logic with fakes (no VM, sudo or NFS):

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s v2-vmm/tests -v
```

The second boots real VMs on your host, using temporary projects and configs, to
check boot and exit status, the NFS mounts, argument passing, terminal resize,
clipboard, `host.docker.internal`, another agent, password-free launches, a `-w`
worktree at its host path, guest `adb`, Bash process substitution for screenshot
scripts, and
several VMs (and the host) sharing one config without losing history. Run
`./v2-vmm/doctor.sh --fix` first and don't start other VMs meanwhile:

```bash
VMM_HOST_SMOKE=1 PYTHONDONTWRITEBYTECODE=1 \
  python3 -m unittest discover -s v2-vmm/tests -p 'test_host_*.py' -v
```

On failure a test keeps its files and prints their path and a command to stop
its VM.

The LAN firewall tests use temporary network namespaces and local test servers
to verify public access, blocked LAN destinations, host services, IPv6 and
setup/teardown, including the host-only emulator port exception. They need root
but no VM, real LAN traffic, or agent config, and
do not change the host's network/firewall:

```bash
sudo env VMM_NETWORK_TEST=1 PYTHONDONTWRITEBYTECODE=1 \
  python3 -m unittest discover -s v2-vmm/tests -p test_host_network.py -v
```
