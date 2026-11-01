import os
import signal
import subprocess

from test_exit_status import LauncherFixture


class ProvisioningTests(LauncherFixture):
    def test_existing_network_with_old_policy_is_upgraded(self):
        (self.staging / "lan-block-v2").unlink(missing_ok=True)
        (self.staging / "lan-block-v1").touch()
        self.env.pop("NO_AUTO_SETUP")
        self.write_command(
            self.vm / "setup-net.sh",
            'echo setup-net >> "$TEST_CALLS"; touch "$STAGING_ROOT/lan-block-v2"\n',
        )
        result = self.run_launcher(0, 1, "")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("setup-net", self.calls.read_text())

    def test_existing_network_without_lan_block_is_upgraded(self):
        (self.staging / "lan-block-v2").unlink()
        self.env.pop("NO_AUTO_SETUP")
        self.write_command(
            self.vm / "setup-net.sh",
            'echo setup-net >> "$TEST_CALLS"; touch "$STAGING_ROOT/lan-block-v2"\n',
        )
        result = self.run_launcher(0, 1, "")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("setup-net", self.calls.read_text())

    def test_manual_setup_cannot_launch_without_lan_block(self):
        (self.staging / "lan-block-v2").unlink()
        result = self.run_launcher(0, 1, "")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("LAN", result.stderr)
        self.assertIn("doctor.sh --fix", result.stderr)

    def test_concurrent_launches_build_rootfs_once(self):
        (self.vm / "rootfs.ext4").unlink()
        (self.vm / "rootfs.ext4.buildinfo").unlink()
        builds = self.root / "builds"
        stamp = self.vm / "stamp"
        stamp.write_text(self.expected_stamp + "\n")
        self.write_command(
            self.vm / "build.sh",
            f"""
echo start >> "{builds}"
# Hold the build until both launchers are mid-launch, so the second contends.
for _ in $(seq 100); do
  [ "$(ls "{self.vm / 'run'}" | grep -c '^starting\\.')" -ge 2 ] && break
  /bin/sleep 0.05
done
touch "{self.vm / 'rootfs.ext4'}"
cp "{stamp}" "{self.vm / 'rootfs.ext4.buildinfo'}"
echo end >> "{builds}"
""",
        )
        env = dict(
            self.env,
            TAP_POOL_SIZE="2",
            QUIET="1",
            TEST_FC_STATUS="0",
            TEST_FC_LOG="",
            TEST_FC_WAIT="0",
            TEST_FC_READY=str(self.root / "unused"),
        )
        del env["NO_AUTO_SETUP"]
        launchers = [
            subprocess.Popen(
                ["bash", str(self.vm / "run.sh"), str(self.project), "true"],
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
            for _ in range(2)
        ]
        try:
            for launcher in launchers:
                stdout, stderr = launcher.communicate(timeout=20)
                self.assertEqual(launcher.returncode, 0, stdout + stderr)
        finally:
            for launcher in launchers:
                try:
                    os.killpg(launcher.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        self.assertEqual(builds.read_text().split(), ["start", "end"])
