import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_exit_status import VMM_DIR, LauncherFixture

SOURCE = (VMM_DIR / "vm-init.sh").read_text()


def function(name):
    match = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", SOURCE, re.S | re.M)
    assert match, f"{name}() not found in vm-init.sh"
    return match.group(0)


class LauncherTimingTests(LauncherFixture):
    def setUp(self):
        super().setUp()
        self.meta = self.root / "meta"
        self.meta.mkdir()
        self.env["TEST_META_DIR"] = str(self.meta)

    def timing_lines(self, stderr):
        return [l for l in stderr.splitlines() if l.startswith("[timing]")]

    def test_off_by_default(self):
        self.env["TEST_GUEST_TIMING"] = "init 0.40\\n"
        result = self.run_launcher(0, 1, "")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.timing_lines(result.stderr), [])
        self.assertFalse((self.meta / "timing").exists())

    def test_report_merges_host_and_guest_phases(self):
        self.env["VMM_TIMING"] = "1"
        self.env["TEST_GUEST_STATUS"] = "7"
        self.env["TEST_GUEST_TIMING"] = "init 0.40\\nnfs-config 0.95\\nagent-exit 2.50\\n"
        result = self.run_launcher(0, 1, "")
        self.assertEqual(result.returncode, 7, result.stderr)
        self.assert_cleaned_up()
        self.assertEqual((self.meta / "timing").read_text(), "1\n")
        lines = self.timing_lines(result.stderr)
        phases = [l.split()[-1] for l in lines]
        self.assertEqual(
            phases,
            ["start", "exported", "git-guard-start", "history-lock", "history-recovered", "history-copied",
             "disks", "git-guard-ready", "firecracker", "init", "nfs-config",
             "agent-exit", "exited", "unexported", "helpers-stopped", "history-saved",
             "project-finished", "cleaned-up"],
            lines,
        )
        times = [float(l.split()[2].lstrip("~").rstrip("s")) for l in lines]
        host_times = [t for t, l in zip(times, lines) if "~" not in l]
        self.assertEqual(host_times, sorted(host_times), lines)
        fc_start = times[phases.index("firecracker")]
        self.assertAlmostEqual(times[phases.index("init")] - fc_start, 0.40, places=2)
        self.assertAlmostEqual(times[phases.index("agent-exit")] - fc_start, 2.50, places=2)
        self.assertTrue(all(l.split()[1] == "guest" for l in lines if "~" in l), lines)

    def test_untrusted_guest_lines_are_dropped(self):
        self.env["VMM_TIMING"] = "1"
        self.env["TEST_GUEST_TIMING"] = (
            "init 0.40\\n\\033]0;pwned\\a 1.0\\nbad name 1.0\\nx 1e9\\nnet abc\\n"
            + "y" * 40 + " 1.0\\nagent-exit 2.5\\n"
        )
        result = self.run_launcher(0, 1, "")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("\033", result.stderr)
        phases = [l.split()[-1] for l in self.timing_lines(result.stderr)]
        self.assertIn("init", phases)
        self.assertIn("agent-exit", phases)
        for bad in ("pwned", "name", "x", "net", "y" * 40):
            self.assertNotIn(bad, phases)

    def test_report_without_guest_timings(self):
        self.env["VMM_TIMING"] = "1"
        result = self.run_launcher(3, 1, "")
        self.assertEqual(result.returncode, 3, result.stderr)
        phases = [l.split()[-1] for l in self.timing_lines(result.stderr)]
        self.assertEqual(phases[-6:], [
            "exited", "unexported", "helpers-stopped", "history-saved",
            "project-finished", "cleaned-up"])
        self.assertNotIn("init", phases)

    def test_git_guard_overlaps_history_work_but_finishes_before_boot(self):
        markers = self.root / "markers"
        markers.mkdir()
        self.env["TEST_GUARD_MARKERS"] = str(markers)
        common = self.vm.parent / "common"
        guard = common / "git-guard.py"
        guard_impl = self.root / "guard-impl.py"
        guard_impl.write_text(guard.read_text())
        db = self.vm / "session-db.py"
        db_impl = self.root / "db-impl.py"
        db_impl.write_text(db.read_text())
        barrier = """
import os, pathlib, runpy, sys, time
markers = pathlib.Path(os.environ["TEST_GUARD_MARKERS"])
def wait_for(name):
    deadline = time.monotonic() + 5
    while not (markers / name).exists():
        if time.monotonic() > deadline:
            sys.exit("operations did not overlap: " + name)
        time.sleep(0.01)
"""
        guard.write_text(barrier + f"""
action = sys.argv[1]
(markers / ("guard-copy" if action == "snapshot" else "guard-check")).touch()
wait_for("db-copy" if action == "snapshot" else "db-merge")
rc = runpy.run_path({str(guard_impl)!r})["main"](sys.argv)
if action == "snapshot" and rc == 0:
    (markers / "snapshot-done").touch()
sys.exit(rc)
""")
        db.write_text(barrier + f"""
action = sys.argv[1]
(markers / ("db-copy" if action == "snapshot" else "db-merge")).touch()
wait_for("guard-copy" if action == "snapshot" else "guard-check")
os._exit(runpy.run_path({str(db_impl)!r})["main"](sys.argv[1:]))
""")
        self.env["TEST_FC_HOOK"] = '[ -f "$TEST_GUARD_MARKERS/snapshot-done" ] || exit 96'
        result = self.run_launcher(0, 1, "")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("operations did not overlap", result.stderr)
        self.assertNotIn("kept", result.stderr)
        self.assert_cleaned_up()

    def test_failed_git_guard_snapshot_stops_before_boot(self):
        guard = self.vm.parent / "common" / "git-guard.py"
        guard.write_text("import sys\nsys.exit('guard snapshot failed')\n")
        self.env["TEST_FC_HOOK"] = 'touch "$HOME/booted"'
        result = self.run_launcher(0, 1, "")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("guard snapshot failed", result.stderr)
        self.assertFalse((self.root / "booted").exists())
        self.assert_cleaned_up()


class GuestTimingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.uptime = self.root / "uptime"
        self.status = self.root / "status"
        self.status.write_bytes(b"\0" * 4096)

    def run_guest(self, script, timing):
        subprocess.run(
            ["bash", "-c", f'UPTIME_FILE="{self.uptime}"; TIMING={timing}\n'
             + function("mark") + function("write_timings") + script],
            check=True,
            timeout=10,
        )

    def test_marks_land_after_the_exit_status_sector(self):
        script = (
            f'echo "0.41 0.30" > "{self.uptime}"; mark init\n'
            f'echo "2.50 1.00" > "{self.uptime}"; mark agent-exit\n'
            f'write_timings "{self.status}"\n'
        )
        self.run_guest(script, 1)
        data = self.status.read_bytes()
        self.assertEqual(len(data), 4096)
        self.assertEqual(data[:512], b"\0" * 512)
        self.assertEqual(data[512:].rstrip(b"\0"), b"init 0.41\nagent-exit 2.50\n")

    def test_nothing_written_unless_requested(self):
        self.run_guest(
            f'echo "0.41 0.30" > "{self.uptime}"; mark init; write_timings "{self.status}"\n', '""'
        )
        self.assertEqual(self.status.read_bytes(), b"\0" * 4096)

    def test_missing_uptime_is_harmless(self):
        self.run_guest(f'rm -f "{self.uptime}"; mark init; write_timings "{self.status}"\n', 1)
        self.assertEqual(self.status.read_bytes(), b"\0" * 4096)

    def test_vm_init_records_phases_before_the_status(self):
        for phase in ("init", "meta", "user", "network", "nfs-project", "nfs-config",
                      "agent-start", "agent-exit"):
            self.assertRegex(SOURCE, rf"(?m)^\s*mark {phase}$")
        self.assertLess(SOURCE.index("write_timings /dev/vdc"), SOURCE.rindex("dd of=/dev/vdc conv=fsync"))


if __name__ == "__main__":
    unittest.main()
