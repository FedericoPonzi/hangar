import contextlib
import io
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
from unittest import mock

import test_host_smoke


VMM_DIR = Path(__file__).resolve().parents[1]


class LauncherFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="vmm-status-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.vm = self.root / "vm"
        self.vm.mkdir()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.project = self.root / "project"
        self.project.mkdir()
        self.config = self.root / "config"
        self.config.mkdir()
        (self.config / "config.json").write_text("{}\n")
        self.staging = self.root / "staging"
        self.staging.mkdir()
        (self.staging / "nfs-ready").touch()
        (self.staging / "lan-block-v2").touch()
        self.calls = self.root / "calls"
        kvm = self.root / "kvm"
        kvm.touch()

        # Only the device precondition is substituted; execute the full launcher.
        launcher = (VMM_DIR / "run.sh").read_text()
        (self.vm / "run.sh").write_text(launcher.replace("/dev/kvm", str(kvm)))
        test_host_smoke.copy_sources(self.vm, (
            *test_host_smoke.ROOTFS_SOURCES,
            "firecracker.config.template.json",
            "stop.sh",
            "stamps.sh",
            "../common/clipboard/clip-bridge.py",
            *test_host_smoke.HOST_COMMON_SOURCES,
            "session-db.py",
            *test_host_smoke.PRIV_SOURCES,
        ))
        stamp = test_host_smoke.rootfs_stamp(self.vm)
        self.expected_stamp = stamp
        (self.vm / "rootfs.ext4.buildinfo").write_text(stamp + "\n")
        (self.vm / "rootfs.ext4").touch()
        (self.vm / "vmlinux").touch()

        self.write_command(
            self.bin / "sudo",
            """
printf '%s\\n' "$*" >> "$TEST_CALLS"
[ "${1:-}" != "-n" ] || shift
case "${1:-}" in
  -v) exit 0 ;;
  */vmm-priv) SUDO_UID=$(id -u) SUDO_GID=$(id -g) SUDO_USER=$(id -un) exec "$@" ;;
  *) echo "Unexpected sudo command: $*" >&2; exit 99 ;;
esac
""",
        )
        for tool in ("exportfs", "mount", "umount"):
            self.write_command(self.bin / tool, f'printf "{tool} %s\\n" "$*" >> "$TEST_CALLS"\n')
        self.write_command(self.bin / "ip", "exit 0\n")
        self.meta_cmd = self.root / "meta-cmd"
        self.write_command(
            self.bin / "mkfs.ext4",
            """
[ -z "${TEST_MKFS_LOG:-}" ] || printf '%s\\n' "$*" >> "$TEST_MKFS_LOG"
while [ "$#" -gt 0 ]; do
  if [ "$1" = "-d" ] && [ -f "$2/cmd" ]; then
    cp "$2/cmd" "$TEST_META_CMD"
    [ -z "${TEST_META_DIR:-}" ] || cp -a "$2/." "$TEST_META_DIR"
  fi
  shift
done
""",
        )
        # Bound inherited pipe/lock lifetimes from the launcher keepalive's sleep.
        self.write_command(self.bin / "sleep", "exec /bin/sleep 0.05\n")
        self.write_command(
            self.vm / "firecracker",
            """
config=""; log_path=""; level=info
while [ "$#" -gt 0 ]; do
  case "$1" in
    --config-file) config=$2; shift ;;
    --log-path) log_path=$2; shift ;;
    --level) level=$2; shift ;;
  esac
  shift
done
# Like the real VMM: CLI logger flags apply before the startup banner.
if [ "$level" = info ]; then
  if [ -n "$log_path" ]; then echo "Running Firecracker vTEST" >> "$log_path"
  else echo "Running Firecracker vTEST"; fi
fi
if [ -n "${TEST_FC_CONFIG_OUT:-}" ]; then
  cp "$config" "$TEST_FC_CONFIG_OUT"
  for f in "$(dirname "$config")"/*; do stat -c '%n %s' "$f"; done > "$TEST_FC_CONFIG_OUT.files"
fi
[ -z "$TEST_FC_LOG" ] || printf '%s\\n' "$TEST_FC_LOG" >&2
status_disk=$(sed -n 's/.*"path_on_host": "\\(.*status\\.img\\)".*/\\1/p' "$config")
[ -z "$TEST_GUEST_STATUS" ] || printf '%s\\n' "$TEST_GUEST_STATUS" |
  dd of="$status_disk" conv=notrunc status=none
[ -z "${TEST_GUEST_TIMING:-}" ] || printf '%b' "$TEST_GUEST_TIMING" |
  dd of="$status_disk" bs=512 seek=1 conv=notrunc status=none
if [ -n "${TEST_FC_VSOCK_OUT:-}" ]; then
  # Like the real VMM, bind the (relative) vsock UDS from the config in our cwd.
  uds=$(sed -n 's/.*"uds_path": "\\(.*\\)".*/\\1/p' "$config")
  [ "$uds" = vsock.sock ] && [ "$(pwd -P)" = "$(cd "$(dirname "$config")" && pwd -P)" ] || exit 98
  python3 - "$uds" "$TEST_FC_VSOCK_OUT" "$TEST_FC_VSOCK_EXPECT" "$TEST_FC_READY" <<'PY'
import socket, sys
uds, out, expect, ready = sys.argv[1:]
server = socket.socket(socket.AF_UNIX)
server.bind(uds)
server.listen(4)
server.settimeout(10)
open(ready, "w").close()
while True:
    conn, _ = server.accept()
    with conn:
        stream = conn.makefile("rwb")
        stream.readline()
        stream.write(b"OK 1\\n")
        stream.flush()
        line = stream.readline().decode().strip()
    with open(out, "a") as log:
        log.write(line + "\\n")
    if line == expect:
        break
PY
fi
if [ -n "${TEST_FC_CLIP_SEND:-}" ]; then
  # Act as the guest: Firecracker maps guest vsock port 1025 to <uds>_1025 in our cwd.
  python3 - "$TEST_FC_CLIP_SEND" "$TEST_FC_CLIP_OUT" "$TEST_FC_CLIP_FDS" <<'PY'
import os, socket, sys, time
text, out, fds = sys.argv[1:]
deadline = time.monotonic() + 5
while not os.path.exists("vsock.sock_1025"):
    if time.monotonic() > deadline:
        sys.exit("no clipboard bridge listening on vsock.sock_1025")
    time.sleep(0.02)
with open(fds, "w") as log:
    for proc in os.listdir("/proc"):
        try:
            cmdline = open(f"/proc/{proc}/cmdline", "rb").read().split(b"\\0")
        except OSError:
            continue
        # Only this run's bridge: other hosts' bridges (e.g. v1 Docker) may be running.
        try:
            same_run = os.readlink(f"/proc/{proc}/cwd") == os.getcwd()
        except OSError:
            continue
        if same_run and any(arg.endswith(b"clip-bridge.py") for arg in cmdline):
            log.write(f"pid {proc}\\n")
            for fd in os.listdir(f"/proc/{proc}/fd"):
                try:
                    log.write(os.readlink(f"/proc/{proc}/fd/{fd}") + "\\n")
                except OSError:
                    pass
client = socket.socket(socket.AF_UNIX)
client.connect("vsock.sock_1025")
client.sendall(text.encode())
client.close()
while not os.path.exists(out):
    if time.monotonic() > deadline + 5:
        sys.exit("clipboard text never reached the host tool")
    time.sleep(0.02)
PY
fi
# Stand-in for another VM touching the host config while this one runs.
[ -z "${TEST_FC_HOOK:-}" ] || bash -c "$TEST_FC_HOOK"
if [ "$TEST_FC_WAIT" = "1" ]; then
  touch "$TEST_FC_READY"
  exec /bin/sleep 30
fi
exit "$TEST_FC_STATUS"
""",
        )
        self.env = {
            "PATH": f"{self.bin}:/usr/bin:/bin",
            "HOME": str(self.root),
            "NO_AUTO_SETUP": "1",
            "AUTO_TEARDOWN": "0",
            "HOST_COPILOT_HOME": str(self.config),
            "STAGING_ROOT": str(self.staging),
            "VMM_PRIV_DIR": str(self.root / "no-priv-helper"),
            "VMM_PRIV_STAGING_ROOT": str(self.staging),
            "TAP_POOL_SIZE": "1",
            # Never touch the real host's systemd or size the budget from its RAM.
            "VMM_CGROUP": "0",
            "VMM_MEM_BUDGET_MIB": "1048576",
            "TERM": "dumb",
            "TEST_CALLS": str(self.calls),
            "TEST_META_CMD": str(self.meta_cmd),
            "TEST_GUEST_STATUS": "0",
        }

    @staticmethod
    def write_command(path, body):
        path.write_text("#!/usr/bin/env bash\nset -eu\n" + body)
        path.chmod(0o755)

    def run_launcher(self, status, quiet, log, terminate=False, argv=("true",), options=(),
                     project=None):
        ready = self.root / "fc-ready"
        env = dict(
            self.env,
            TEST_FC_STATUS=str(status),
            TEST_FC_LOG=log,
            QUIET=str(quiet),
            TEST_FC_WAIT="1" if terminate else "0",
            TEST_FC_READY=str(ready),
        )
        with subprocess.Popen(
            ["bash", str(self.vm / "run.sh"), *options, str(project or self.project), *argv],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        ) as process:
            try:
                if terminate:
                    deadline = time.monotonic() + 5
                    while not ready.exists():
                        if process.poll() is not None or time.monotonic() > deadline:
                            self.fail("Fake Firecracker did not become ready")
                        time.sleep(0.01)
                    process.send_signal(signal.SIGTERM)
                stdout, stderr = process.communicate(timeout=10)
            finally:
                # This process group contains only this fixture's subprocesses.
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            return subprocess.CompletedProcess(
                process.args, process.returncode, stdout, stderr
            )

    def assert_cleaned_up(self):
        run = self.vm / "run"
        self.assertEqual(list(run.glob("run.*")), [])
        self.assertEqual(list(run.glob("fc-*.pid")), [])
        self.assertEqual(list(run.glob("starting.*")), [])
        calls = self.calls.read_text().splitlines()
        for kind in ("project", "config"):
            unexports = [l for l in calls if l.startswith("exportfs -u ") and l.endswith(f"/0/{kind}")]
            # Once when claiming the slot, once on exit.
            self.assertEqual(len(unexports), 2, calls)
        self.assertFalse((self.staging / "0").exists())


class ExitStatusTests(LauncherFixture):

    def test_success(self):
        for quiet in (0, 1):
            with self.subTest(quiet=quiet):
                self.calls.write_text("")
                result = self.run_launcher(0, quiet, "")
                self.assert_cleaned_up()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn("Error: Firecracker exited", result.stderr)
                self.assertEqual(
                    "Running Firecracker" in result.stdout, not quiet, result.stdout
                )

    def test_failure_status_and_logs(self):
        for quiet in (0, 1):
            for status in (1, 42):
                for log in ("", "synthetic VMM failure"):
                    with self.subTest(quiet=quiet, status=status, log=log):
                        self.calls.write_text("")
                        result = self.run_launcher(status, quiet, log)
                        self.assert_cleaned_up()
                        if log:
                            self.assertIn(log, result.stderr)
                        if quiet and log:
                            self.assertIn(
                                f"Firecracker exited with status {status}",
                                result.stderr,
                            )
                        self.assertEqual(result.returncode, status, result.stderr)

    def test_termination_preserves_existing_status_and_cleanup(self):
        result = self.run_launcher(0, 1, "", terminate=True)
        self.assertEqual(result.returncode, 130, result.stderr)
        self.assert_cleaned_up()

    def test_host_timeout_allows_cleanup_before_escalating(self):
        for timeouts in (1, 2, 3):
            with self.subTest(timeouts=timeouts):
                root = self.root / f"host-smoke-{timeouts}"
                root.mkdir()
                process = mock.MagicMock()
                process.pid = 12345
                process.wait.side_effect = [
                    subprocess.TimeoutExpired("launcher", 180)
                    for _ in range(timeouts)
                ] + [0]
                popen = mock.MagicMock()
                popen.return_value.__enter__.return_value = process
                with (
                    mock.patch.object(test_host_smoke, "VMM_DIR", self.vm),
                    mock.patch.object(
                        test_host_smoke.tempfile, "mkdtemp", return_value=str(root)
                    ),
                    mock.patch.object(test_host_smoke.subprocess, "Popen", popen),
                    mock.patch.object(test_host_smoke.subprocess, "run") as stop,
                    mock.patch.object(test_host_smoke.os, "killpg") as killpg,
                    contextlib.redirect_stdout(io.StringIO()),
                ):
                    with self.assertRaisesRegex(AssertionError, "timed out"):
                        test_host_smoke.HostSmokeTests.run_smoke(self, vcpus=2)
                self.assertEqual(process.wait.call_count, timeouts + 1)
                self.assertEqual(process.terminate.call_count, int(timeouts >= 2))
                self.assertEqual(process.kill.call_count, int(timeouts >= 3))
                stop.assert_called_once()
                self.assertEqual(
                    stop.call_args.args[0], ["bash", str(root / "vm" / "stop.sh")]
                )
                killpg.assert_called_once_with(process.pid, signal.SIGKILL)
                self.assertIs(popen.call_args.kwargs["preexec_fn"], os.setpgrp)


if __name__ == "__main__":
    unittest.main()
