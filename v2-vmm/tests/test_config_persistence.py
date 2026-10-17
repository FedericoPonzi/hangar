import unittest

from test_exit_status import LauncherFixture


class ConfigPersistenceTests(LauncherFixture):
    def setUp(self):
        super().setUp()
        del self.env["CONFIG_READONLY"]
        guest = self.root / "guest-config"
        (guest / "session-state" / "abc").mkdir(parents=True)
        (guest / "session-state" / "abc" / "events.jsonl").write_text("{}\n")
        (guest / "config.json").write_text('{"refreshed": true}\n')
        self.env["TEST_GUEST_CONFIG"] = str(guest)

    def assert_merged(self, merged):
        session = self.config / "session-state" / "abc" / "events.jsonl"
        self.assertEqual(session.exists(), merged)
        self.assertEqual(
            (self.config / "config.json").read_text(),
            '{"refreshed": true}\n' if merged else "{}\n",
        )

    def test_default_persists_guest_state_for_existing_config(self):
        result = self.run_launcher(0, 1, "")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_merged(True)

    def test_readonly_opt_in_skips_existing_config(self):
        self.env["CONFIG_READONLY"] = "1"
        result = self.run_launcher(0, 1, "")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_merged(False)

    def test_readonly_opt_out_persists(self):
        self.env["CONFIG_READONLY"] = "0"
        result = self.run_launcher(0, 1, "")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_merged(True)

    def test_guest_deletions_reach_host(self):
        (self.config / "token.json").write_text("secret\n")
        old = self.config / "session-state" / "old"
        old.mkdir(parents=True)
        (old / "events.jsonl").write_text("{}\n")
        (self.config / "link").symlink_to("config.json")
        result = self.run_launcher(0, 1, "")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_merged(True)
        self.assertFalse((self.config / "token.json").exists())
        self.assertFalse(old.exists())
        self.assertFalse((self.config / "link").is_symlink())

    def test_deletion_keeps_host_changes_made_during_the_run(self):
        (self.config / "token.json").write_text("old\n")
        self.env["TEST_FC_HOOK"] = (
            f"printf 'new token\\n' > '{self.config}/token.json'; "
            f"printf 'other\\n' > '{self.config}/other-vm.json'"
        )
        result = self.run_launcher(0, 1, "")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.config / "token.json").read_text(), "new token\n")
        self.assertEqual((self.config / "other-vm.json").read_text(), "other\n")

    def test_empty_guest_dump_deletes_nothing(self):
        empty = self.root / "empty-guest"
        empty.mkdir()
        self.env["TEST_GUEST_CONFIG"] = str(empty)
        (self.config / "token.json").write_text("secret\n")
        result = self.run_launcher(0, 1, "")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.config / "token.json").exists())
        self.assertTrue((self.config / "config.json").exists())
        self.assertIn("not propagating deletions", result.stderr)

    def test_empty_config_and_empty_dump_is_quiet(self):
        (self.config / "config.json").unlink()
        empty = self.root / "empty-guest"
        empty.mkdir()
        self.env["TEST_GUEST_CONFIG"] = str(empty)
        result = self.run_launcher(0, 1, "")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("WARNING", result.stderr)

    def test_readonly_skip_deletes_nothing(self):
        self.env["CONFIG_READONLY"] = "1"
        (self.config / "token.json").write_text("secret\n")
        result = self.run_launcher(0, 1, "")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.config / "token.json").exists())


if __name__ == "__main__":
    unittest.main()
