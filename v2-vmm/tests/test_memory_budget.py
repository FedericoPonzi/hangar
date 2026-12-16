import fcntl
import os
import unittest

from test_exit_status import LauncherFixture


class MemoryBudgetTests(LauncherFixture):
    def setUp(self):
        super().setUp()
        self.write_command(
            self.bin / "ip",
            'case "$*" in "link show fc-tap"*) n=${3#fc-tap}; [ "$n" -lt 3 ] ;; esac\n',
        )
        self.locks = self.vm / "run" / "locks"
        self.locks.mkdir(parents=True)
        self.fc_config = self.root / "fc-config.json"
        self.env["TEST_FC_CONFIG_OUT"] = str(self.fc_config)

    def live_vm(self, slot, mib):
        (self.locks / f"fc-tap{slot}.mem").write_text(f"{mib}\n")
        f = open(self.locks / f"fc-tap{slot}.lock", "w")
        self.addCleanup(f.close)
        fcntl.flock(f, fcntl.LOCK_EX)

    def launch(self, **env):
        self.env.update(env)
        return self.run_launcher(0, 1, "")

    def test_refuses_a_vm_that_would_exceed_the_budget(self):
        self.live_vm(0, 8192)
        result = self.launch(MEM_MIB="4096", VMM_MEM_BUDGET_MIB="12000")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("8192 MiB already reserved", result.stderr)
        self.assertIn("VMM_MEM_BUDGET_MIB=12000", result.stderr)
        self.assertFalse(self.fc_config.exists())
        # Refused before anything was exported or sudo was asked for.
        self.assertFalse(self.calls.exists() and self.calls.read_text())

    def test_admits_vms_that_fit_and_records_the_reservation(self):
        self.live_vm(0, 4096)
        self.env["TEST_FC_HOOK"] = f'cp "{self.locks}/fc-tap1.mem" "{self.root}/reserved"'
        result = self.launch(MEM_MIB="4096", VMM_MEM_BUDGET_MIB="8192")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "reserved").read_text(), "4096\n")

    def test_reservations_of_exited_vms_do_not_count(self):
        self.live_vm(0, 0)
        (self.locks / "fc-tap2.mem").write_text("8192\n")
        result = self.launch(MEM_MIB="8192", VMM_MEM_BUDGET_MIB="8192")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.locks / "fc-tap2.mem").exists())

    def test_default_budget_keeps_memory_for_the_host(self):
        meminfo = self.root / "meminfo"
        meminfo.write_text(f"MemTotal:       {8 * 1024 * 1024} kB\n")
        run = self.vm / "run.sh"
        run.write_text(run.read_text().replace("/proc/meminfo", str(meminfo)))
        del self.env["VMM_MEM_BUDGET_MIB"]
        refused = self.launch(MEM_MIB="8192")
        self.assertEqual(refused.returncode, 1, refused.stderr)
        self.assertIn("VMM_MEM_BUDGET_MIB=4096", refused.stderr)
        self.assertEqual(self.launch(MEM_MIB="4096").returncode, 0)

    def test_rejects_a_bad_vm_size(self):
        for mib in ("0", "abc", "-1"):
            with self.subTest(mib=mib):
                result = self.launch(MEM_MIB=mib)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("MEM_MIB must be a positive", result.stderr)


class FirecrackerCgroupTests(LauncherFixture):
    def setUp(self):
        super().setUp()
        self.log = self.root / "systemd"
        self.write_command(self.bin / "systemctl", f'echo "systemctl $*" >> "{self.log}"\n')
        self.write_command(
            self.bin / "systemd-run",
            f'echo "systemd-run $*" >> "{self.log}"\n'
            'while [ "$1" != -- ]; do shift; done; shift; exec "$@"\n',
        )
        self.cgroup = self.root / "cgroup"
        run = self.vm / "run.sh"
        run.write_text(run.read_text().replace("/sys/fs/cgroup", str(self.cgroup)))
        self.env.update(VMM_CGROUP="1", VMM_MEM_BUDGET_MIB="16384")

    def delegate(self, controllers):
        user = self.cgroup / f"user.slice/user-{os.getuid()}.slice/user@{os.getuid()}.service"
        user.mkdir(parents=True)
        (user / "cgroup.controllers").write_text(controllers + "\n")

    def test_firecracker_runs_in_a_capped_user_slice(self):
        self.delegate("cpu io memory pids")
        result = self.run_launcher(0, 1, "")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.log.read_text().splitlines()
        self.assertIn(
            "systemctl --user set-property --runtime copilot_wrapper_v2.slice "
            "MemoryHigh=16896M MemoryMax=17408M", calls)
        run = [c for c in calls if c.startswith("systemd-run ")]
        self.assertEqual(len(run), 1, calls)
        self.assertIn("--user --scope", run[0])
        self.assertIn("--slice=copilot_wrapper_v2.slice", run[0])
        self.assertIn("/firecracker --no-api", run[0])

    def test_without_a_memory_controller_it_warns_and_still_boots(self):
        self.delegate("cpu pids")
        result = self.run_launcher(0, 1, "")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("memory is not capped", result.stderr)
        self.assertFalse(self.log.exists())

    def test_opt_out_skips_systemd_silently(self):
        self.delegate("memory")
        self.env["VMM_CGROUP"] = "0"
        result = self.run_launcher(0, 1, "")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("not capped", result.stderr)
        self.assertFalse(self.log.exists())


if __name__ == "__main__":
    unittest.main()
