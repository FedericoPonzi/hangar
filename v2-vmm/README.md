# Agent CLIs in a Firecracker microVM (v2)

Run the [GitHub Copilot CLI](https://docs.github.com/en/copilot/how-tos/copilot-cli/cli-getting-started)
(or Claude Code, Gemini CLI or Codex) inside a lightweight
[Firecracker](https://firecracker-microvm.github.io/) microVM instead of a Docker
container (v1). Nothing is installed on the host and you never log in to the
agent on the host. Your project is **live-mounted** over NFS, so edits the agent
makes in the VM land on the host immediately (and vice-versa).

## Requirements

Linux + KVM only (Firecracker needs `/dev/kvm`).

| Need | Get it |
|------|--------|
| **KVM** | `ls -l /dev/kvm` must exist; add yourself with `sudo usermod -aG kvm $USER` then re-login. On a cloud VM, enable nested virtualization. |
| **Docker** | Used by `build.sh` to assemble the rootfs. |
| **Packages** | `sudo apt-get install -y e2fsprogs iproute2 iptables util-linux nfs-kernel-server curl tar` |

Check a host with `./doctor.sh`: it reports what is ready, what `run.sh` or
`./doctor.sh --fix` will set up for you, and what only you can fix (with the
command or package to install). `--fix` fetches Firecracker and the kernel, builds
the rootfs, installs the passwordless helper (below) and starts networking + NFS,
so the first `run.sh` boots straight away.

> No `/dev/kvm`? Firecracker can't boot — use the
> [v1 Docker version](../v1-docker/README.md), or enable nested virtualization.

Both versions use Docker for image builds. If needed, an optional
[Ubuntu Docker installer](../common/README.md) is available.

## Overview

- `build.sh` assembles a toolchain (Node, gh, git, Java/Python/Rust, and the
  Copilot, Claude Code, Gemini and Codex CLIs) into a bootable `rootfs.ext4`; `vm-init.sh` is its init (PID 1).
- `install-firecracker.sh` fetches the `firecracker` binary + matching kernel.
- `setup-net.sh` creates a bridge + tap pool + NAT so VMs reach the internet.
  Inside the VM, `host.docker.internal` resolves to the host's bridge address
  (`172.16.0.1`), as in v1, for host services such as MCP servers. The service must
  listen on that address (or `0.0.0.0`), and the host firewall must accept it on
  `fcbr0` (see the [Godot MCP example](../mcps/godot/v2-vmm/README.md)).
- `setup-nfs.sh` starts an NFS server. Each `run.sh` exports **only the project you
  pass, only to that VM's IP**, then unexports on exit — nothing else is shared.
- `install-privileged.sh` (optional, once) installs `vmm-priv`, a root-owned helper
  for those root-only steps, so `run.sh` never prompts for a password.
- `doctor.sh` checks the host and, with `--fix`, runs whichever of the above are
  still needed.
- `run.sh` boots one microVM per run, runs the agent on the console, and resets the
  guest on exit (which makes Firecracker exit and hands your terminal back).
- `winsize.py` keeps the guest console in sync when you resize your terminal:
  `run.sh` forwards each resize over Firecracker's vsock to a small agent that
  `vm-init.sh` starts in the guest. This needs `python3` on the host; without it
  the guest keeps the size it booted with.
- Every VM boots the same `rootfs.ext4` **read-only** (no per-run copy, so launch
  cost doesn't grow with the image). `vm-init.sh` overlays it with a fresh, sparse
  per-run scratch disk (`SCRATCH_MB`), so guest writes never touch the shared
  image and are discarded when the VM exits.
- Copying in the agent lands on your **host clipboard**. The guest's `xclip` is the
  shared [clip-shim](../common/clipboard/clip-shim); it sends the text over vsock
  to [clip-bridge.py](../common/clipboard/clip-bridge.py), which `run.sh` starts
  per VM and which pipes into `wl-copy` (or `xclip`/`xsel`). It's one-way: the
  guest can't read your clipboard or reach your display. Needs `python3` and one
  of those tools on the host; otherwise `run.sh` notes it and carries on.
- Inside the VM, the agent can install extra packages on demand with **passwordless
  `sudo` restricted to `apt`/`apt-get`** (`sudo apt-get update && sudo apt-get
  install -y <pkg>`). These installs live only in the running VM and are gone when
  it exits — bake anything permanent into the rootfs via the `Dockerfile` +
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

**No sudo prompts (recommended, once):**

```bash
sudo ./install-privileged.sh
```

Each run needs root for a few steps: exporting your project over NFS, and after a
reboot the network/NFS setup. This copies a small helper (`vmm-priv`) and the
setup/teardown scripts to the root-owned `/usr/local/libexec/copilot-wrapper-v2/`,
and adds `/etc/sudoers.d/copilot-wrapper-v2` letting **you** run only that helper
without a password. The helper derives everything from the VM slot and your own
uid, and only exports a directory you can read, to that slot's VM. Without it,
`run.sh` asks for your password (`sudo -v`) on each launch. Re-run it after
updating the repo (`run.sh` falls back to `sudo -v` and says so while the
installed copy is outdated); remove it with `sudo ./install-privileged.sh --uninstall`.

**First-time auth** (device flow, inside the VM):

```bash
./run.sh ~/my-project copilot auth login --device
```

Credentials and Copilot state (sessions for `/resume`, history, settings) live in
`~/dev/copilot_config/`, which is live-mounted at `~/.copilot` in the VM over NFS,
like the project. Changes are saved as they happen, even if the VM is killed,
and concurrent VMs share it like containers sharing a bind mount.

One exception: Copilot's session history database (`session-store.db`, WAL SQLite)
can't be shared over NFS — separate VM kernels have no shared memory for its locks,
and concurrent writers get I/O errors and corrupt it. So each VM gets a private copy
(in `.copilot-wrapper-v2/` inside the config dir, bind-mounted over the real path)
and `session-db.py` merges that VM's new sessions back on exit. Sessions from other
running VMs show up once they exit. If a VM or the host dies first, the next
launch merges the leftover copy. Each running VM's copy uses as much disk as the
database (needs `python3` on the host). Don't run Docker v1 or a host Copilot on
the same config dir while VMs are running.

If `session-store.db` is already corrupt (e.g. from v1 and v2 writing it at once),
close every Copilot session, move `session-store.db*` aside, start Copilot and run
`/chronicle reindex` to rebuild it from `session-state/`.

**Everyday use:**

```bash
./run.sh ~/my-project            # opens Copilot in that project
./run.sh                         # uses the current directory
```

**Other agents:** the image also ships Claude Code, Gemini CLI and Codex. Pick one
with `HARNESS`; each keeps its own auth/state in `~/dev/<harness>_config/`:

```bash
HARNESS=claude ./run.sh ~/my-project     # also: gemini, codex (default: copilot)
```

Log in inside the VM the first time, as you would on the host. Agents that need a
browser callback on `localhost` may need their device-code or paste-the-code flow.

Extra arguments after the project path become the guest command, passed through
exactly (newlines, empty strings, and spaces are preserved), e.g.
`./run.sh . copilot -p $'first line\nsecond line'`.

Exit the agent (or `exit` a shell) to return — the VM resets and Firecracker exits
cleanly. `run.sh` exits with the guest command's status (e.g.
`./run.sh . sh -c 'exit 3'` returns 3), so it works in scripts and CI. If the console ever wedges, from another terminal run `./stop.sh` (or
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
| `HARNESS` | `copilot` | Agent CLI to run: `copilot`, `claude`, `gemini` or `codex`. |
| `AGENT_CONFIG_DIR` | `~/dev/<harness>_config` | Host dir holding the agent's auth/state. |
| `HOST_COPILOT_DIR` | `~/dev/copilot_config` | Older name for `AGENT_CONFIG_DIR`, Copilot only. |
| `VCPUS` / `MEM_MIB` | `2` / `2048` | Guest CPU / memory. |
| `SCRATCH_MB` | `8192` | Guest-writable space on top of the read-only rootfs (sparse; discarded on exit). |
| `TAP_POOL_SIZE` | `8` | How many VMs can run at once. Set when the network is created; to raise it later run `TAP_POOL_SIZE=16 ./doctor.sh --fix`. A launch past the limit fails with "all N VM slots are busy". |
| `QUIET` | `1` | Hide kernel/Firecracker boot spam (`QUIET=0` for verbose). |
| `CLIPBOARD` | `1` | Set to `0` to stop the VM from copying to the host clipboard. |
| `AUTO_TEARDOWN` | off | Tear down networking + NFS when the last VM exits, instead of leaving them up. |
| `VMM_TIMING` | off | Print how long each launch phase took (host and guest) on exit. `VMM_TIMING=1 ./run.sh . copilot --version` shows where startup time goes. |
| `NO_AUTO_SETUP` | unset | Don't auto-run install/build/setup; manage each step yourself. |

To update a component, delete its output and re-run (e.g. `rm rootfs.ext4`, or
`rm firecracker vmlinux`). Tear down host setup with `sudo ./teardown-net.sh` and
`sudo ./teardown-nfs.sh`.

Concurrent launches provision one at a time: if several `run.sh` start while the
rootfs is missing or stale, one builds it and the others wait. `build.sh` writes
the new image to a temporary file and renames it into place, so a failed build
keeps the previous `rootfs.ext4`, and running VMs are unaffected by a rebuild.

## Godot (optional)

To give the in-VM Copilot full [Godot](https://godotengine.org/) MCP tools
(launch editor, run scenes, read errors, edit scenes), see
[the v2 Godot integration](../mcps/godot/v2-vmm/README.md): from `v2-vmm/`, run
`../mcps/godot/v2-vmm/install-mcp.sh` once, then
`../mcps/godot/v2-vmm/start-mcp.sh` on the host while you use `run.sh`.

## Validating launcher exit status

If Firecracker fails, the launcher returns **Firecracker's nonzero status**.
Otherwise it returns the **guest command's exit status**, which the guest writes
to a small raw status drive before rebooting. If the VM shut down without
recording a status (guest crash, kernel panic, forced stop), the launcher prints
an error and returns 1. In the NFS rescue shell the requested command never ran,
so a successful shell exit is reported as 1.

Run container-safe regressions from the **repository root** with Python 3:

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s v2-vmm/tests -v
```

These execute the launcher in temporary fixtures with mocked privileged/network
commands and tiny disk placeholders. Only the fixture's `/dev/kvm` precondition
is redirected to a temporary file. No real VM, Docker, sudo, or NFS setup is
used. They cover exit statuses, quiet/verbose logs, cleanup, lossless guest argv,
NFS exports of the project and agent config, the passwordless helper and its
installer, provisioning locks and atomic builds, resize and clipboard forwarding,
console draining, `/etc/hosts`, harness selection, launch timing, VM slots and `doctor.sh`.
The real-host tests are skipped unless explicitly enabled.

### Opt-in Linux/KVM smoke tests

Run on your configured host, not inside the wrapper container. Install Python 3
and run `./v2-vmm/doctor.sh --fix` first (the "Ready" line means you're set). The
smoke tests do **not** install or auto-provision anything.
They currently require the default bridge/tap/subnet settings.

Exit other v2 sessions and do not launch new ones during these tests, especially
sessions using `AUTO_TEARDOWN=1`. From the **repository root**:

```bash
sudo -v   # not needed when the helper (install-privileged.sh) is installed and current
VMM_HOST_SMOKE=1 PYTHONDONTWRITEBYTECODE=1 \
  python3 -m unittest discover -s v2-vmm/tests -p 'test_host_*.py' -v
```

Expected: all tests pass (the passwordless one is skipped unless
`sudo ./v2-vmm/install-privileged.sh` is installed and current). One boots a VM, writes a marker through the NFS share,
checks the root is a writable overlay and the shared `rootfs.ext4` is left untouched,
checks that `~/.copilot` in the guest is an NFS mount of the temporary host config
(a file written there lands on the host and one deleted there is removed), checks that `host.docker.internal` resolves to `172.16.0.1`, checks that `xclip` in the guest reaches a stand-in
host `wl-copy`, checks that tricky guest arguments (newlines, empty
strings, whitespace, shell syntax, unicode) arrive byte-for-byte, checks the command's last console line reaches the host intact, and exits 0; another repeats this with the guest command
exiting 7 and checks the launcher returns 7; one pushes a 33x111 size over the
VM's vsock and checks the guest tty is resized and the command gets `SIGWINCH`; one
repeats the first with `HARNESS=codex` (state goes to `~/.codex`, and all four agent
CLIs are installed); the last uses an invalid zero-vCPU
configuration and checks that the launcher reports VMM failure and returns
nonzero. With the helper installed, one more forgets cached sudo credentials
(`sudo -k`) and boots without a terminal, so any password prompt would fail it.
`test_host_concurrency.py` runs one VM, two VMs, then one VM plus a host process
writing the same config at once: sessions in `session-store.db` and a locked JSON
counter. It prints per-writer counts and fails on lost, stale or corrupt writes,
and checks that a SIGKILLed VM's sessions are merged by the next launch.
If a rootfs source (`ROOTFS_SOURCES` in `stamps.sh`) changed since your last
build, the tests stop with a stale-rootfs error. After a host reboot or an
update, rerun `./v2-vmm/doctor.sh --fix`.

Each test uses a temporary project/config and an isolated launcher directory,
shares the real slot locks, and still performs normal per-run NFS
export/unexport (through the helper when installed, otherwise sudo). Real credentials and working projects are not used; shared
networking/NFS remains up.

Each launch has a bounded wait. On timeout the test attempts to stop only its
own instance. On failure, logs and temporary artifacts are retained and the test
prints their path and a test-specific emergency stop command. Do not delete that
directory while its VM or NFS mount remains active. Send the test output and
retained `stdout.log`/`stderr.log` when reporting a failure.
