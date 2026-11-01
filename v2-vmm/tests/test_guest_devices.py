import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from test_exit_status import VMM_DIR, LauncherFixture


class GuestDevicesTests(unittest.TestCase):
    def test_dev_fd_is_restored_after_devtmpfs_and_reads_the_callers_descriptors(self):
        source = (VMM_DIR / "vm-init.sh").read_text()
        start = source.index("mount -t devtmpfs")
        end = source.index("mark init", start)
        with tempfile.TemporaryDirectory(prefix="vmm-dev-test-") as temp:
            root = Path(temp)
            dev = root / "dev"
            dev.mkdir()
            bin_dir = root / "bin"
            bin_dir.mkdir()
            # Mimic devtmpfs hiding any links baked into the image.
            (dev / "fd").symlink_to("/wrong")
            LauncherFixture.write_command(bin_dir / "mount", """
if [ "$2" = devtmpfs ]; then rm -f "$4/fd"; fi
""")
            block = source[start:end].replace("/dev", str(dev))
            result = subprocess.run(
                ["bash", "-ec", 'log() { echo "$*"; }\n' + block],
                env=dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}"),
                capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertTrue((dev / "fd").is_symlink())
            self.assertEqual(os.readlink(dev / "fd"), "/proc/self/fd")
            data = root / "capture"
            data.write_text("screenshot-result\n")
            result = subprocess.run(
                ["bash", "-ec", 'cat "$1/fd/3" 3<"$2"', "bash", str(dev), str(data)],
                capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, data.read_text())


if __name__ == "__main__":
    unittest.main()
