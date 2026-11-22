import hashlib
import importlib.util
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time
import unittest


VMM_DIR = Path(__file__).resolve().parents[1]

# Sources baked into the rootfs, relative to v2-vmm/; their hash is the rootfs
# stamp (see build.sh).
ROOTFS_SOURCES = (
    "vm-init.sh",
    "../common/Dockerfile",
    "../.dockerignore",
    "winsize.py",
    "../common/clipboard/clip-shim",
    "../common/harness.sh",
)


HOST_COMMON_SOURCES = ("../common/project.sh", "../common/git-guard.py")


def copy_sources(dest_vm, names):
    """Copy v2-vmm-relative files into a fixture launcher dir, keeping layout."""
    for name in names:
        target = Path(dest_vm) / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(VMM_DIR / name, target)


def load_winsize():
    spec = importlib.util.spec_from_file_location("winsize", VMM_DIR / "winsize.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# Waits (bounded) for a live resize: records the new size and that SIGWINCH fired.
RESIZE_SCRIPT = (
    "trap 'echo winch > winch-out' WINCH; : > resize-ready; i=0; "
    "while s=$(stty size); [ \"$s\" != '33 111' ] && [ $i -lt 600 ]; do sleep 0.1; i=$((i+1)); done; "
    # Record the size the loop matched: run.sh's own forwarder may push the
    # host terminal's size again right after.
    "echo \"$s\" > resize-out; "
)


# Files the installed passwordless helper must match (see install-privileged.sh).
PRIV_SOURCES = ("vmm-priv", "setup-net.sh", "setup-nfs.sh", "teardown-net.sh", "teardown-nfs.sh")
PRIV_DIR = Path("/usr/local/libexec/copilot-wrapper-v2")


def priv_stamp(directory):
    return hashlib.sha256(
        b"".join((Path(directory) / name).read_bytes() for name in PRIV_SOURCES)
    ).hexdigest()


def rootfs_stamp(directory):
    return hashlib.sha256(
        b"".join((Path(directory) / name).read_bytes() for name in ROOTFS_SOURCES)
    ).hexdigest()

CONSOLE_TAIL = "console-tail " + "0123456789" * 20 + " end"

# Guest argv must survive newlines, empty strings, whitespace and shell syntax.
TRICKY_ARGV = (
    "printf",
    "line1\nline2",
    "trailing\n",
    "",
    "  spaced  ",
    "tab\there",
    "'single' \"double\"",
    "$HOME * ? [x] `id`",
    "-dash",
    "ünïcødé ✓",
)


def helper_ready():
    version = PRIV_DIR / "VERSION"
    if not (version.is_file() and version.read_text().strip() == priv_stamp(VMM_DIR)):
        return False
    return subprocess.run(
        ["sudo", "-n", "-l", str(PRIV_DIR / "vmm-priv")],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, timeout=10,
    ).returncode == 0


@unittest.skipUnless(
    os.environ.get("VMM_HOST_SMOKE") == "1",
    "opt in with VMM_HOST_SMOKE=1 on a configured Linux/KVM host",
)
class HostSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        for command in ("sudo", "ip", "mkfs.ext4", "flock"):
            if shutil.which(command) is None:
                raise RuntimeError(f"Missing host prerequisite: {command}")
        if not os.access("/dev/kvm", os.R_OK | os.W_OK):
            raise RuntimeError("Host smoke tests require accessible /dev/kvm")
        for name in ("rootfs.ext4", "rootfs.ext4.buildinfo", "vmlinux", "firecracker"):
            if not (VMM_DIR / name).is_file():
                raise RuntimeError(f"Missing v2 artifact {name}; build/install it before running host tests")
        if (VMM_DIR / "rootfs.ext4.buildinfo").read_text().strip() != rootfs_stamp(VMM_DIR):
            raise RuntimeError(
                "Rootfs is stale; rebuild it with: ./v2-vmm/build.sh (no arguments)"
            )
        if not Path("/run/copilot-wrapper-v2/nfs-ready").is_file():
            raise RuntimeError("NFS not ready (once per boot): ./v2-vmm/doctor.sh --fix")
        if not Path("/run/copilot-wrapper-v2/lan-block-v2").is_file():
            raise RuntimeError("LAN blocking not set up: ./v2-vmm/doctor.sh --fix")
        if not helper_ready() and subprocess.run(
            ["sudo", "-n", "-v"], stdin=subprocess.DEVNULL, timeout=10
        ).returncode != 0:
            raise RuntimeError(
                "Run `sudo -v` first, or install the helper: sudo ./v2-vmm/install-privileged.sh"
            )
        subprocess.run(
            ["ip", "link", "show", "fc-tap0"],
            check=True,
            stdout=subprocess.DEVNULL,
            timeout=10,
        )

    def push_resize(self, vm, project):
        winsize = load_winsize()
        deadline = time.monotonic() + 150
        while not (project / "resize-ready").exists():
            if time.monotonic() > deadline:
                self.fail("guest never became ready for the resize")
            time.sleep(0.2)
        # Keep re-sending: run.sh's own forwarder may still push this terminal's
        # size once the guest agent starts listening.
        deadline = time.monotonic() + 30
        while not (project / "resize-out").exists():
            socks = list((vm / "run").glob("run.*/vsock.sock"))
            if socks:
                winsize.send_size(str(socks[0]), 1024, (33, 111))
            if time.monotonic() > deadline:
                self.fail("the guest never saw the resize sent over vsock")
            time.sleep(0.2)

    def run_smoke(self, vcpus, guest_status=0, resize=False, harness="copilot", no_tty=False,
                  timing=False, worktree=False):
        root = Path(tempfile.mkdtemp(prefix="vmm-host-smoke-"))
        vm = root / "vm"
        vm.mkdir()
        project = root / "project"
        project.mkdir()
        options = []
        # Where the agent starts, and so where the guest script writes its outputs.
        out = project
        if worktree:
            git_env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                           GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
            for args in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "i"]):
                subprocess.run(["git", "-C", str(project), *args], env=git_env, check=True)
            options = ["-w", "feat"]
            out = project / ".worktrees" / "feat"
        config = root / "config"
        config.mkdir()
        (config / "smoke-delete").write_text("logout me\n")
        (config / "config.json").write_text("{}\n")
        # Isolate lifecycle files while sharing the launcher's real slot locks.
        locks = VMM_DIR / "run" / "locks"
        locks.mkdir(parents=True, exist_ok=True)
        (vm / "run").mkdir()
        (vm / "run" / "locks").symlink_to(locks, target_is_directory=True)
        copy_sources(vm, (
            "run.sh",
            "stop.sh",
            "stamps.sh",
            *ROOTFS_SOURCES,
            "firecracker.config.template.json",
            "../common/clipboard/clip-bridge.py",
            *HOST_COMMON_SOURCES,
            "session-db.py",
            *PRIV_SOURCES,
        ))
        for name in ("rootfs.ext4", "rootfs.ext4.buildinfo", "vmlinux", "firecracker"):
            (vm / name).symlink_to(VMM_DIR / name)

        # Stand-in host clipboard: the guest's `xclip` must land here via vsock.
        fake_bin = root / "bin"
        fake_bin.mkdir()
        (fake_bin / "wl-copy").write_text(
            f"#!/bin/sh\ncat > '{project}/clip-tmp' && mv '{project}/clip-tmp' '{project}/clip-out'\n"
        )
        (fake_bin / "wl-copy").chmod(0o755)
        env = {
            key: os.environ[key]
            for key in ("PATH", "HOME", "TERM")
            if key in os.environ
        }
        env["PATH"] = f"{fake_bin}:{env.get('PATH', '/usr/bin:/bin')}"
        env.update(
            NO_AUTO_SETUP="1",
            AUTO_TEARDOWN="0",
            HARNESS=harness,
            AGENT_CONFIG_DIR=str(config),
            VCPUS=str(vcpus),
            QUIET="1",
        )
        if timing:
            env["VMM_TIMING"] = "1"
        rootfs_before = (VMM_DIR / "rootfs.ext4").stat()
        stdout_path = root / "stdout.log"
        stderr_path = root / "stderr.log"
        passed = False
        try:
            with stdout_path.open("w") as stdout, stderr_path.open("w") as stderr:
                with subprocess.Popen(
                    [
                        "bash",
                        str(vm / "run.sh"),
                        *options,
                        str(project),
                        "bash",
                        "-c",
                        (RESIZE_SCRIPT if resize else "")
                        + "printf 'mounted\\n' > smoke-ok; "
                        "pwd > cwd-out; "
                        "git rev-parse --abbrev-ref HEAD > branch-out 2>&1; "
                        "stat -f -c %T / > root-fstype; "
                        "echo rw > /var/tmp/root-write && cat /var/tmp/root-write > root-write; "
                        f"printf 'state\\n' > \"$HOME/.{harness}/smoke-state\"; "
                        f"rm \"$HOME/.{harness}/smoke-delete\"; "
                        f"stat -f -c %T \"$HOME/.{harness}\" > config-fstype; "
                        "command -v copilot claude gemini codex | wc -l > agents-out; "
                        "adb version > adb-version; "
                        "mapfile -t views < <(printf 'second\\nfirst\\n' | sort); "
                        "printf '%s\\n' \"${views[@]}\" > sorted-views; "
                        "getent hosts host.docker.internal | cut -d' ' -f1 > host-alias; "
                        "printf 'clip ✓' | xclip -selection clipboard; "
                        "printf '%s\\0' \"$@\" > argv-out; "
                        f"printf '{CONSOLE_TAIL}\\n'; "
                        f"exit {guest_status}",
                        "sh",
                        *TRICKY_ARGV,
                    ],
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=stdout,
                    stderr=stderr,
                    # Keep the controlling tty for sudo's cached authorization,
                    # unless proving that no password prompt can happen.
                    preexec_fn=os.setsid if no_tty else os.setpgrp,
                ) as process:
                    try:
                        try:
                            if resize:
                                self.push_resize(vm, out)
                            process.wait(timeout=180)
                        except subprocess.TimeoutExpired:
                            # stop.sh sees only this fixture's VMM PID files.
                            try:
                                subprocess.run(
                                    ["bash", str(vm / "stop.sh")],
                                    env=env,
                                    stdin=subprocess.DEVNULL,
                                    stdout=stdout,
                                    stderr=stderr,
                                    timeout=20,
                                    check=True,
                                )
                            finally:
                                try:
                                    process.wait(timeout=15)
                                except subprocess.TimeoutExpired:
                                    process.terminate()
                                    try:
                                        process.wait(timeout=15)
                                    except subprocess.TimeoutExpired:
                                        process.kill()
                                        process.wait(timeout=5)
                            self.fail(f"VM smoke test timed out; diagnostics: {root}")
                    finally:
                        # Stop remaining keepalive children holding slot-lock fds.
                        try:
                            os.killpg(process.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
            output = stdout_path.read_text() + stderr_path.read_text()
            if vcpus == 0:
                self.assertNotEqual(process.returncode, 0, output)
                self.assertRegex(
                    output, r"Firecracker exited with status [1-9][0-9]*", output
                )
                self.assertFalse((out / "smoke-ok").exists(), output)
            else:
                self.assertEqual(process.returncode, guest_status, output)
                self.assertNotIn("Running Firecracker", stdout_path.read_text())
                # The last console output must survive the guest reset.
                self.assertIn(CONSOLE_TAIL, stdout_path.read_text())
                self.assertEqual((out / "smoke-ok").read_text(), "mounted\n")
                # Same path as on the host, so git worktree links resolve inside the VM.
                self.assertEqual((out / "cwd-out").read_text(), f"{os.path.realpath(out)}\n")
                if worktree:
                    self.assertEqual((out / "branch-out").read_text(), "feat\n")
                # Writable root = overlay on the scratch disk; the shared image is untouched.
                self.assertEqual((out / "root-fstype").read_text(), "overlayfs\n")
                self.assertEqual((out / "root-write").read_text(), "rw\n")
                rootfs_after = (VMM_DIR / "rootfs.ext4").stat()
                self.assertEqual(
                    (rootfs_after.st_ino, rootfs_after.st_mtime_ns),
                    (rootfs_before.st_ino, rootfs_before.st_mtime_ns),
                )
                self.assertEqual((config / "smoke-state").read_text(), "state\n")
                self.assertFalse((config / "smoke-delete").exists())
                # Live-mounted, not a copy that's merged back on exit.
                self.assertEqual((out / "config-fstype").read_text(), "nfs\n")
                self.assertEqual((out / "agents-out").read_text().strip(), "4")
                self.assertIn("Android Debug Bridge version", (out / "adb-version").read_text())
                self.assertEqual((out / "sorted-views").read_text(), "first\nsecond\n")
                self.assertEqual((out / "host-alias").read_text(), "172.16.0.1\n")
                deadline = time.monotonic() + 10
                while not (project / "clip-out").exists() and time.monotonic() < deadline:
                    time.sleep(0.1)
                self.assertEqual((project / "clip-out").read_text(), "clip ✓")
                expected = b"".join(arg.encode() + b"\0" for arg in TRICKY_ARGV)
                self.assertEqual((out / "argv-out").read_bytes(), expected)
                if resize:
                    self.assertEqual((out / "resize-out").read_text(), "33 111\n")
                    self.assertEqual((out / "winch-out").read_text(), "winch\n")
            if timing:
                report = [l for l in stderr_path.read_text().splitlines() if l.startswith("[timing]")]
                phases = [l.split()[-1] for l in report]
                for phase in ("start", "exported", "firecracker", "init", "meta", "user", "network",
                              "nfs-project", "nfs-config", "agent-start", "agent-exit", "exited",
                              "cleaned-up"):
                    self.assertIn(phase, phases, output)
                print("\n" + "\n".join(report))
            if no_tty:
                self.assertNotIn("install-privileged", output)
            for pattern in ("run.*", "fc-*.pid", "starting.*"):
                self.assertEqual(list((vm / "run").glob(pattern)), [], output)
            passed = True
        finally:
            if passed:
                shutil.rmtree(root)
            else:
                print(f"\nHost smoke artifacts retained for diagnosis: {root}")
                print(f"Emergency stop for this test only: bash {vm / 'stop.sh'}")

    def test_successful_boot_and_shutdown(self):
        self.run_smoke(vcpus=2)

    def test_launch_timing_is_reported(self):
        self.run_smoke(vcpus=2, timing=True)

    def test_guest_command_status_is_returned(self):
        self.run_smoke(vcpus=2, guest_status=7)

    def test_terminal_resize_reaches_guest(self):
        self.run_smoke(vcpus=2, resize=True)

    def test_other_harness_gets_its_config_dir(self):
        self.run_smoke(vcpus=2, harness="codex")

    def test_installed_helper_needs_no_password(self):
        if not helper_ready():
            self.skipTest("passwordless helper not installed/current: sudo ./v2-vmm/install-privileged.sh")
        # Forget cached credentials: any password prompt now fails (no tty).
        subprocess.run(["sudo", "-k"], check=True, timeout=10)
        self.run_smoke(vcpus=2, no_tty=True)

    def test_worktree_runs_at_the_host_path(self):
        self.run_smoke(vcpus=2, worktree=True)

    def test_invalid_vmm_configuration(self):
        self.run_smoke(vcpus=0)


if __name__ == "__main__":
    unittest.main()
