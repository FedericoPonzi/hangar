import fcntl
import os
import signal
import sqlite3
import subprocess
import unittest

from test_exit_status import LauncherFixture
from test_session_db import SCHEMA, add_turn, wait_for_progress


PRIVATE = ".copilot-wrapper-v2"
# Runs as the fake Firecracker: act as the guest's agent on its private copy.
GUEST_WRITES = f"""
d="$TEST_CONFIG/$(cat "$TEST_META_DIR/private_dir")"
[ -f "$d/session-store.db" ] || {{ echo "no private db in $d" >&2; exit 97; }}
python3 - "$d/session-store.db" <<'PY'
import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1], isolation_level=None)
if not db.execute("SELECT 1 FROM sqlite_master").fetchone():
    db.executescript(os.environ["TEST_SCHEMA"])  # a fresh agent creates its schema
db.execute("INSERT INTO sessions (id, updated_at) VALUES ('vm', '2026-05-01')")
db.execute("INSERT INTO turns (session_id, turn_index, user_message) VALUES ('vm', 0, 'from the vm')")
db.close()
PY
"""


class PrivateDbTests(LauncherFixture):
    def setUp(self):
        super().setUp()
        self.meta = self.root / "meta"
        self.meta.mkdir()
        self.master = self.config / "session-store.db"
        db = sqlite3.connect(self.master, isolation_level=None)
        db.execute("PRAGMA journal_mode = WAL")
        db.executescript(SCHEMA)
        add_turn(db, "host", 0, "from the host", "2026-01-01")
        db.close()
        self.env.update(TEST_META_DIR=str(self.meta), TEST_CONFIG=str(self.config),
                        TEST_SCHEMA=SCHEMA)

    def turns(self):
        db = sqlite3.connect(self.master)
        try:
            return db.execute("SELECT session_id, user_message FROM turns ORDER BY 1").fetchall()
        finally:
            db.close()

    def leftovers(self):
        return sorted(p.name for p in (self.config / PRIVATE).glob("run.*"))

    def leftover(self, name, message):
        """A run dir whose launcher died before merging (as after a host crash)."""
        d = self.config / PRIVATE / name
        d.mkdir(parents=True)
        tool = str(self.vm / "session-db.py")
        subprocess.run(["python3", tool, "snapshot", str(self.master), str(d / "session-store.db")],
                       check=True)
        db = sqlite3.connect(d / "session-store.db", isolation_level=None)
        add_turn(db, name, 0, message, "2026-04-01")
        db.close()
        return d

    def test_vm_writes_a_private_copy_merged_on_exit(self):
        self.env["TEST_FC_HOOK"] = GUEST_WRITES
        result = self.run_launcher(0, 1, "")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex((self.meta / "private_dir").read_text(), rf"^{PRIVATE}/run\.[A-Za-z0-9]+\n$")
        self.assertEqual(self.turns(), [("host", "from the host"), ("vm", "from the vm")])
        self.assertEqual(self.leftovers(), [])
        self.assert_cleaned_up()

    def test_first_run_without_a_master_creates_it(self):
        for f in self.config.glob("session-store.db*"):
            f.unlink()
        self.env["TEST_FC_HOOK"] = GUEST_WRITES
        result = self.run_launcher(0, 1, "")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.turns(), [("vm", "from the vm")])

    def test_harness_without_sqlite_gets_no_private_dir(self):
        self.env.update(HARNESS="codex", AGENT_CONFIG_DIR=str(self.config))
        result = self.run_launcher(0, 1, "")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.meta / "private_dir").exists())
        self.assertFalse((self.config / PRIVATE).exists())

    def test_leftover_from_a_dead_run_is_merged_at_next_launch(self):
        self.leftover("run.dead01", "lost in a crash")
        result = self.run_launcher(0, 1, "")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(("run.dead01", "lost in a crash"), self.turns())
        self.assertEqual(self.leftovers(), [])

    def test_leftover_of_a_running_vm_is_left_alone(self):
        d = self.leftover("run.live01", "still running")
        with open(d / "owner.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            result = self.run_launcher(0, 1, "")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(("run.live01", "still running"), self.turns())
        self.assertEqual(self.leftovers(), ["run.live01"])

    def test_failed_merge_keeps_the_copy_and_warns(self):
        self.env["TEST_FC_HOOK"] = GUEST_WRITES + '\nrm "$d/session-store.db.base.json"\n'
        result = self.run_launcher(0, 1, "")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("session-db", result.stderr)
        self.assertIn("kept", result.stderr)
        self.assertEqual(len(self.leftovers()), 1)
        self.assertEqual(self.turns(), [("host", "from the host")])
        self.assert_cleaned_up()

    def test_unreadable_master_stops_before_boot(self):
        for f in self.config.glob("session-store.db*"):
            f.unlink()
        self.master.write_bytes(b"not a database" * 100)
        self.env["TEST_FC_HOOK"] = "touch \"$TEST_CONFIG/booted\""
        result = self.run_launcher(0, 1, "")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("session-store.db", result.stderr)
        self.assertFalse((self.config / "booted").exists())
        self.assertEqual(self.master.read_bytes(), b"not a database" * 100)
        self.assertEqual(self.leftovers(), [])
        self.assert_cleaned_up()

    def interrupt_launcher(self, signum, phase):
        env = dict(self.env, TEST_FC_STATUS="0", TEST_FC_LOG="", TEST_FC_WAIT="0", QUIET="1")
        with subprocess.Popen(
            ["bash", str(self.vm / "run.sh"), str(self.project), "true"],
            env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            start_new_session=True,
        ) as process:
            try:
                progress = wait_for_progress(process, phase)
                process.send_signal(signum)
                stdout, stderr = process.communicate(timeout=5)
            finally:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.communicate(timeout=5)
        self.assertEqual(process.returncode, 128 + signum, progress + stderr.decode())
        self.assert_cleaned_up()
        return progress + stderr.decode()

    def test_ctrl_c_during_exit_merge_keeps_history_for_recovery(self):
        self.env["TEST_FC_HOOK"] = GUEST_WRITES
        writer = sqlite3.connect(self.master, isolation_level=None)
        writer.execute("BEGIN IMMEDIATE")
        try:
            output = self.interrupt_launcher(signal.SIGINT, "waiting for database write lock")
            self.assertIn("kept", output)
            self.assertEqual(len(self.leftovers()), 1)
            self.assertEqual(self.turns(), [("host", "from the host")])
        finally:
            writer.close()
        self.env["TEST_FC_HOOK"] = ""
        result = self.run_launcher(0, 1, "")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.leftovers(), [])
        self.assertEqual(self.turns(), [("host", "from the host"), ("vm", "from the vm")])

    def test_terminating_recovery_stops_before_boot_and_keeps_history(self):
        self.leftover("run.dead01", "unmerged")
        self.env["TEST_FC_HOOK"] = 'touch "$TEST_CONFIG/booted"'
        writer = sqlite3.connect(self.master, isolation_level=None)
        writer.execute("BEGIN IMMEDIATE")
        try:
            output = self.interrupt_launcher(signal.SIGTERM, "waiting for database write lock")
            self.assertIn("Recovering", output)
            self.assertIn("kept", output)
            self.assertEqual(self.leftovers(), ["run.dead01"])
            self.assertFalse((self.config / "booted").exists())
        finally:
            writer.close()

    def test_cancelling_the_recovery_lock_wait_is_prompt(self):
        root = self.config / PRIVATE
        root.mkdir()
        with open(root / "lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.interrupt_launcher(signal.SIGINT, "Waiting for session history recovery lock")
        self.assertEqual(self.leftovers(), [])

    def test_cancelling_a_pending_git_snapshot_is_prompt_and_stops_before_boot(self):
        guard = self.vm.parent / "common" / "git-guard.py"
        guard.write_text("""
import sys, time
if sys.argv[1] == "snapshot":
    print("waiting for git snapshot", file=sys.stderr, flush=True)
    time.sleep(60)
else:
    sys.exit("git snapshot was interrupted")
""")
        self.env["TEST_FC_HOOK"] = 'touch "$TEST_CONFIG/booted"'
        self.interrupt_launcher(signal.SIGINT, "waiting for git snapshot")
        self.assertFalse((self.config / "booted").exists())
        self.assertEqual(self.turns(), [("host", "from the host")])

    def test_cancellation_before_snapshot_pid_registration_still_stops_the_child(self):
        common = self.vm.parent / "common"
        project = common / "project.sh"
        project.write_text(project.read_text().replace(
            "GIT_GUARD_PID=$!", 'kill -INT "$$"; GIT_GUARD_PID=$!'))
        (common / "git-guard.py").write_text("""
import os, pathlib, sys, time
if sys.argv[1] == "snapshot":
    time.sleep(1)
    pathlib.Path(os.environ["TEST_CONFIG"], "snapshot-was-not-cancelled").touch()
""")
        result = self.run_launcher(0, 1, "")
        self.assertEqual(result.returncode, 130, result.stderr)
        self.assertFalse((self.config / "snapshot-was-not-cancelled").exists())
        self.assert_cleaned_up()

    def close_progress_pipe_during_exit(self, cancel=False):
        self.env["TEST_FC_HOOK"] = GUEST_WRITES
        env = dict(self.env, TEST_FC_STATUS="0", TEST_FC_LOG="", TEST_FC_WAIT="0", QUIET="1")
        writer = sqlite3.connect(self.master, isolation_level=None)
        writer.execute("BEGIN IMMEDIATE")
        try:
            with subprocess.Popen(
                ["bash", str(self.vm / "run.sh"), str(self.project), "true"],
                env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                start_new_session=True,
            ) as process:
                try:
                    wait_for_progress(process, "waiting for database write lock")
                    process.stderr.close()
                    if cancel:
                        process.send_signal(signal.SIGINT)
                    else:
                        writer.execute("ROLLBACK")
                    process.communicate(timeout=10)
                finally:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
        finally:
            writer.close()
        self.assertEqual(process.returncode, 130 if cancel else 0)
        if cancel:
            self.assertEqual(len(self.leftovers()), 1)
            self.assertEqual(self.turns(), [("host", "from the host")])
        else:
            self.assertEqual(self.leftovers(), [])
            self.assertEqual(self.turns(), [("host", "from the host"), ("vm", "from the vm")])
        self.assert_cleaned_up()

    def test_broken_progress_pipe_does_not_abort_exit_cleanup(self):
        self.close_progress_pipe_during_exit()

    def test_ctrl_c_with_a_broken_progress_pipe_retains_history_and_cleans_up(self):
        self.close_progress_pipe_during_exit(cancel=True)


if __name__ == "__main__":
    unittest.main()
