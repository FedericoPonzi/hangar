import os
from pathlib import Path
import socket
import subprocess
import tempfile
import time
import unittest

from test_exit_status import VMM_DIR, LauncherFixture
from test_winsize import wait_for

CLIPBOARD = VMM_DIR.parent / "common" / "clipboard"


def fake_wl_copy(bin_dir, out):
    LauncherFixture.write_command(
        bin_dir / "wl-copy", f"cat > '{out}.tmp'; mv '{out}.tmp' '{out}'\n"
    )


class BridgeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="vmm-clip-")
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        (self.dir / "bin").mkdir()
        self.out = self.dir / "clip-out"
        fake_wl_copy(self.dir / "bin", self.out)
        self.env = dict(os.environ, PATH=f"{self.dir / 'bin'}:/usr/bin:/bin")

    def start_bridge(self, *extra):
        bridge = subprocess.Popen(
            ["python3", str(CLIPBOARD / "clip-bridge.py"), "clip.sock", *extra],
            cwd=self.dir,
            env=self.env,
        )
        self.addCleanup(lambda: bridge.poll() is None and (bridge.kill(), bridge.wait()))
        wait_for(lambda: (self.dir / "clip.sock").exists(), message="bridge socket")
        return bridge

    def test_shim_copies_through_unix_socket(self):
        self.start_bridge()
        self.assertEqual((self.dir / "clip.sock").stat().st_mode & 0o777, 0o600)
        subprocess.run(
            [str(CLIPBOARD / "clip-shim"), "-selection", "clipboard"],
            input="hello ✓".encode(),
            env=dict(self.env, COPILOT_CLIP_SOCK=str(self.dir / "clip.sock")),
            check=True,
            timeout=10,
        )
        wait_for(self.out.exists, message="copied text")
        self.assertEqual(self.out.read_text(), "hello ✓")

    def test_shim_rejects_malformed_vsock_address(self):
        result = subprocess.run(
            [str(CLIPBOARD / "clip-shim")],
            input=b"x",
            env=dict(self.env, COPILOT_CLIP_VSOCK="nonsense"),
            capture_output=True,
            timeout=10,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"COPILOT_CLIP_VSOCK", result.stderr)

    def test_bridge_exits_when_owner_exits(self):
        owner = subprocess.Popen(["sleep", "60"])
        self.addCleanup(lambda: owner.poll() is None and (owner.kill(), owner.wait()))
        bridge = self.start_bridge(str(owner.pid))
        time.sleep(0.2)
        self.assertIsNone(bridge.poll())
        owner.kill()
        owner.wait()
        self.assertEqual(bridge.wait(timeout=5), 0)


class LauncherClipboardTests(LauncherFixture):
    def setUp(self):
        super().setUp()
        self.out = self.root / "clip-out"
        fake_wl_copy(self.bin, self.out)
        self.meta = self.root / "meta"
        self.meta.mkdir()
        self.fds = self.root / "bridge-fds"
        self.env.update(TEST_META_DIR=str(self.meta), TEST_FC_CLIP_FDS=str(self.fds))

    def test_guest_copy_reaches_host_clipboard(self):
        self.env.update(TEST_FC_CLIP_SEND="from guest ✓", TEST_FC_CLIP_OUT=str(self.out))
        result = self.run_launcher(0, 1, "")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.out.read_text(), "from guest ✓")
        self.assertEqual((self.meta / "clipboard").read_text(), "1\n")
        lines = self.fds.read_text().splitlines()
        self.assertEqual(len([l for l in lines if l.startswith("pid ")]), 1, lines)
        self.assertFalse([l for l in lines if l.endswith(".lock")], lines)
        bridge = lines[0].split()[1]
        wait_for(lambda: not Path(f"/proc/{bridge}").exists(), message="bridge exit")
        self.assert_cleaned_up()

    def test_clipboard_can_be_disabled(self):
        self.env.update(CLIPBOARD="0")
        result = self.run_launcher(0, 1, "")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.meta / "clipboard").exists())
        self.assert_cleaned_up()


if __name__ == "__main__":
    unittest.main()
