import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from test_exit_status import VMM_DIR, LauncherFixture
from test_host_smoke import ROOTFS_SOURCES, copy_sources, rootfs_stamp

write_command = LauncherFixture.write_command


class BuildTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="vmm-build-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.vm = self.root / "vm"
        self.vm.mkdir()
        copy_sources(self.vm, ("build.sh", "stamps.sh", *ROOTFS_SOURCES))
        self.rootfs = self.vm / "rootfs.ext4"
        self.rootfs.write_text("OLD")
        self.stamp_file = self.vm / "rootfs.ext4.buildinfo"
        self.stamp_file.write_text("old-stamp\n")
        self.stamp = rootfs_stamp(self.vm)

        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        image = self.root / "image"
        (image / "sbin").mkdir(parents=True)
        (image / "etc").mkdir()
        self.image_tar = self.root / "image.tar"
        subprocess.run(["tar", "-C", str(image), "-cf", str(self.image_tar), "."], check=True)
        write_command(
            bin_dir / "docker",
            """
case "$1" in
  build) printf '%s\\0' "$@" > "$TEST_DOCKER_ARGV" ;;
  create) echo cid ;;
  export) cat "$TEST_IMAGE_TAR" ;;
esac
""",
        )
        write_command(bin_dir / "sudo", 'exec "$@"\n')
        write_command(bin_dir / "chown", "exit 0\n")
        write_command(
            bin_dir / "mkfs.ext4",
            """
cp "$TEST_ROOTFS" "$TEST_DURING"
cp "$4/usr/local/lib/copilot-wrapper/winsize.py" "$TEST_STAGED_AGENT"
cp "$4/usr/local/bin/xclip" "$TEST_STAGED_SHIM"
cp "$4/usr/local/lib/copilot-wrapper/harness.sh" "$TEST_STAGED_HARNESS"
[ -z "${TEST_MKFS_FAIL:-}" ] || exit 1
for target; do :; done
printf NEW > "$target"
""",
        )
        self.env = dict(
            os.environ,
            PATH=f"{bin_dir}:{os.environ['PATH']}",
            TEST_DOCKER_ARGV=str(self.root / "docker-argv"),
            TEST_IMAGE_TAR=str(self.image_tar),
            ROOTFS_SIZE_MB="1",
            TEST_ROOTFS=str(self.rootfs),
            TEST_DURING=str(self.root / "during-build"),
            TEST_STAGED_AGENT=str(self.root / "staged-agent"),
            TEST_STAGED_SHIM=str(self.root / "staged-shim"),
            TEST_STAGED_HARNESS=str(self.root / "staged-harness"),
        )
        self.env.pop("IMAGE_TAG", None)
        self.env.pop("COPILOT_VERSION", None)

    def build(self, *args, **extra):
        return subprocess.run(
            ["bash", str(self.vm / "build.sh"), *args],
            cwd=self.root,
            env=dict(self.env, **extra),
            capture_output=True,
            text=True,
            timeout=30,
        )

    def leftovers(self):
        return sorted(
            p.name
            for p in self.vm.iterdir()
            if p.name.startswith("rootfs") and p.name not in ("rootfs.ext4", "rootfs.ext4.buildinfo")
        )

    def test_failed_build_keeps_previous_rootfs_and_stamp(self):
        result = self.build(TEST_MKFS_FAIL="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.rootfs.read_text(), "OLD")
        self.assertEqual(self.stamp_file.read_text(), "old-stamp\n")
        self.assertEqual(self.leftovers(), [])

    def test_successful_build_replaces_rootfs_atomically(self):
        old_inode = self.rootfs.stat().st_ino
        with self.rootfs.open() as reader:
            result = self.build()
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(reader.read(), "OLD")
        self.assertEqual((self.root / "during-build").read_text(), "OLD")
        self.assertEqual(self.rootfs.read_text(), "NEW")
        self.assertNotEqual(self.rootfs.stat().st_ino, old_inode)
        self.assertEqual(self.stamp_file.read_text(), self.stamp + "\n")
        self.assertEqual(self.leftovers(), [])
        self.assertEqual(
            (self.root / "staged-agent").read_bytes(), (VMM_DIR / "winsize.py").read_bytes()
        )
        shim = self.root / "staged-shim"
        self.assertEqual(shim.read_bytes(), (VMM_DIR / "../common/clipboard/clip-shim").read_bytes())
        self.assertTrue(os.access(shim, os.X_OK))
        self.assertEqual(
            (self.root / "staged-harness").read_bytes(),
            (VMM_DIR / "../common/harness.sh").read_bytes(),
        )

    def test_build_selects_v2_and_preserves_version_override(self):
        result = self.build("2.3.4", COPILOT_VERSION="1.2.3")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        argv = (self.root / "docker-argv").read_bytes().decode().split("\0")[:-1]
        self.assertEqual(argv[0], "build")
        self.assertEqual(Path(argv[-1]).resolve(), self.root)
        for option, value in (
            ("--file", str(self.root / "common/Dockerfile")),
            ("--target", "v2"),
            ("--build-arg", "COPILOT_VERSION=2.3.4"),
            ("-t", "fponzi-copilot-v2"),
        ):
            self.assertEqual(argv[argv.index(option) + 1], value)

    def test_shared_dockerfile_change_invalidates_rootfs_stamp(self):
        result = self.build()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        dockerfile = self.root / "common/Dockerfile"
        with dockerfile.open("a") as f:
            f.write("\n# A newer toolchain\n")
        result = subprocess.run(
            ["bash", "-ec", 'source "$1/stamps.sh"; rootfs_stamp "$1"', "stamp", str(self.vm)],
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotEqual(result.stdout, self.stamp_file.read_text())


if __name__ == "__main__":
    unittest.main()
