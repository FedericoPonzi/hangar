import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_exit_status import VMM_DIR


def function(name):
    source = (VMM_DIR / "vm-init.sh").read_text()
    match = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", source, re.S | re.M)
    assert match, f"{name}() not found in vm-init.sh"
    return match.group(0)


class GuestPrivateDbTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.mnt = self.root / "config"
        (self.mnt / ".copilot-wrapper-v2" / "run.Ab12").mkdir(parents=True)
        (self.mnt / "session-store.db").write_bytes(b"master")
        self.calls = self.root / "calls"
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        for tool in ("mount", "umount"):
            (bin_dir / tool).write_text(
                f'#!/bin/sh\necho "{tool} $*" >> "{self.calls}"\n[ -z "$FAIL_{tool.upper()}" ]\n')
            (bin_dir / tool).chmod(0o755)
        self.path = f"{bin_dir}:/usr/bin:/bin"

    def run_bind(self, private_dir, *files, fail_mount=""):
        script = (function("bind_private_dbs") + function("unbind_private_dbs")
                  + 'log() { echo "LOG $*"; }\n'
                  + 'if bind_private_dbs "$@"; then echo BOUND; fi; unbind_private_dbs\n')
        return subprocess.run(
            ["bash", "-c", script, "bash", str(self.mnt), private_dir, *files],
            env={"PATH": self.path, "FAIL_MOUNT": fail_mount},
            capture_output=True, text=True)

    def calls_list(self):
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def test_binds_each_file_and_its_wal_and_shm(self):
        r = self.run_bind(".copilot-wrapper-v2/run.Ab12", "session-store.db")
        self.assertIn("BOUND", r.stdout, r.stdout + r.stderr)
        private = self.mnt / ".copilot-wrapper-v2" / "run.Ab12"
        binds = [f"mount --bind {private}/session-store.db{s} {self.mnt}/session-store.db{s}"
                 for s in ("", "-wal", "-shm")]
        unbinds = [f"umount {self.mnt}/session-store.db{s}" for s in ("-shm", "-wal", "")]
        self.assertEqual(self.calls_list(), binds + unbinds)
        for s in ("-wal", "-shm"):
            self.assertTrue((private / f"session-store.db{s}").exists())
            self.assertTrue((self.mnt / f"session-store.db{s}").exists())
        self.assertEqual((self.mnt / "session-store.db").read_bytes(), b"master")

    def test_nothing_to_bind(self):
        r = self.run_bind("")
        self.assertIn("BOUND", r.stdout)
        self.assertEqual(self.calls_list(), [])

    def test_rejects_a_private_dir_outside_the_run_area(self):
        for bad in ("../etc", "/etc", ".copilot-wrapper-v2/run.x/../../x", ".copilot-wrapper-v2/other",
                    ".copilot-wrapper-v2/run.Ab12\nx"):
            with self.subTest(bad=bad):
                r = self.run_bind(bad, "session-store.db")
                self.assertNotIn("BOUND", r.stdout)
                self.assertIn("LOG", r.stdout)
                self.assertEqual(self.calls_list(), [])

    def test_rejects_a_private_dir_the_host_did_not_create(self):
        r = self.run_bind(".copilot-wrapper-v2/run.Zz99", "session-store.db")
        self.assertNotIn("BOUND", r.stdout)
        self.assertEqual(self.calls_list(), [])

    def test_a_failed_bind_fails_and_undoes_the_rest(self):
        r = self.run_bind(".copilot-wrapper-v2/run.Ab12", "session-store.db", fail_mount="1")
        self.assertNotIn("BOUND", r.stdout)
        self.assertIn("LOG", r.stdout)
        self.assertEqual([c for c in self.calls_list() if c.startswith("mount")][1:], [])


class VmInitWiringTests(unittest.TestCase):
    def test_vm_init_binds_after_the_config_mount_and_unbinds_before_unmounting(self):
        source = (VMM_DIR / "vm-init.sh").read_text()
        bind = source.index('bind_private_dbs "${CONFIG_MNT}" "${PRIVATE_DIR}" "${HARNESS_SQLITE[@]}"')
        self.assertLess(source.index('nfs_mount "${CONFIG_EXPORT}" "${CONFIG_MNT}"'), bind)
        self.assertLess(source.index("unbind_private_dbs\n"), source.index('umount "${CONFIG_MNT}"'))
        self.assertIn("/run/vm-meta/private_dir", source)


if __name__ == "__main__":
    unittest.main()
