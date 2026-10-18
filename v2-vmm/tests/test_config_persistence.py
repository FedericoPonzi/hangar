import json
import unittest

from test_exit_status import LauncherFixture


class LiveConfigTests(LauncherFixture):
    def setUp(self):
        super().setUp()
        self.meta = self.root / "meta"
        self.meta.mkdir()
        self.config_out = self.root / "vm-config.json"
        self.env.update(TEST_META_DIR=str(self.meta), TEST_FC_CONFIG_OUT=str(self.config_out))

    def test_config_dir_is_exported_live_not_copied(self):
        result = self.run_launcher(0, 1, "")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            f"-n {self.vm}/vmm-priv export 0 {self.project} {self.config}",
            self.calls.read_text().splitlines(),
        )
        self.assertEqual(
            (self.meta / "config_export").read_text(), f"{self.staging}/0/config\n"
        )
        drives = json.loads(self.config_out.read_text())["drives"]
        self.assertEqual(
            [d["drive_id"] for d in drives], ["rootfs", "meta", "status", "scratch"]
        )
        files = (self.root / "vm-config.json.files").read_text()
        self.assertNotIn("config.ext4", files)
        self.assert_cleaned_up()

    def test_host_config_is_left_exactly_as_the_vm_left_it(self):
        (self.config / "token.json").write_text("old\n")
        self.env["TEST_FC_HOOK"] = (
            f"printf 'new\\n' > '{self.config}/token.json'; rm '{self.config}/config.json'"
        )
        result = self.run_launcher(0, 1, "")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.config / "token.json").read_text(), "new\n")
        self.assertFalse((self.config / "config.json").exists())
        self.assertEqual(sorted(p.name for p in self.root.iterdir() if p.name.endswith(".lock")), [])

    def test_missing_config_dir_is_created(self):
        (self.config / "config.json").unlink()
        self.config.rmdir()
        result = self.run_launcher(0, 1, "")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.config.is_dir())

    def test_config_readonly_is_ignored_with_a_warning(self):
        self.env["CONFIG_READONLY"] = "1"
        result = self.run_launcher(0, 1, "")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("CONFIG_READONLY", result.stderr)
        self.env["CONFIG_READONLY"] = "0"
        result = self.run_launcher(0, 1, "")
        self.assertNotIn("CONFIG_READONLY", result.stderr)


if __name__ == "__main__":
    unittest.main()
