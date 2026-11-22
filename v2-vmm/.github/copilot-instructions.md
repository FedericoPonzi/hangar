# Copilot instructions

## Repository overview

This directory contains the v2 Firecracker microVM launcher for running coding
agent CLIs in an isolated Linux guest. The host provides KVM, networking, and
an NFS export of the selected project; the guest runs as the unprivileged
`appuser`. The project and agent configuration are live-mounted, while the
guest root filesystem is read-only with a fresh, disposable writable overlay
for each run. Shared harness and clipboard helpers live in `../common/`.

## Important files

- `run.sh` provisions missing host prerequisites, configures a per-run VM,
  launches Firecracker, forwards the guest command's exit status, and cleans up.
- `vm-init.sh` is PID 1 in the guest; it mounts filesystems, starts guest
  services, runs the requested command, and resets the VM on exit.
- `../common/Dockerfile` defines the shared toolchain and the `v2` guest target.
- `build.sh` exports the Docker image to `rootfs.ext4`; `stamps.sh` tracks
  guest-baked inputs so stale images can be detected.
- `install-firecracker.sh`, `setup-net.sh`, `setup-nfs.sh`, and their teardown
  scripts manage host prerequisites. `vmm-priv` and
  `install-privileged.sh` provide the narrowly scoped privileged operations.
- `doctor.sh` diagnoses host setup and can provision it with `--fix`.
- `tests/` contains Python `unittest` regressions. Most use temporary
  fixtures and mocked host commands; `test_host_smoke.py` contains opt-in
  tests that boot real VMs.

## Working in this project

- Keep changes focused and preserve the boundary between host setup and guest
  execution. Do not broaden privileged operations or expose host files beyond
  the selected project and agent configuration.
- Changes to guest-baked inputs (including `../common/Dockerfile` and `vm-init.sh`) may
  require rebuilding `rootfs.ext4`; ensure the input is covered by the stamp
  mechanism in `stamps.sh`.
- Prefer the isolated regression suite for validation. From this directory,
  run `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v`.
  Do not run `doctor.sh --fix`, `run.sh`, or the opt-in KVM smoke tests unless
  the task explicitly requires host provisioning or a real VM.
- Treat `rootfs.ext4`, `vmlinux`, `firecracker`, and `run/` as generated or
  runtime artifacts, not source files to edit.
- Follow the existing Bash and Python style, and add or update tests for
  behavior changes.
