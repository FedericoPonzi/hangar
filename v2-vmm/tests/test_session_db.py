import os
import runpy
import select
import signal
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_exit_status import VMM_DIR

# A trimmed copy of Copilot's session-store.db schema (schema_version 8).
SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE schema_version (version INTEGER NOT NULL);
INSERT INTO schema_version VALUES (8);
CREATE TABLE sessions (
    id TEXT PRIMARY KEY, cwd TEXT, summary TEXT,
    created_at TEXT DEFAULT (datetime('now')), updated_at TEXT DEFAULT (datetime('now')));
CREATE TABLE turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(id),
    turn_index INTEGER NOT NULL, user_message TEXT,
    UNIQUE(session_id, turn_index));
CREATE TABLE assistant_usage_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(id), model TEXT NOT NULL);
CREATE INDEX idx_turns_session ON turns(session_id);
CREATE VIRTUAL TABLE search_index USING fts5(
    content, session_id UNINDEXED, source_type UNINDEXED, source_id UNINDEXED);
CREATE TABLE dynamic_context_items (
    repository TEXT NOT NULL, name TEXT NOT NULL, content TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (repository, name));
"""


def connect(path):
    return sqlite3.connect(path, isolation_level=None, timeout=10)


def add_turn(db, session, index, text, when="2026-01-01 00:00:00"):
    db.execute(
        "INSERT INTO sessions (id, summary, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET updated_at = excluded.updated_at",
        (session, f"summary {session}", when))
    db.execute("INSERT OR REPLACE INTO turns (session_id, turn_index, user_message) VALUES (?, ?, ?)",
               (session, index, text))
    db.execute("INSERT INTO assistant_usage_events (session_id, model) VALUES (?, 'm')", (session,))
    db.execute("INSERT INTO search_index VALUES (?, ?, 'turn', ?)",
               (text, session, f"{session}:turn:{index}"))


def wait_for_progress(process, message, timeout=5):
    import time

    output = b""
    deadline = time.monotonic() + timeout
    while message.encode() not in output:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([process.stderr], [], [], remaining)[0]:
            raise AssertionError(f"Missing progress {message!r}: {output.decode()}")
        chunk = os.read(process.stderr.fileno(), 4096)
        if not chunk:
            raise AssertionError(f"Process exited before {message!r}: {output.decode()}")
        output += chunk
    return output.decode()


class SessionDbTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="session-db-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.master = self.root / "session-store.db"
        db = connect(self.master)
        db.executescript(SCHEMA)
        add_turn(db, "old", 0, "hello old")
        db.close()

    def tool(self, *args, check=True):
        result = subprocess.run(
            ["python3", str(VMM_DIR / "session-db.py"), *map(str, args)],
            capture_output=True, text=True, timeout=60)
        if check:
            self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def vm(self, name):
        private = self.root / name / "session-store.db"
        private.parent.mkdir()
        self.tool("snapshot", self.master, private)
        return private

    def rows(self, sql, *args):
        db = connect(self.master)
        try:
            return db.execute(sql, args).fetchall()
        finally:
            db.close()

    def turns(self):
        return self.rows("SELECT session_id, turn_index, user_message FROM turns ORDER BY 1, 2")

    def search(self, word):
        return sorted(r[0] for r in self.rows(
            "SELECT source_id FROM search_index WHERE search_index MATCH ?", word))

    def test_snapshot_is_a_wal_copy_of_the_master(self):
        private = self.vm("a")
        db = connect(private)
        self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        self.assertEqual(db.execute("SELECT session_id FROM turns").fetchall(), [("old",)])
        db.close()

    def test_untouched_snapshot_merges_to_nothing(self):
        private = self.vm("a")
        before = self.rows("SELECT count(*) FROM assistant_usage_events")
        self.tool("merge", self.master, private)
        self.assertEqual(self.rows("SELECT count(*) FROM assistant_usage_events"), before)
        self.assertEqual(self.turns(), [("old", 0, "hello old")])

    def test_parallel_vms_and_the_host_all_keep_their_sessions(self):
        a, b = self.vm("a"), self.vm("b")
        for private, session in ((a, "sa"), (b, "sb")):
            db = connect(private)
            add_turn(db, session, 0, f"first {session}", "2026-02-01 00:00:00")
            add_turn(db, session, 1, f"second {session}", "2026-02-01 00:00:01")
            db.close()
        host = connect(self.master)
        add_turn(host, "sh", 0, "first sh", "2026-02-01 00:00:00")
        host.close()
        self.tool("merge", self.master, a)
        self.tool("merge", self.master, b)
        self.assertEqual(self.turns(), [
            ("old", 0, "hello old"),
            ("sa", 0, "first sa"), ("sa", 1, "second sa"),
            ("sb", 0, "first sb"), ("sb", 1, "second sb"),
            ("sh", 0, "first sh"),
        ])
        self.assertEqual(self.search("first"), ["sa:turn:0", "sb:turn:0", "sh:turn:0"])
        self.assertEqual(self.rows("SELECT session_id, count(*) FROM assistant_usage_events GROUP BY 1"),
                         [("old", 1), ("sa", 2), ("sb", 2), ("sh", 1)])
        self.assertEqual(self.rows("SELECT id FROM sessions ORDER BY id"),
                         [("old",), ("sa",), ("sb",), ("sh",)])
        self.assertEqual(self.rows("PRAGMA integrity_check"), [("ok",)])

    def test_resumed_session_gets_new_turns_without_losing_others(self):
        a, b = self.vm("a"), self.vm("b")
        db = connect(a)
        add_turn(db, "old", 1, "resumed in a", "2026-03-01 00:00:00")
        db.close()
        db = connect(b)
        add_turn(db, "old", 2, "resumed in b", "2026-03-01 00:00:05")
        db.close()
        self.tool("merge", self.master, a)
        self.tool("merge", self.master, b)
        self.assertEqual(self.turns(), [
            ("old", 0, "hello old"), ("old", 1, "resumed in a"), ("old", 2, "resumed in b")])
        self.assertEqual(self.rows("SELECT updated_at FROM sessions WHERE id = 'old'"),
                         [("2026-03-01 00:00:05",)])

    def test_older_session_row_never_overwrites_a_newer_one(self):
        a = self.vm("a")
        host = connect(self.master)
        host.execute("UPDATE sessions SET summary = 'newest', updated_at = '2027-01-01' WHERE id = 'old'")
        host.close()
        db = connect(a)
        db.execute("UPDATE sessions SET summary = 'stale', updated_at = '2026-06-01' WHERE id = 'old'")
        db.close()
        self.tool("merge", self.master, a)
        self.assertEqual(self.rows("SELECT summary FROM sessions WHERE id = 'old'"), [("newest",)])

    def test_reindexed_search_rows_replace_their_old_copies(self):
        a, b = self.vm("a"), self.vm("b")
        db = connect(b)
        db.execute("DELETE FROM search_index WHERE session_id = 'old'")
        db.execute("INSERT INTO search_index VALUES ('hello again', 'old', 'turn', 'old:turn:0')")
        add_turn(db, "old", 1, "resumed in b", "2026-03-01")
        db.close()
        db = connect(a)
        add_turn(db, "sa", 0, "first sa", "2026-03-02")
        db.close()
        self.tool("merge", self.master, b)
        # a never touched "old", so its stale copy of that session's rows is ignored.
        self.tool("merge", self.master, a)
        self.assertEqual(
            self.rows("SELECT content FROM search_index WHERE session_id = 'old' ORDER BY 1"),
            [("hello again",), ("resumed in b",)])

    def test_a_stale_search_row_never_reverts_another_vms_update(self):
        a, b = self.vm("a"), self.vm("b")
        db = connect(b)
        db.execute("DELETE FROM search_index WHERE source_id = 'old:turn:0'")
        db.execute("INSERT INTO search_index VALUES ('hello again', 'old', 'turn', 'old:turn:0')")
        add_turn(db, "old", 1, "from b", "2026-03-01")
        db.close()
        db = connect(a)
        add_turn(db, "old", 2, "from a", "2026-03-02")
        db.close()
        self.tool("merge", self.master, b)
        self.tool("merge", self.master, a)
        self.assertEqual(
            self.rows("SELECT content FROM search_index WHERE session_id = 'old' ORDER BY 1"),
            [("from a",), ("from b",), ("hello again",)])

    def test_reindex_without_new_turns_is_merged(self):
        a = self.vm("a")
        db = connect(a)
        db.execute("UPDATE search_index SET content = 'reindexed' WHERE source_id = 'old:turn:0'")
        db.close()
        self.tool("merge", self.master, a)
        self.assertEqual(self.search("reindexed"), ["old:turn:0"])
        self.assertEqual(self.search("hello"), [])

    def test_search_preparation_does_not_hold_the_master_write_lock(self):
        private = self.vm("a")
        db = connect(private)
        add_turn(db, "vm", 0, "from vm")
        db.close()
        module = runpy.run_path(str(VMM_DIR / "session-db.py"))
        merge = module["merge"]
        original = module["virtual_rows"]
        checked = []

        def while_another_writer_is_active(db, schema, name):
            if schema == "p":
                writer = sqlite3.connect(self.master, isolation_level=None, timeout=0)
                try:
                    writer.execute("BEGIN IMMEDIATE")
                    writer.execute("INSERT OR IGNORE INTO sessions (id) VALUES ('concurrent')")
                    writer.execute("COMMIT")
                    checked.append(name)
                finally:
                    writer.close()
            yield from original(db, schema, name)

        try:
            with mock.patch.dict(merge.__globals__, virtual_rows=while_another_writer_is_active):
                merge(str(self.master), str(private))
            self.assertEqual(checked, ["search_index"])
            self.assertIn(("concurrent",), self.rows("SELECT id FROM sessions"))
            self.assertIn(("vm", 0, "from vm"), self.turns())
        finally:
            for db in module["KEEP_OPEN"]:
                db.close()

    def test_merge_reports_phases_and_elapsed_time(self):
        private = self.vm("a")
        result = self.tool("merge", self.master, private)
        for phase in ("preparing search index search_index", "waiting for database write lock",
                      "merging table turns", "merging search index search_index", "merge complete"):
            self.assertIn(phase, result.stderr)
        self.assertRegex(result.stderr, r"merge complete.*\d+\.\d+s")
        self.assertNotIn(" done (", result.stderr)
        self.assertNotIn("\r", result.stderr)

    def test_terminal_progress_reuses_line_and_finishes_before_errors(self):
        module = runpy.run_path(str(VMM_DIR / "session-db.py"))
        with mock.patch.object(module["sys"], "stderr") as terminal:
            terminal.isatty.return_value = True
            with module["phase"]("merging table turns"):
                pass
            with module["phase"]("next"):
                pass
            module["report"]("merge failed")
        output = "".join(call.args[0] for call in terminal.write.call_args_list)
        self.assertEqual(output.count("\n"), 1)
        self.assertIn("\rsession-db: merging table turns", output)
        self.assertIn("\rsession-db: next", output)
        self.assertIn("\rsession-db: merge failed", output)

    def test_snapshot_finishes_terminal_progress_line(self):
        private = self.vm("a")
        module = runpy.run_path(str(VMM_DIR / "session-db.py"))
        try:
            with mock.patch.object(module["sys"], "stderr") as terminal:
                terminal.isatty.return_value = True
                module["snapshot"](str(self.master), str(private))
            output = "".join(call.args[0] for call in terminal.write.call_args_list)
            self.assertTrue(output.endswith("\n"))
            self.assertEqual(output.count("\n"), 1)
        finally:
            for db in module["KEEP_OPEN"]:
                db.close()

    def test_broken_progress_pipe_keeps_committed_history_and_wal_files(self):
        private = self.vm("a")
        db = connect(private)
        add_turn(db, "vm", 0, "unmerged")
        db.close()
        inodes = {suffix: Path(f"{self.master}{suffix}").stat().st_ino
                  for suffix in ("-wal", "-shm")}
        read_fd, write_fd = os.pipe()
        os.close(read_fd)
        try:
            result = subprocess.run(
                ["python3", str(VMM_DIR / "session-db.py"), "merge",
                 str(self.master), str(private)],
                stdout=subprocess.PIPE, stderr=write_fd, timeout=5)
        finally:
            os.close(write_fd)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(
            {suffix: Path(f"{self.master}{suffix}").stat().st_ino for suffix in inodes}, inodes)
        self.assertEqual(self.rows("SELECT count(*) FROM assistant_usage_events WHERE session_id='vm'"),
                         [(1,)])

    def test_unexpected_error_does_not_close_the_master_connection(self):
        private = self.vm("a")
        inodes = {suffix: Path(f"{self.master}{suffix}").stat().st_ino
                  for suffix in ("-wal", "-shm")}
        script = """
import runpy, sys
def fail(db, name, since):
    raise RuntimeError("unexpected merge failure")
def inject(frame, event, arg):
    if event == "call" and frame.f_code.co_name == "main":
        frame.f_globals["merge_table"] = fail
        sys.settrace(None)
sys.settrace(inject)
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""
        result = subprocess.run(
            ["python3", "-c", script, str(VMM_DIR / "session-db.py"),
             "merge", str(self.master), str(private)],
            capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 1)
        self.assertIn("unexpected merge failure", result.stderr)
        self.assertEqual(
            {suffix: Path(f"{self.master}{suffix}").stat().st_ino for suffix in inodes}, inodes)

    def test_interrupting_a_lock_wait_is_prompt_and_preserves_history(self):
        private = self.vm("a")
        db = connect(private)
        add_turn(db, "vm", 0, "unmerged")
        db.close()
        writer = connect(self.master)
        writer.execute("BEGIN IMMEDIATE")
        try:
            with subprocess.Popen(
                ["python3", str(VMM_DIR / "session-db.py"), "merge",
                 str(self.master), str(private)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
            ) as process:
                try:
                    progress = wait_for_progress(process, "waiting for database write lock")
                    process.send_signal(signal.SIGINT)
                    _, stderr = process.communicate(timeout=5)
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.communicate()
            self.assertEqual(process.returncode, 130, progress + stderr.decode())
            self.assertIn("cancelled", stderr.decode())
            self.assertIn("retained", stderr.decode())
            self.assertTrue(private.exists())
            self.assertEqual(self.turns(), [("old", 0, "hello old")])
        finally:
            writer.execute("ROLLBACK")
            writer.close()
        self.tool("merge", self.master, private)
        self.assertIn(("vm", 0, "unmerged"), self.turns())

    def test_terminating_a_merge_rolls_back_partial_writes(self):
        private = self.vm("a")
        db = connect(private)
        add_turn(db, "vm", 0, "unmerged")
        db.close()
        script = """
import os, runpy, sys
module = runpy.run_path(sys.argv[1])
original = module["merge_table"]
def pause_after_turns(db, name, since):
    original(db, name, since)
    if name == "turns":
        print("partial writes ready", file=sys.stderr, flush=True)
        db.execute(
            "WITH RECURSIVE n(x) AS (VALUES (0) UNION ALL SELECT x+1 FROM n WHERE x<100000) "
            "SELECT sum(a.x+b.x) FROM n AS a CROSS JOIN n AS b").fetchone()
module["merge"].__globals__["merge_table"] = pause_after_turns
os._exit(module["main"](sys.argv[2:]))
"""
        with subprocess.Popen(
            ["python3", "-c", script, str(VMM_DIR / "session-db.py"),
             "merge", str(self.master), str(private)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
        ) as process:
            try:
                progress = wait_for_progress(process, "partial writes ready")
                process.send_signal(signal.SIGTERM)
                _, stderr = process.communicate(timeout=5)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.communicate()
        self.assertEqual(process.returncode, 143, progress + stderr.decode())
        self.assertIn("cancelled", stderr.decode())
        self.assertEqual(self.turns(), [("old", 0, "hello old")])
        self.assertEqual(self.rows("SELECT id FROM sessions"), [("old",)])
        self.tool("merge", self.master, private)
        self.assertEqual(self.rows("SELECT count(*) FROM assistant_usage_events WHERE session_id='vm'"),
                         [(1,)])

    def test_large_search_reindex_uses_bounded_sql_work(self):
        db = connect(self.master)
        try:
            db.execute("BEGIN")
            db.executemany("INSERT INTO search_index VALUES (?, ?, 'turn', ?)", [
                (f"body {i}", f"session-{i % 10}", f"bulk:{i}") for i in range(3000)])
            db.execute("COMMIT")
        finally:
            db.close()
        private = self.vm("a")
        db = connect(private)
        db.execute("UPDATE search_index SET content = 'reindexed ' || source_id")
        db.close()
        db = connect(self.master)
        try:
            db.execute("INSERT INTO search_index VALUES ('host only', 'host', 'turn', 'host:0')")
            db.execute("ATTACH DATABASE ? AS p", (str(private),))
            sql = db.execute(
                "SELECT sql FROM sqlite_master WHERE name = 'search_index'").fetchone()[0]
            module = runpy.run_path(str(VMM_DIR / "session-db.py"))
            steps = 0

            def limit_work():
                nonlocal steps
                steps += 1000
                return steps > 1_000_000

            # Bound VM instructions, not wall time: an unindexed nested scan is quadratic.
            db.set_progress_handler(limit_work, 1000)
            changed = module["prepare_virtual"](db, "search_index", sql, set())
            db.execute("BEGIN")
            module["merge_virtual"](db, "search_index", sql, changed)
            db.set_progress_handler(None, 0)
            db.execute("COMMIT")
            self.assertEqual(
                db.execute("SELECT content, source_id FROM search_index ORDER BY source_id").fetchall(),
                sorted(
                    db.execute("SELECT content, source_id FROM p.search_index").fetchall()
                    + [("host only", "host:0")], key=lambda row: row[1]))
        finally:
            db.set_progress_handler(None, 0)
            db.close()

    def test_search_reindex_preserves_duplicate_null_keys(self):
        db = connect(self.master)
        db.executemany("INSERT INTO search_index VALUES (?, NULL, 'turn', NULL)",
                       [("first old",), ("second old",)])
        db.close()
        private = self.vm("a")
        db = connect(private)
        db.execute("UPDATE search_index SET content = replace(content, 'old', 'new') "
                   "WHERE session_id IS NULL")
        db.close()
        self.tool("merge", self.master, private)
        self.assertEqual(self.rows(
            "SELECT content FROM search_index WHERE session_id IS NULL ORDER BY content"),
            [("first new",), ("second new",)])
        self.assertEqual(self.search("hello"), ["old:turn:0"])

    def test_multiple_search_indexes_and_a_new_index_merge_together(self):
        private = self.vm("a")
        db = connect(private)
        db.executescript("""
            CREATE VIRTUAL TABLE notes_search USING fts5(body, note_id UNINDEXED);
            INSERT INTO notes_search VALUES ('new note', 'note-1');
            UPDATE search_index SET content = 'reindexed';
        """)
        db.close()
        self.tool("merge", self.master, private)
        self.assertEqual(self.search("reindexed"), ["old:turn:0"])
        self.assertEqual(self.rows(
            "SELECT note_id FROM notes_search WHERE notes_search MATCH 'note'"), [("note-1",)])
        self.tool("merge", self.master, private)
        self.assertEqual(self.rows("SELECT count(*) FROM notes_search"), [(1,)])

    def test_the_masters_wal_and_shm_are_never_deleted(self):
        # VMs bind their private -wal/-shm over these paths: unlinking them on the
        # NFS server would silently detach those binds.
        before = {}
        for s in ("-wal", "-shm"):
            f = Path(f"{self.master}{s}")
            f.touch()
            before[s] = f.stat().st_ino
        a = self.vm("a")
        db = connect(a)
        add_turn(db, "sa", 0, "first sa")
        db.close()
        self.tool("merge", self.master, a)
        self.vm("b")  # again with frames in MASTER-wal
        self.assertEqual({s: Path(f"{self.master}{s}").stat().st_ino for s in before}, before)
        self.assertGreater(Path(f"{self.master}-wal").stat().st_size, 0)

    def test_keyed_rows_are_added_but_never_clobbered(self):
        host = connect(self.master)
        host.execute("INSERT INTO dynamic_context_items VALUES ('r', 'kept', 'host')")
        host.close()
        a = self.vm("a")
        db = connect(a)
        db.execute("UPDATE dynamic_context_items SET content = 'vm' WHERE name = 'kept'")
        db.execute("INSERT INTO dynamic_context_items VALUES ('r', 'new', 'vm')")
        db.close()
        self.tool("merge", self.master, a)
        self.assertEqual(self.rows("SELECT name, content FROM dynamic_context_items ORDER BY 1"),
                         [("kept", "host"), ("new", "vm")])

    def test_null_session_ids_do_not_duplicate_or_overwrite_distinct_records(self):
        db = connect(self.master)
        db.executemany("INSERT INTO sessions (id, summary, updated_at) VALUES (NULL, ?, ?)",
                       [("existing", "2026-01-01"), ("existing", "2026-01-01")])
        db.close()
        private = self.vm("a")
        db = connect(private)
        db.execute("INSERT INTO sessions (id, summary, updated_at) "
                   "VALUES (NULL, 'new record', '2026-03-01')")
        db.close()
        for _ in range(2):
            self.tool("merge", self.master, private)
        self.assertEqual(self.rows(
            "SELECT summary, updated_at FROM sessions WHERE id IS NULL ORDER BY summary"),
            [("existing", "2026-01-01"), ("existing", "2026-01-01"),
             ("new record", "2026-03-01")])

    def test_many_null_session_ids_use_bounded_sql_work(self):
        db = connect(self.master)
        try:
            db.execute("BEGIN")
            db.executemany("INSERT INTO sessions (id, summary) VALUES (NULL, ?)",
                           [(f"orphan {i}",) for i in range(3000)])
            db.execute("COMMIT")
        finally:
            db.close()
        private = self.vm("a")
        db = connect(self.master)
        try:
            db.execute("ATTACH DATABASE ? AS p", (str(private),))
            module = runpy.run_path(str(VMM_DIR / "session-db.py"))
            steps = 0

            def limit_work():
                nonlocal steps
                steps += 1000
                return steps > 1_000_000

            db.execute("BEGIN")
            db.set_progress_handler(limit_work, 1000)
            module["merge_table"](db, "sessions", 0)
            db.set_progress_handler(None, 0)
            db.execute("COMMIT")
            self.assertEqual(db.execute(
                "SELECT count(*) FROM sessions WHERE id IS NULL").fetchone()[0], 3000)
        finally:
            db.set_progress_handler(None, 0)
            db.close()

    def test_schema_added_by_a_newer_agent_reaches_the_master(self):
        a = self.vm("a")
        db = connect(a)
        db.executescript("""
            ALTER TABLE sessions ADD COLUMN host_type TEXT;
            CREATE TABLE notes (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, body TEXT);
            UPDATE schema_version SET version = 9;
        """)
        add_turn(db, "sa", 0, "first sa", "2026-02-01")
        db.execute("UPDATE sessions SET host_type = 'cli' WHERE id = 'sa'")
        db.execute("INSERT INTO notes (session_id, body) VALUES ('sa', 'note')")
        db.close()
        self.tool("merge", self.master, a)
        self.assertEqual(self.rows("SELECT host_type FROM sessions WHERE id = 'sa'"), [("cli",)])
        self.assertEqual(self.rows("SELECT body FROM notes"), [("note",)])
        self.assertEqual(self.rows("SELECT version FROM schema_version"), [(9,)])

    def test_first_run_without_a_master(self):
        self.master.unlink()
        a = self.vm("a")
        db = connect(a)
        db.executescript(SCHEMA)
        add_turn(db, "sa", 0, "first sa")
        db.close()
        self.tool("merge", self.master, a)
        self.assertEqual(self.turns(), [("sa", 0, "first sa")])
        self.assertEqual(self.search("first"), ["sa:turn:0"])
        self.assertEqual(self.rows("SELECT version FROM schema_version"), [(8,)])
        self.assertEqual(self.rows("PRAGMA journal_mode"), [("wal",)])

    def test_empty_master_file_counts_as_missing(self):
        self.master.write_bytes(b"")
        a = self.vm("a")
        db = connect(a)
        db.executescript(SCHEMA)
        add_turn(db, "sa", 0, "first sa")
        db.close()
        self.tool("merge", self.master, a)
        self.assertEqual(self.turns(), [("sa", 0, "first sa")])

    def test_failed_merge_reports_and_changes_nothing(self):
        a = self.vm("a")
        db = connect(a)
        add_turn(db, "sa", 0, "first sa", "2026-02-01")
        db.close()
        self.master.write_bytes(b"not a database" * 100)
        result = self.tool("merge", self.master, a, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("session-db", result.stderr)
        self.assertEqual(self.master.read_bytes(), b"not a database" * 100)
        self.assertTrue(a.exists())

    def test_bad_usage(self):
        self.assertEqual(self.tool("nope", check=False).returncode, 2)
        self.assertNotEqual(self.tool("merge", self.master, self.root / "missing.db", check=False).returncode, 0)


if __name__ == "__main__":
    unittest.main()
