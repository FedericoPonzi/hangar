import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from test_exit_status import VMM_DIR, LauncherFixture

write_command = LauncherFixture.write_command


class InstallFirecrackerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="vmm-install-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.vm = self.root / "vm"
        self.vm.mkdir()
        shutil.copy2(VMM_DIR / "install-firecracker.sh", self.vm)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.calls = self.root / "calls"
        self.env = dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}",
                        TEST_CALLS=str(self.calls), TEST_ROOT=str(self.root))
        for key in ("FC_VERSION", "CI_VERSION", "KERNEL_SERIES", "KERNEL_FILE",
                    "FC_SHA256", "KERNEL_SHA256", "SYSTEM_INSTALL",
                    "ALLOW_UNVERIFIED_FIRECRACKER"):
            self.env.pop(key, None)
        write_command(self.bin / "uname", 'echo "$TEST_ARCH"\n')
        write_command(
            self.bin / "curl",
            """
output=""
while [ "$#" -gt 0 ]; do
  if [ "$1" = "-o" ]; then
    shift
    output=$1
  else
    url=$1
  fi
  shift
done
echo "$url" >> "$TEST_CALLS"
case "$url" in
  */releases/latest) echo https://github.com/firecracker-microvm/firecracker/releases/tag/v1.18.0 ;;
  *.tgz) cp "$TEST_ROOT/archive.tgz" "$output" ;;
  *.sha256.txt) cp "$TEST_ROOT/checksum" "$output" ;;
  *list-type=2*)
    echo '<ListBucketResult>'
    if [ "${TEST_EMPTY_BUCKET:-0}" != 1 ] &&
       [[ "$url" = *"prefix=firecracker-ci/v1.10/$TEST_ARCH/"* ]]; then
      for name in vmlinux-5.10.99 vmlinux-5.10.223 vmlinux-5.10.223.config; do
        echo "<Contents><Key>firecracker-ci/v1.10/$TEST_ARCH/$name</Key></Contents>"
      done
    fi
    echo '</ListBucketResult>'
    ;;
  */firecracker-ci/*/vmlinux-*) echo kernel > "$output" ;;
  *) echo "Unexpected URL: $url" >&2; exit 1 ;;
esac
""",
        )

    def install(self, arch="x86_64", **extra):
        release = f"release-v1.18.0-{arch}"
        release_dir = self.root / release
        release_dir.mkdir()
        write_command(release_dir / f"firecracker-v1.18.0-{arch}", "echo Firecracker v1.18.0\n")
        archive = self.root / "archive.tgz"
        subprocess.run(["tar", "-czf", str(archive), "-C", str(self.root), release], check=True)
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        (self.root / "checksum").write_text(f"{digest}  firecracker-v1.18.0-{arch}.tgz\n")
        return subprocess.run(
            ["bash", str(self.vm / "install-firecracker.sh")],
            env=dict(self.env, TEST_ARCH=arch, **extra),
            capture_output=True, text=True, timeout=10,
        )

    def test_latest_release_uses_independent_kernel_bucket(self):
        for arch in ("x86_64", "aarch64"):
            with self.subTest(arch=arch):
                (self.vm / "firecracker").unlink(missing_ok=True)
                result = self.install(arch)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual((self.vm / "vmlinux").read_text(), "kernel\n")
                self.assertIn(
                    f"/firecracker-ci/v1.10/{arch}/vmlinux-5.10.223\n",
                    self.calls.read_text(),
                )

    def test_matching_version_exits_after_resolving_latest(self):
        write_command(self.vm / "firecracker",
                      "echo 'Firecracker v1.18.0'\necho 'Build information'\n")
        (self.vm / "vmlinux").write_text("existing kernel\n")
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.calls.read_text().splitlines(), [
            "https://github.com/firecracker-microvm/firecracker/releases/latest",
        ])
        self.assertEqual((self.vm / "vmlinux").read_text(), "existing kernel\n")
        self.assertIn("already installed", result.stdout)

    def test_matching_pinned_version_needs_no_network(self):
        write_command(self.vm / "firecracker", "echo Firecracker v1.18.0\n")
        (self.vm / "vmlinux").write_text("existing kernel\n")
        result = self.install(FC_VERSION="v1.18.0")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.calls.exists())

    def test_older_version_is_upgraded(self):
        write_command(self.vm / "firecracker", "echo Firecracker v1.17.0\n")
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("/download/v1.18.0/", self.calls.read_text())
        self.assertIn("v1.18.0", (self.vm / "firecracker").read_text())

    def test_matching_version_still_fetches_missing_kernel(self):
        write_command(self.vm / "firecracker", "echo Firecracker v1.18.0\n")
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("/download/", self.calls.read_text())
        self.assertEqual((self.vm / "vmlinux").read_text(), "kernel\n")

    def test_matching_version_preserves_explicit_kernel_request(self):
        write_command(self.vm / "firecracker", "echo Firecracker v1.18.0\n")
        (self.vm / "vmlinux").write_text("existing kernel\n")
        result = self.install(CI_VERSION="v1.12", KERNEL_FILE="vmlinux-6.1.102")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = self.calls.read_text()
        self.assertNotIn("/download/", calls)
        self.assertIn("/firecracker-ci/v1.12/x86_64/vmlinux-6.1.102\n", calls)

    def test_matching_version_still_supports_system_install(self):
        write_command(self.vm / "firecracker", "echo Firecracker v1.18.0\n")
        (self.vm / "vmlinux").write_text("existing kernel\n")
        write_command(self.bin / "id", "echo 0\n")
        destination = self.root / "system-bin"
        destination.mkdir()
        result = self.install(SYSTEM_INSTALL="1", SYSTEM_INSTALL_DIR=str(destination))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("/download/", self.calls.read_text())
        self.assertEqual((destination / "firecracker").read_bytes(),
                         (self.vm / "firecracker").read_bytes())

    def test_broken_version_command_is_reinstalled(self):
        write_command(self.vm / "firecracker", "exit 1\n")
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("/download/v1.18.0/", self.calls.read_text())
        self.assertIn("could not read the installed Firecracker version", result.stderr)

    def test_explicit_kernel_bucket_and_file_are_preserved(self):
        result = self.install(FC_VERSION="v1.18.0", CI_VERSION="v1.12",
                              KERNEL_FILE="vmlinux-6.1.102")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = self.calls.read_text()
        self.assertNotIn("list-type=2", calls)
        self.assertIn("/firecracker-ci/v1.12/x86_64/vmlinux-6.1.102\n", calls)

    def test_missing_kernel_identifies_bucket(self):
        result = self.install(CI_VERSION="v1.18", TEST_EMPTY_BUCKET="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("firecracker-ci/v1.18/x86_64", result.stderr)
        self.assertFalse((self.vm / "vmlinux").exists())


if __name__ == "__main__":
    unittest.main()
