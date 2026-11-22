import fcntl
import os
from pathlib import Path
import select
import shlex
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
import unittest
from unittest.mock import Mock, patch

from test_exit_status import VMM_DIR, LauncherFixture
import test_host_smoke

AGENT = VMM_DIR / "winsize.py"


class SmokeResizeHelperTests(unittest.TestCase):
    def test_resize_waits_for_output_in_the_supplied_project(self):
        with tempfile.TemporaryDirectory() as root:
            vm = Path(root) / "vm"
            project = Path(root) / "project" / ".worktrees" / "feat"
            project.mkdir(parents=True)
            (project / "resize-ready").touch()
            sock = vm / "run" / "run.test" / "vsock.sock"
            sock.parent.mkdir(parents=True)
            sock.touch()
            winsize = Mock()
            winsize.send_size.side_effect = lambda *args: (project / "resize-out").touch()
            with patch.object(test_host_smoke, "load_winsize", return_value=winsize), \
                    patch.object(test_host_smoke.time, "sleep"):
                test_host_smoke.HostSmokeTests().push_resize(vm, project)
            winsize.send_size.assert_called_once_with(str(sock), 1024, (33, 111))


def set_size(fd, rows, cols):
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


def get_size(fd):
    rows, cols, _, _ = struct.unpack(
        "HHHH", fcntl.ioctl(fd, termios.TIOCGWINSZ, b"\0" * 8)
    )
    return rows, cols


def wait_for(predicate, timeout=5.0, message="condition"):
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out waiting for {message}")
        time.sleep(0.02)


def find_forwarder(launcher_pid):
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            cmdline = (proc / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        if b"host" in cmdline and str(launcher_pid).encode() in cmdline and any(
            arg.endswith(b"winsize.py") for arg in cmdline
        ):
            return int(proc.name)
    return None


def open_files(pid):
    paths = []
    for fd in Path(f"/proc/{pid}/fd").iterdir():
        try:
            paths.append(os.readlink(fd))
        except OSError:
            pass
    return paths


def make_controlling_tty():
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)


class FakeVsockMuxer:
    """Firecracker's host side of vsock: "CONNECT <port>\\n" -> "OK <n>\\n"."""

    def __init__(self, path, reject_first=0):
        self.lines = []
        self.ports = []
        self.reject = reject_first
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(str(path))
        self.server.listen(8)
        self.server.settimeout(0.1)
        self.stopped = False
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        while not self.stopped:
            try:
                conn, _ = self.server.accept()
            except OSError:
                continue
            with conn:
                conn.settimeout(2)
                data = b""
                while not data.endswith(b"\n"):
                    chunk = conn.recv(1)
                    if not chunk:
                        break
                    data += chunk
                self.ports.append(data.decode().strip())
                if self.reject:
                    self.reject -= 1
                    continue
                conn.sendall(b"OK 1073741824\n")
                payload = b""
                while True:
                    chunk = conn.recv(64)
                    if not chunk:
                        break
                    payload += chunk
                self.lines.append(payload.decode())

    def close(self):
        self.stopped = True
        self.thread.join(2)
        self.server.close()


class GuestAgentTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="vmm-winsize-")
        self.addCleanup(temp.cleanup)
        self.sock = Path(temp.name) / "agent.sock"
        self.master, slave = os.openpty()
        self.addCleanup(os.close, self.master)
        self.slave_path = os.ttyname(slave)
        os.close(slave)
        set_size(self.master, 24, 80)
        self.agent = subprocess.Popen(
            [sys.executable, str(AGENT), "guest", f"unix:{self.sock}", self.slave_path],
            stdin=subprocess.DEVNULL,
        )
        self.addCleanup(self.agent.wait)
        self.addCleanup(self.agent.kill)
        wait_for(self.sock.exists, message="agent socket")

    def send(self, data):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.connect(str(self.sock))
            client.sendall(data)

    def test_applies_valid_sizes_and_ignores_garbage(self):
        for bad in (b"garbage\n", b"0 80\n", b"24 99999\n", b"1 2 3\n", b""):
            self.send(bad)
        self.send(b"40 120\n")
        wait_for(lambda: get_size(self.master) == (40, 120), message="resize")
        self.assertIsNone(self.agent.poll())

    def test_partial_writes_are_reassembled(self):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.connect(str(self.sock))
            client.sendall(b"3")
            time.sleep(0.05)
            client.sendall(b"3 111\n")
        wait_for(lambda: get_size(self.master) == (33, 111), message="resize")


class HostForwarderTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="vmm-winsize-")
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        self.watched = subprocess.Popen(["sleep", "60"])
        self.addCleanup(self.watched.wait)
        self.addCleanup(self.watched.kill)

    def start_forwarder(self, muxer_name="v.sock", tty=True):
        kwargs = {}
        if tty:
            self.master, slave = os.openpty()
            self.addCleanup(os.close, self.master)
            set_size(self.master, 30, 100)
            kwargs = dict(stdin=slave, start_new_session=True, preexec_fn=make_controlling_tty)
        else:
            kwargs = dict(stdin=subprocess.DEVNULL, start_new_session=True)
        proc = subprocess.Popen(
            [sys.executable, str(AGENT), "host", muxer_name, "1024", str(self.watched.pid)],
            cwd=self.dir,
            stdout=subprocess.DEVNULL,
            **kwargs,
        )
        if tty:
            os.close(slave)
        self.addCleanup(lambda: proc.poll() is None and (proc.kill(), proc.wait()))
        return proc

    def test_forwards_initial_size_then_resizes_with_retry(self):
        muxer = FakeVsockMuxer(self.dir / "v.sock", reject_first=1)
        self.addCleanup(muxer.close)
        forwarder = self.start_forwarder()
        wait_for(lambda: muxer.lines == ["30 100\n"], message="initial size")
        self.assertEqual(muxer.ports[:2], ["CONNECT 1024", "CONNECT 1024"])
        set_size(self.master, 40, 120)
        wait_for(lambda: muxer.lines[-1:] == ["40 120\n"], message="resize")
        self.watched.kill()
        self.watched.wait()
        forwarder.wait(timeout=5)
        self.assertEqual(muxer.lines, ["30 100\n", "40 120\n"])

    def test_without_terminal_exits_quietly(self):
        forwarder = self.start_forwarder(tty=False)
        self.assertEqual(forwarder.wait(timeout=5), 0)


class LauncherResizeTests(LauncherFixture):
    def test_run_sh_forwards_terminal_resizes_over_vsock(self):
        out = self.root / "vsock-lines"
        ready = self.root / "fc-ready"
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        set_size(master, 30, 100)
        env = dict(
            self.env,
            QUIET="1",
            TEST_FC_STATUS="0",
            TEST_FC_LOG="",
            TEST_FC_WAIT="0",
            TEST_FC_READY=str(ready),
            TEST_FC_VSOCK_OUT=str(out),
            TEST_FC_VSOCK_EXPECT="40 120",
        )
        launcher = subprocess.Popen(
            ["bash", str(self.vm / "run.sh"), str(self.project), "true"],
            env=env,
            stdin=slave,
            stdout=slave,
            stderr=slave,
            start_new_session=True,
            preexec_fn=make_controlling_tty,
        )
        os.close(slave)
        output = b""

        def drain():
            nonlocal output
            while select.select([master], [], [], 0)[0]:
                try:
                    output += os.read(master, 4096)
                except OSError:
                    break

        try:
            def ready_or_exited():
                drain()
                return ready.exists() or launcher.poll() is not None

            wait_for(ready_or_exited, message="fake Firecracker vsock")
            self.assertIsNone(launcher.poll(), output.decode(errors="replace"))
            forwarder = None

            def forwarder_started():
                nonlocal forwarder
                drain()
                forwarder = find_forwarder(launcher.pid)
                return forwarder is not None

            wait_for(forwarder_started, message="resize forwarder")
            # It must not pin the VM slot lock (or the console) after run.sh exits.
            self.assertFalse(
                [path for path in open_files(forwarder) if path.endswith(".lock")]
            )
            set_size(master, 40, 120)
            deadline = time.monotonic() + 10
            while launcher.poll() is None and time.monotonic() < deadline:
                drain()
                time.sleep(0.02)
            drain()
            self.assertEqual(launcher.wait(timeout=1), 0, output.decode(errors="replace"))
            self.assertFalse(Path(f"/proc/{forwarder}").exists())
        finally:
            try:
                os.killpg(launcher.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        # The startup send may already see 40x120; only the final size is certain.
        self.assertEqual(out.read_text().splitlines()[-1], "40 120")


class LauncherKeyboardTests(LauncherFixture):
    def test_control_keys_reach_firecracker_and_terminal_settings_are_restored(self):
        for ixon, status in ((True, 0), (True, 7), (False, 0)):
            with self.subTest(ixon=ixon, status=status):
                master, slave = os.openpty()
                ready = self.root / "keyboard-ready"
                received = self.root / "keyboard-input"
                ready.unlink(missing_ok=True)
                received.unlink(missing_ok=True)
                original = termios.tcgetattr(slave)
                if ixon:
                    original[0] |= termios.IXON
                else:
                    original[0] &= ~termios.IXON
                termios.tcsetattr(slave, termios.TCSANOW, original)
                # Firecracker's set_raw_mode only clears these local flags.
                hook = """
import os, pathlib, select, termios
saved = termios.tcgetattr(0)
raw = termios.tcgetattr(0)
raw[3] &= ~(termios.ICANON | termios.ECHO | termios.ISIG)
termios.tcsetattr(0, termios.TCSANOW, raw)
try:
    pathlib.Path(os.environ["KEYBOARD_READY"]).touch()
    data = b""
    while len(data) < 3 and select.select([0], [], [], 2)[0]:
        data += os.read(0, 3 - len(data))
    pathlib.Path(os.environ["KEYBOARD_INPUT"]).write_bytes(data)
finally:
    termios.tcsetattr(0, termios.TCSANOW, saved)
"""
                launcher = subprocess.Popen(
                    ["bash", str(self.vm / "run.sh"), str(self.project), "true"],
                    env=dict(
                        self.env, QUIET="1", TEST_FC_STATUS=str(status),
                        TEST_FC_LOG="", TEST_FC_WAIT="0",
                        TEST_FC_HOOK="python3 -c " + shlex.quote(hook),
                        KEYBOARD_READY=str(ready), KEYBOARD_INPUT=str(received),
                    ),
                    stdin=slave, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                    start_new_session=True, preexec_fn=make_controlling_tty,
                )
                try:
                    wait_for(lambda: ready.exists() or launcher.poll() is not None)
                    self.assertIsNone(launcher.poll())
                    os.write(master, b"\x11\x1b\x03")
                    _, errors = launcher.communicate(timeout=10)
                    self.assertEqual(launcher.returncode, status, errors.decode())
                    self.assertEqual(received.read_bytes(), b"\x11\x1b\x03")
                    self.assertEqual(termios.tcgetattr(slave), original)
                finally:
                    if launcher.poll() is None:
                        os.killpg(launcher.pid, signal.SIGKILL)
                        launcher.communicate()
                    os.close(slave)
                    os.close(master)


if __name__ == "__main__":
    unittest.main()
