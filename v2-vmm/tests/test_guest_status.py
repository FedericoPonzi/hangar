from test_exit_status import LauncherFixture


class GuestStatusTests(LauncherFixture):
    def run_guest(self, guest_status, fc_status=0):
        self.env["TEST_GUEST_STATUS"] = guest_status
        return self.run_launcher(fc_status, 1, "")

    def test_guest_status_is_returned(self):
        for status in (0, 1, 7, 255):
            with self.subTest(status=status):
                self.calls.write_text("")
                result = self.run_guest(str(status))
                self.assertEqual(result.returncode, status, result.stderr)
                self.assertNotIn("did not report", result.stderr)
                self.assert_cleaned_up()

    def test_vmm_failure_takes_precedence(self):
        result = self.run_guest("7", fc_status=42)
        self.assertEqual(result.returncode, 42, result.stderr)

    def test_missing_or_invalid_guest_status_fails(self):
        for status in ("", "abc", "256", "-1"):
            with self.subTest(status=status):
                self.calls.write_text("")
                result = self.run_guest(status)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("did not report", result.stderr)
                self.assert_cleaned_up()
