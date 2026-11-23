import json
from pathlib import Path
import unittest

from test_exit_status import LauncherFixture


class RootfsOverlayTests(LauncherFixture):
    def boot(self, **env):
        self.config_out = self.root / "vm-config.json"
        self.mkfs_log = self.root / "mkfs.log"
        self.env.update(
            TEST_FC_CONFIG_OUT=str(self.config_out),
            TEST_MKFS_LOG=str(self.mkfs_log),
            **env,
        )
        result = self.run_launcher(status=0, quiet=1, log="")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        config = json.loads(self.config_out.read_text())
        files = {}
        for line in (self.root / "vm-config.json.files").read_text().splitlines():
            path, size = line.rsplit(" ", 1)
            files[Path(path).name] = int(size)
        return config, files

    def test_default_cpu_count_is_six(self):
        self.env.pop("VCPUS", None)
        config, _ = self.boot()
        self.assertEqual(config["machine-config"]["vcpu_count"], 6)

    def test_cpu_override_is_preserved(self):
        config, _ = self.boot(VCPUS="4")
        self.assertEqual(config["machine-config"]["vcpu_count"], 4)

    def test_default_memory_is_eight_gib(self):
        self.env.pop("MEM_MIB", None)
        config, _ = self.boot()
        self.assertEqual(config["machine-config"]["mem_size_mib"], 8192)

    def test_memory_override_is_preserved(self):
        config, _ = self.boot(MEM_MIB="12288")
        self.assertEqual(config["machine-config"]["mem_size_mib"], 12288)

    def test_shared_rootfs_is_attached_read_only_without_a_copy(self):
        config, files = self.boot()
        rootfs = config["drives"][0]
        self.assertEqual(rootfs["drive_id"], "rootfs")
        self.assertEqual(rootfs["path_on_host"], str(self.vm / "rootfs.ext4"))
        self.assertTrue(rootfs["is_read_only"])
        self.assertNotIn("rootfs.ext4", files)
        boot_args = config["boot-source"]["boot_args"].split()
        self.assertIn("ro", boot_args)
        self.assertNotIn("rw", boot_args)

    def test_each_run_gets_a_fresh_sparse_scratch_disk(self):
        config, files = self.boot(SCRATCH_MB="64")
        # vm-init.sh overlays the root onto /dev/vdd, the fourth drive.
        self.assertEqual(len(config["drives"]), 4)
        scratch = config["drives"][3]
        self.assertEqual(scratch["drive_id"], "scratch")
        self.assertFalse(scratch["is_read_only"])
        name = Path(scratch["path_on_host"]).name
        self.assertEqual(files[name], 64 * 1024 * 1024)
        mkfs = [line for line in self.mkfs_log.read_text().splitlines()
                if line.endswith(scratch["path_on_host"])]
        self.assertEqual(len(mkfs), 1)
        self.assertNotIn("-d", mkfs[0].split())
        self.assert_cleaned_up()

    def test_invalid_scratch_size_is_rejected(self):
        self.env.update(SCRATCH_MB="lots")
        result = self.run_launcher(status=0, quiet=1, log="")
        self.assertEqual(result.returncode, 1)
        self.assertIn("SCRATCH_MB", result.stderr)


if __name__ == "__main__":
    unittest.main()
