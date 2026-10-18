import json
import os
from pathlib import Path
import shutil
import signal
import sqlite3
import subprocess
import tempfile
import time
import unittest

from test_session_db import SCHEMA
from test_host_smoke import (
    PRIV_SOURCES, ROOTFS_SOURCES, VMM_DIR, HostSmokeTests, copy_sources,
)

OVERLAP_SECONDS = 15

# One writer: one session's turns in Copilot's WAL session-store.db, plus a JSON
# file updated under a lock file like its settings. Runs until CONTROL says "stop".
WRITER = r'''
import fcntl, json, os, sqlite3, sys, time
name, cfg, out = sys.argv[1:4]
p = lambda f: os.path.join(cfg, f)
db = sqlite3.connect(p("session-store.db"), timeout=30, isolation_level=None)
db.execute("INSERT INTO sessions (id) VALUES (?)", (name,))
r = dict(commits=0, stale=0, increments=0, errors={}, commits_before_first_error=None)
open(p("ready-" + name), "w").close()
deadline = time.monotonic() + 150
while time.monotonic() < deadline:
    with open(p("control")) as f:
        if f.read().strip() == "stop":
            break
    try:
        db.execute("BEGIN IMMEDIATE")
        db.execute("INSERT INTO turns (session_id, turn_index) VALUES (?, ?)", (name, r["commits"]))
        db.execute("COMMIT")
        r["commits"] += 1
        if db.execute("SELECT count(*) FROM turns WHERE session_id = ?", (name,)).fetchone()[0] != r["commits"]:
            r["stale"] += 1
    except sqlite3.Error as e:
        key = f"{getattr(e, 'sqlite_errorname', '?')}: {e}"
        r["errors"][key] = r["errors"].get(key, 0) + 1
        if r["commits_before_first_error"] is None:
            r["commits_before_first_error"] = r["commits"]
        try:
            db.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        time.sleep(0.05)
    with open(p("counter.lock"), "w") as lock:
        fcntl.lockf(lock, fcntl.LOCK_EX)
        with open(p("counter.json")) as f:
            c = json.load(f)
        c[name] = c.get(name, 0) + 1
        with open(p("counter.tmp"), "w") as f:
            json.dump(c, f)
        os.replace(p("counter.tmp"), p("counter.json"))
        r["increments"] += 1
db.close()
with open(out, "w") as f:
    json.dump(r, f)
'''


@unittest.skipUnless(
    os.environ.get("VMM_HOST_SMOKE") == "1",
    "opt in with VMM_HOST_SMOKE=1 on a configured Linux/KVM host",
)
class SharedConfigTests(unittest.TestCase):
    """Concurrent sessions of one agent share its config dir over NFS."""

    setUpClass = HostSmokeTests.setUpClass

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="vmm-shared-config-"))
        self.vm = self.root / "vm"
        (self.vm / "run").mkdir(parents=True)
        locks = VMM_DIR / "run" / "locks"
        locks.mkdir(parents=True, exist_ok=True)
        (self.vm / "run" / "locks").symlink_to(locks, target_is_directory=True)
        copy_sources(self.vm, (
            "run.sh", "stop.sh", "stamps.sh", *ROOTFS_SOURCES,
            "firecracker.config.template.json", "../common/clipboard/clip-bridge.py",
            "session-db.py", *PRIV_SOURCES,
        ))
        for name in ("rootfs.ext4", "rootfs.ext4.buildinfo", "vmlinux", "firecracker"):
            (self.vm / name).symlink_to(VMM_DIR / name)
        self.config = self.root / "config"
        self.config.mkdir()
        (self.config / "control").write_text("run\n")
        (self.config / "counter.json").write_text("{}")
        db = sqlite3.connect(self.config / "session-store.db")
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(SCHEMA)
        db.close()
        self.writer = self.root / "writer.py"
        self.writer.write_text(WRITER)
        self.launchers = []
        self.passed = False

    def tearDown(self):
        (self.config / "control").write_text("stop\n")
        for _, proc, _ in self.launchers:
            try:
                proc.wait(timeout=60)
            except subprocess.TimeoutExpired:
                subprocess.run(["bash", str(self.vm / "stop.sh")], timeout=30, check=False)
                try:
                    proc.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    pass
            finally:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        if self.passed:
            shutil.rmtree(self.root)
        else:
            print(f"\nShared-config artifacts retained for diagnosis: {self.root}")

    def start_vm(self, name, argv=None):
        project = self.root / name
        project.mkdir(exist_ok=True)
        shutil.copy(self.writer, project / "writer.py")
        env = {k: os.environ[k] for k in ("PATH", "HOME", "TERM") if k in os.environ}
        env.update(NO_AUTO_SETUP="1", AUTO_TEARDOWN="0", QUIET="1", CLIPBOARD="0",
                   HARNESS="copilot", AGENT_CONFIG_DIR=str(self.config))
        log = (self.root / f"{name}.log").open("w")
        self.addCleanup(log.close)
        proc = subprocess.Popen(
            ["bash", str(self.vm / "run.sh"), str(project),
             *(argv or ["python3", "writer.py", name, "/home/appuser/.copilot", "result.json"])],
            env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
            preexec_fn=os.setpgrp,
        )
        self.launchers.append((name, proc, project / "result.json"))
        return proc

    def start_host_writer(self, name):
        out = self.root / f"{name}.json"
        log = (self.root / f"{name}.log").open("w")
        self.addCleanup(log.close)
        proc = subprocess.Popen(
            ["python3", str(self.writer), name, str(self.config), str(out)],
            stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
            preexec_fn=os.setpgrp,
        )
        self.launchers.append((name, proc, out))

    def wait_ready(self, names, host_writer=None):
        everyone = [*names, *([host_writer] if host_writer else [])]
        deadline = time.monotonic() + 150
        started = False
        while not all((self.config / f"ready-{n}").exists() for n in everyone):
            if host_writer and not started and all((self.config / f"ready-{n}").exists() for n in names):
                self.start_host_writer(host_writer)
                started = True
            for name, proc, _ in self.launchers:
                if proc.poll() is not None:
                    self.fail(f"{name} exited before writing; logs in {self.root}")
            if time.monotonic() > deadline:
                self.fail(f"writers never all started; logs in {self.root}")
            time.sleep(0.2)

    def run_writers(self, names, host_writer=None):
        for name in names:
            self.start_vm(name)
        self.wait_ready(names, host_writer)
        time.sleep(OVERLAP_SECONDS)
        (self.config / "control").write_text("stop\n")
        results = {}
        for name, proc, out in self.launchers:
            self.assertEqual(proc.wait(timeout=120), 0, (self.root / f"{name}.log").read_text())
            results[name] = json.loads(out.read_text())
        return results

    def check(self, results):
        print("\n" + json.dumps(results, indent=1))
        for name, r in results.items():
            with self.subTest(writer=name):
                self.assertGreater(r["commits"], 0)
                self.assertEqual(r["errors"], {})
                self.assertEqual(r["stale"], 0, "a writer did not see its own committed rows")
        self.assertEqual(self.master_turns(), {n: r["commits"] for n, r in results.items()},
                         "lost session history")
        self.assertEqual(list((self.config / ".copilot-wrapper-v2").glob("run.*")), [])
        counter = json.loads((self.config / "counter.json").read_text())
        self.assertEqual(counter, {n: r["increments"] for n, r in results.items()}, "lost locked updates")
        self.passed = True

    def master_turns(self):
        db = sqlite3.connect(self.config / "session-store.db")
        try:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            return dict(db.execute("SELECT session_id, count(*) FROM turns GROUP BY 1").fetchall())
        finally:
            db.close()

    def test_one_vm_alone(self):
        # Baseline: WAL SQLite over the NFS config mount with no other writer.
        self.check(self.run_writers(["vm-a"]))

    def test_two_vms_share_one_config(self):
        self.check(self.run_writers(["vm-a", "vm-b"]))

    def test_vm_and_host_share_one_config(self):
        # Same as running v1 (Docker, host kernel) next to v2 on one config dir.
        self.check(self.run_writers(["vm-a"], host_writer="host"))

    def test_killed_vm_history_is_merged_by_the_next_launch(self):
        proc = self.start_vm("vm-a")
        self.wait_ready(["vm-a"])
        time.sleep(3)
        os.killpg(proc.pid, signal.SIGKILL)   # run.sh and Firecracker: no cleanup runs
        proc.wait(timeout=30)
        self.launchers.clear()
        (left,) = (self.config / ".copilot-wrapper-v2").glob("run.*")
        db = sqlite3.connect(left / "session-store.db")
        written = db.execute("SELECT count(*) FROM turns WHERE session_id = 'vm-a'").fetchone()[0]
        db.close()
        self.assertGreater(written, 0)
        nxt = self.start_vm("vm-b", ["true"])
        self.assertEqual(nxt.wait(timeout=120), 0, (self.root / "vm-b.log").read_text())
        self.assertEqual(self.master_turns(), {"vm-a": written})
        self.assertEqual(list((self.config / ".copilot-wrapper-v2").glob("run.*")), [])
        self.passed = True


if __name__ == "__main__":
    unittest.main()
