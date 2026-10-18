import fcntl
import os
import pty
import re
import shutil
import termios
import time
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_exit_status import VMM_DIR

SOURCE = (VMM_DIR / "vm-init.sh").read_text()


def reset_vm_body():
    match = re.search(r"^reset_vm\(\) \{\n.*?^\}\n", SOURCE, re.S | re.M)
    assert match, "reset_vm() not found in vm-init.sh"
    return match.group(0)


class ConsoleDrainTests(unittest.TestCase):
    # The 8250 UART sends ~16 bytes at a time; a reset before the tty has drained
    # loses the tail of the agent's last output (seen with `run.sh ... getent`).
    def test_every_reset_goes_through_reset_vm(self):
        rest = SOURCE.replace(reset_vm_body(), "")
        self.assertNotIn("reboot -f", rest)
        self.assertNotIn("sysrq-trigger", rest)

    def test_reset_vm_drains_the_console_before_rebooting(self):
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            calls = temp / "calls"
            for name, line in {
                "python3": 'case "$*" in *tcdrain*) echo drain >> "$CALLS";; esac',
                "busybox": 'echo "busybox $*" >> "$CALLS"',
                "sleep": 'echo sleep >> "$CALLS"',
            }.items():
                tool = temp / name
                tool.write_text(f"#!/bin/sh\n{line}\n")
                tool.chmod(0o755)
            console = temp / "console"
            console.write_text("")
            subprocess.run(
                [
                    "bash",
                    "-c",
                    f'CONSOLE="{console}"\n'
                    # Never let the test poke the host's sysrq.
                    + reset_vm_body().replace("/proc/sysrq-trigger", str(temp / "sysrq"))
                    + "reset_vm",
                ],
                env={**os.environ, "PATH": f"{temp}:{os.environ['PATH']}", "CALLS": str(calls)},
                check=False,
                timeout=20,
            )
            lines = calls.read_text().splitlines()
            self.assertIn("drain", lines)
            self.assertIn("busybox reboot -f", lines)
            self.assertLess(lines.index("drain"), lines.index("busybox reboot -f"), lines)



def session_script():
    match = re.search(r"^SESSION_SCRIPT='(.*)'$", SOURCE, re.M)
    assert match, "SESSION_SCRIPT not found in vm-init.sh"
    return match.group(1)


class SessionLeaderDrainTests(unittest.TestCase):
    # When the agent's session leader exits, the kernel hangs up ttyS0 and drops
    # unsent output, so the leader itself must drain before it exits.
    def run_leader(self, *argv):
        temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        calls = temp / "calls"
        shim = temp / "python3"
        shim.write_text(
            f'#!/bin/sh\necho "drain $*" >> "{calls}"\nexec {shutil.which("python3")} "$@"\n'
        )
        shim.chmod(0o755)
        primary, secondary = pty.openpty()
        self.addCleanup(os.close, primary)

        def become_leader():
            os.setsid()
            fcntl.ioctl(secondary, termios.TIOCSCTTY, 0)

        start = time.monotonic()
        proc = subprocess.run(
            ["bash", "-c", session_script(), "agent-session", *argv],
            stdin=secondary, stdout=secondary, stderr=secondary,
            env={**os.environ, "PATH": f"{temp}:{os.environ['PATH']}", "CALLS": str(calls)},
            preexec_fn=become_leader, timeout=20,
        )
        os.close(secondary)
        out = b""
        while True:
            try:
                chunk = os.read(primary, 4096)
            except OSError:
                break
            if not chunk:
                break
            out += chunk
        return proc.returncode, out.decode(), calls, time.monotonic() - start

    def test_command_keeps_its_argv_and_status(self):
        rc, out, _, _ = self.run_leader("bash", "-c", 'printf "<%s>" "$@"; exit 7', "sh", "a b", "")
        self.assertEqual(rc, 7)
        self.assertIn("<a b><>", out)

    def test_leader_drains_its_tty_before_exiting(self):
        rc, _, calls, elapsed = self.run_leader("true")
        self.assertEqual(rc, 0)
        self.assertIn("tcdrain", calls.read_text())
        self.assertLess(elapsed, 4, "drain stalled (SIGTTOU?)")


if __name__ == "__main__":
    unittest.main()
