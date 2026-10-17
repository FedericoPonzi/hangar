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


if __name__ == "__main__":
    unittest.main()
