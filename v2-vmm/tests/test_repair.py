import fcntl
import os
from pathlib import Path
import runpy
import sqlite3
import subprocess
import tempfile
import unittest
from unittest import mock

from test_exit_status import VMM_DIR
from test_session_db import SCHEMA, add_turn


class RepairTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="history-repair-test-")
        self.addCleanup(temp.cleanup)
        self.config = Path(temp.name)
        self.private_root = self.config / ".copilot-wrapper-v2"
        self.private_root.mkdir()
        self.master = self.config / "session-store.db"
        self.private = self.private_root / "run.offline" / "session-store.db"
        self.private.parent.mkdir()
        for path, session in ((self.master, "host"), (self.private, "private")):
            db = sqlite3.connect(path, isolation_level=None)
            db.executescript(SCHEMA)
            add_turn(db, session, 0, f"history from {session}")
            db.execute("UPDATE search_index_data SET block = x'00' WHERE id > 10")
            db.close()
        self.base = Path(str(self.private) + ".base.json")
        self.base.write_text('{"keep": "unchanged"}\n')
        self.module = runpy.run_path(str(VMM_DIR / "repair.py"))
        self.repair = self.module["repair"]
        patch = mock.patch.dict(self.repair.__globals__, ensure_host=lambda: None)
        patch.start()
        self.addCleanup(patch.stop)

    def rows(self, path, sql):
        db = sqlite3.connect(path)
        try:
            return db.execute(sql).fetchall()
        finally:
            db.close()

    def test_repairs_master_and_private_search_without_losing_history(self):
        originals = {path: path.read_bytes() for path in (self.master, self.private)}
        backup = self.repair(self.config)
        self.assertEqual(backup.stat().st_mode & 0o777, 0o700)
        for path, session in ((self.master, "host"), (self.private, "private")):
            self.assertEqual(self.rows(path, "PRAGMA integrity_check"), [("ok",)])
            self.assertEqual(self.rows(
                path, "SELECT session_id, user_message FROM turns"),
                [(session, f"history from {session}")])
            self.assertEqual(self.rows(
                path, "SELECT session_id FROM search_index WHERE search_index MATCH 'history'"),
                [(session,)])
            saved = backup / "originals" / path.relative_to(self.config)
            self.assertEqual(saved.read_bytes(), originals[path])
        self.assertEqual(self.base.read_text(), '{"keep": "unchanged"}\n')
        self.assertEqual(
            (backup / "originals" / self.base.relative_to(self.config)).read_bytes(),
            self.base.read_bytes())

    def test_active_vm_owner_lock_prevents_any_backup_or_replacement(self):
        before = self.master.read_bytes()
        with (self.private.parent / "owner.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with self.assertRaisesRegex(self.module["RepairError"], "active"):
                self.repair(self.config)
        self.assertEqual(self.master.read_bytes(), before)
        self.assertEqual(list(self.config.glob("history-repair-*")), [])

    def test_active_recovery_lock_prevents_repairs(self):
        with (self.private_root / "lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with self.assertRaisesRegex(self.module["RepairError"], "active"):
                self.repair(self.config)
        self.assertEqual(list(self.config.glob("history-repair-*")), [])

    def test_open_database_connection_prevents_repairs(self):
        db = sqlite3.connect(self.master)
        try:
            db.execute("SELECT count(*) FROM sessions").fetchone()
            with self.assertRaisesRegex(self.module["RepairError"], "open"):
                self.repair(self.config)
        finally:
            db.close()
        self.assertEqual(list(self.config.glob("history-repair-*")), [])

    def test_protected_process_warns_without_blocking_offline_checks(self):
        process = mock.MagicMock()
        process.name = "3970"
        process.stat.return_value.st_uid = os.geteuid()
        process.__truediv__.return_value.read_text.return_value = "systemd\n"
        process.__truediv__.return_value.iterdir.side_effect = PermissionError("protected")
        with mock.patch.object(Path, "iterdir", return_value=iter([process])):
            with mock.patch.dict(self.repair.__globals__, log=mock.Mock()) as globals_:
                self.module["ensure_unused"]([self.master])
                self.assertIn("3970", globals_["log"].call_args[0][0])
                self.assertIn("Warning", globals_["log"].call_args[0][0])

    def test_protected_process_does_not_hide_an_open_database_in_another_process(self):
        protected = mock.MagicMock()
        protected.name = "3970"
        protected.stat.return_value.st_uid = os.geteuid()
        protected.__truediv__.return_value.read_text.return_value = "systemd\n"
        protected.__truediv__.return_value.iterdir.side_effect = PermissionError("protected")
        writer = mock.MagicMock()
        writer.name = "4000"
        writer.stat.return_value.st_uid = os.geteuid()
        writer.__truediv__.return_value.read_text.return_value = "copilot\n"
        fd = mock.Mock()
        fd.stat.return_value = self.master.stat()
        writer.__truediv__.return_value.iterdir.return_value = iter([fd])
        with mock.patch.object(Path, "iterdir", return_value=iter([protected, writer])):
            with self.assertRaisesRegex(self.module["RepairError"], "open in PID 4000"):
                self.module["ensure_unused"]([self.master])

    def test_rebuilds_out_of_order_pages_without_changing_row_identity(self):
        db = sqlite3.connect(self.master, isolation_level=None)
        db.execute("PRAGMA journal_mode = DELETE")
        db.executescript("""
            PRAGMA user_version = 7;
            PRAGMA application_id = 1234;
            CREATE TABLE notes (session_id TEXT, body TEXT);
            INSERT INTO notes (rowid, session_id, body) VALUES
                (42, 'host', 'first'), (84, 'host', 'second'), (100, 'host', 'third');
            CREATE TABLE counters (id INTEGER PRIMARY KEY AUTOINCREMENT);
            INSERT INTO counters VALUES (100);
            DELETE FROM counters;
            CREATE TABLE settings (k TEXT PRIMARY KEY, v TEXT) WITHOUT ROWID;
            INSERT INTO settings VALUES ('keep', 'value');
            CREATE TABLE audit (id INTEGER PRIMARY KEY, body TEXT);
            INSERT INTO audit VALUES (1, 'existing');
            CREATE TRIGGER audit_session AFTER INSERT ON sessions BEGIN
                INSERT INTO audit (body) VALUES ('new session');
            END;
            CREATE VIEW note_bodies AS SELECT body FROM notes;
        """)
        page = db.execute("SELECT rootpage FROM sqlite_master WHERE name='notes'").fetchone()[0]
        page_size = db.execute("PRAGMA page_size").fetchone()[0]
        db.close()
        data = bytearray(self.master.read_bytes())
        offset = (page - 1) * page_size
        self.assertEqual(data[offset], 13)
        # Reproduce the reported physical corruption: valid records, wrong B-tree cell order.
        first, second = data[offset + 8:offset + 10], data[offset + 10:offset + 12]
        data[offset + 8:offset + 10], data[offset + 10:offset + 12] = second, first
        self.master.write_bytes(data)
        self.assertNotEqual(self.rows(self.master, "PRAGMA integrity_check"), [("ok",)])
        self.repair(self.config)
        self.assertEqual(self.rows(self.master, "PRAGMA integrity_check"), [("ok",)])
        self.assertEqual(self.rows(self.master, "SELECT rowid, body FROM notes ORDER BY rowid"),
                         [(42, "first"), (84, "second"), (100, "third")])
        self.assertEqual(self.rows(self.master, "SELECT * FROM settings"), [("keep", "value")])
        self.assertEqual(self.rows(self.master, "SELECT count(*) FROM audit"), [(1,)])
        db = sqlite3.connect(self.master)
        try:
            self.assertEqual(db.execute("INSERT INTO counters DEFAULT VALUES").lastrowid, 101)
        finally:
            db.close()
        self.assertEqual(self.rows(self.master, "SELECT count(*) FROM note_bodies"), [(3,)])
        self.assertEqual(self.rows(self.master, "PRAGMA user_version"), [(7,)])
        self.assertEqual(self.rows(self.master, "PRAGMA application_id"), [(1234,)])

    def test_failed_candidate_leaves_every_original_untouched(self):
        self.private.write_bytes(b"not a database")
        originals = {path: path.read_bytes() for path in (self.master, self.private)}
        with self.assertRaises(sqlite3.DatabaseError):
            self.repair(self.config)
        for path, content in originals.items():
            self.assertEqual(path.read_bytes(), content)
        self.assertEqual(len(list(self.config.glob("history-repair-*"))), 1)

    def test_identical_duplicate_records_in_damaged_pages_are_preserved_once(self):
        db = sqlite3.connect(self.master, isolation_level=None)
        db.execute("PRAGMA journal_mode = DELETE")
        db.executescript("""
            CREATE TABLE metadata (id TEXT PRIMARY KEY, body TEXT);
            INSERT INTO metadata VALUES ('a', 'one'), ('b', 'two'), ('c', 'three');
        """)
        page = db.execute("SELECT rootpage FROM sqlite_master WHERE name='metadata'").fetchone()[0]
        page_size = db.execute("PRAGMA page_size").fetchone()[0]
        db.close()
        data = bytearray(self.master.read_bytes())
        offset = (page - 1) * page_size
        data[offset + 10:offset + 12] = data[offset + 8:offset + 10]
        self.master.write_bytes(data)
        self.repair(self.config)
        self.assertEqual(self.rows(self.master, "SELECT * FROM metadata ORDER BY id"),
                         [("a", "one"), ("c", "three")])

    def test_conflicting_duplicate_keys_abort_without_installation(self):
        db = sqlite3.connect(self.master, isolation_level=None)
        db.execute("PRAGMA journal_mode = DELETE")
        db.executescript("""
            CREATE TABLE metadata (id TEXT PRIMARY KEY, body TEXT);
            INSERT INTO metadata VALUES ('a', 'one'), ('b', 'two');
        """)
        page = db.execute("SELECT rootpage FROM sqlite_master WHERE name='metadata'").fetchone()[0]
        page_size = db.execute("PRAGMA page_size").fetchone()[0]
        db.close()
        data = bytearray(self.master.read_bytes())
        offset = data.index(b"btwo", (page - 1) * page_size, page * page_size)
        data[offset] = ord("a")
        self.master.write_bytes(data)
        original = self.master.read_bytes()
        with self.assertRaises((sqlite3.IntegrityError, self.module["RepairError"])):
            self.repair(self.config)
        self.assertEqual(self.master.read_bytes(), original)

    def test_undecodable_text_is_preserved_byte_for_byte(self):
        db = sqlite3.connect(self.master, isolation_level=None)
        db.execute("UPDATE turns SET user_message = CAST(x'80ff6869' AS TEXT)")
        db.close()
        self.repair(self.config)
        self.assertEqual(self.rows(
            self.master, "SELECT typeof(user_message), hex(user_message) FROM turns"),
            [("text", "80FF6869")])

    def test_explicit_salvage_archives_invalid_records_without_deleting_backups(self):
        db = sqlite3.connect(self.master, isolation_level=None)
        db.execute("PRAGMA ignore_check_constraints = ON")
        db.executescript("""
            CREATE TABLE damaged (id INTEGER PRIMARY KEY, body TEXT, valid INTEGER CHECK(valid=1));
            INSERT INTO damaged VALUES (1, 'keep in history', 1);
            INSERT INTO damaged VALUES (2, CAST(x'80ff6869' AS TEXT), 0);
        """)
        db.close()
        original = self.master.read_bytes()
        backup = self.repair(self.config, salvage_conflicts=True)
        self.assertEqual(self.rows(self.master, "SELECT id, body FROM damaged"),
                         [(1, "keep in history")])
        self.assertEqual((backup / "originals/session-store.db").read_bytes(), original)
        records = self.rows(backup / "conflicts.db",
                            "SELECT database_name, table_name, record_json FROM conflicts")
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0][:2], ("session-store.db", "damaged"))
        self.assertIn("gP9oaQ==", records[0][2])
        self.assertIn('"text-bytes"', records[0][2])
        self.assertEqual(self.rows(self.master, "PRAGMA integrity_check"), [("ok",)])

    def test_failed_install_restores_all_originals(self):
        originals = {path: path.read_bytes() for path in (self.master, self.private)}
        replace = os.replace

        def fail_private_install(src, dst):
            if "candidates" in Path(src).parts and Path(dst) == self.private:
                raise OSError("simulated installation failure")
            return replace(src, dst)

        with mock.patch.object(self.module["os"], "replace", side_effect=fail_private_install):
            with self.assertRaisesRegex(OSError, "simulated installation failure"):
                self.repair(self.config)
        for path, content in originals.items():
            self.assertEqual(path.read_bytes(), content)

    def test_committed_wal_frames_are_backed_up_and_preserved(self):
        db = sqlite3.connect(self.master, isolation_level=None)
        db.execute("PRAGMA journal_mode = WAL")
        db.execute("INSERT INTO sessions (id, summary) VALUES ('wal-only', 'preserve me')")
        # Model the helper's os._exit: WAL/SHM survive without an open connection.
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp)
            for suffix in ("", "-wal", "-shm"):
                (source / ("session-store.db" + suffix)).write_bytes(
                    Path(str(self.master) + suffix).read_bytes())
            db.close()
            for suffix in ("", "-wal", "-shm"):
                Path(str(self.master) + suffix).write_bytes(
                    (source / ("session-store.db" + suffix)).read_bytes())
        before_wal = Path(str(self.master) + "-wal").read_bytes()
        backup = self.repair(self.config)
        self.assertEqual(self.rows(
            self.master, "SELECT summary FROM sessions WHERE id='wal-only'"), [("preserve me",)])
        self.assertEqual((backup / "originals/session-store.db-wal").read_bytes(), before_wal)
        self.assertFalse(Path(str(self.master) + "-wal").exists())

    def test_corruption_outside_search_indexes_is_not_installed(self):
        repair_database = self.module["repair_database"]
        original_integrity = self.module["verify_integrity"]

        def reject(path, db):
            original_integrity(path, db)
            raise self.module["RepairError"]("remaining non-search corruption")

        before = self.master.read_bytes()
        with mock.patch.dict(repair_database.__globals__, verify_integrity=reject):
            with self.assertRaisesRegex(self.module["RepairError"], "remaining non-search"):
                self.repair(self.config)
        self.assertEqual(self.master.read_bytes(), before)

    def test_recovery_import_preserves_raw_text_and_archives_rejected_and_unassigned_rows(self):
        sql = self.config / "recovery.sql"
        sql.write_bytes(
            b".dbconfig defensive off\nBEGIN;\n"
            b"CREATE TABLE notes (id TEXT, body TEXT);\n"
            b"INSERT OR IGNORE INTO notes(rowid, id, body) VALUES (42, 'a', '\x80\xffhi');\n"
            b"INSERT OR IGNORE INTO notes(rowid, id, body) VALUES (84, 'a', 'conflict');\n"
            b"CREATE UNIQUE INDEX notes_by_id ON notes(id);\n"
            b"CREATE TABLE __wrapper_recovery_unassigned (rootpgno, id, c0);\n"
            b"INSERT OR IGNORE INTO __wrapper_recovery_unassigned VALUES (99, 123, 'orphan');\n"
            b"COMMIT;\n")
        archive = self.module["open_archive"](self.config / "conflicts.db")
        try:
            target = self.config / "recovered.db"
            self.module["import_recovery"](sql, target, archive, "source.db")
            self.assertEqual(self.rows(target, "SELECT rowid, id, hex(body) FROM notes"),
                             [(42, "a", "80FF6869")])
            self.assertEqual(self.rows(target, "SELECT name FROM sqlite_master "
                                      "WHERE name='__wrapper_recovery_unassigned'"), [])
            records = archive.execute("SELECT table_name, record_json FROM conflicts").fetchall()
            self.assertEqual(len(records), 2)
            self.assertIn("conflict", records[0][1])
            self.assertIn("orphan", records[1][1])
            self.assertEqual(sql.read_bytes().count(b"INSERT OR IGNORE"), 3)
        finally:
            archive.close()

    def test_page_recovery_fallback_repairs_unreadable_cells(self):
        cli = os.environ.get("SQLITE_RECOVER", "sqlite3")
        try:
            probe = subprocess.run([cli, ":memory:", ".recover --ignore-freelist"],
                                   capture_output=True)
        except FileNotFoundError:
            self.skipTest("recovery-enabled SQLite CLI not installed")
        if probe.returncode:
            self.skipTest("SQLite CLI lacks working .recover; set SQLITE_RECOVER")
        db = sqlite3.connect(self.master, isolation_level=None)
        db.execute("PRAGMA journal_mode = DELETE")
        db.execute("CREATE TABLE notes (body TEXT, padding TEXT)")
        db.executemany("INSERT INTO notes (rowid, body, padding) VALUES (?, ?, ?)",
                       [(42, "first", "x" * 3000), (84, "second", "x" * 3000),
                        (100, "third", "x" * 3000)])
        page = db.execute("SELECT rootpage FROM sqlite_master WHERE name='notes'").fetchone()[0]
        size = db.execute("PRAGMA page_size").fetchone()[0]
        db.close()
        data = bytearray(self.master.read_bytes())
        offset = (page - 1) * size
        self.assertEqual(data[offset], 5)
        cell = int.from_bytes(data[offset + 12:offset + 14], "big")
        leaf = int.from_bytes(data[offset + cell:offset + cell + 4], "big")
        offset = (leaf - 1) * size
        self.assertEqual(data[offset], 13)
        data[offset + 8:offset + 10] = b"\xff\xff"
        self.master.write_bytes(data)
        original = self.master.read_bytes()
        backup = self.repair(self.config, salvage_conflicts=True, sqlite_cli=cli)
        self.assertEqual(self.rows(self.master, "PRAGMA integrity_check"), [("ok",)])
        self.assertEqual(self.rows(self.master, "SELECT rowid, body FROM notes ORDER BY rowid"),
                         [(84, "second"), (100, "third")])
        self.assertEqual((backup / "originals/session-store.db").read_bytes(), original)
        self.assertTrue((backup / "candidates/recovery.sql").is_file())

    def test_incomplete_recovery_schema_is_not_installed(self):
        originals = {path: path.read_bytes() for path in (self.master, self.private)}
        rebuild = self.module["rebuild_database"]

        def unreadable_original(path, *args):
            if path.name == "session-store.db":
                raise sqlite3.DatabaseError("database disk image is malformed")
            return rebuild(path, *args)

        def empty_recovery(args, stdout, stderr):
            stdout.write(b"BEGIN;\nCOMMIT;\n")
            return subprocess.CompletedProcess(args, 0, stderr=b"")

        with mock.patch.dict(self.repair.__globals__, rebuild_database=unreadable_original):
            with mock.patch.object(self.module["subprocess"], "run", side_effect=empty_recovery):
                with self.assertRaisesRegex(self.module["RepairError"], "missing.*table"):
                    self.repair(self.config, salvage_conflicts=True)
        for path, content in originals.items():
            self.assertEqual(path.read_bytes(), content)

    def test_completed_host_writes_during_repair_are_not_replaced(self):
        repair_database = self.module["repair_database"]

        def repair_then_write(path, *args):
            repair_database(path, *args)
            if path.parent.name == "candidates":
                db = sqlite3.connect(self.master)
                try:
                    db.execute("INSERT INTO sessions (id, summary) VALUES ('new-host-row', 'keep')")
                    db.commit()
                finally:
                    db.close()

        with mock.patch.dict(self.repair.__globals__, repair_database=repair_then_write):
            with self.assertRaisesRegex(self.module["RepairError"], "changed during repair"):
                self.repair(self.config)
        self.assertEqual(self.rows(self.master, "SELECT summary FROM sessions WHERE id='new-host-row'"),
                         [("keep",)])

    def test_new_sidecars_during_repair_prevent_installation(self):
        repair_database = self.module["repair_database"]
        original = self.master.read_bytes()
        wal = Path(str(self.master) + "-wal")

        def repair_then_create_wal(path, *args):
            repair_database(path, *args)
            if path.parent.name == "candidates":
                wal.write_bytes(b"new sidecar")

        with mock.patch.dict(self.repair.__globals__, repair_database=repair_then_create_wal):
            with self.assertRaisesRegex(self.module["RepairError"], "changed during repair"):
                self.repair(self.config)
        self.assertEqual(self.master.read_bytes(), original)
        self.assertEqual(wal.read_bytes(), b"new sidecar")

    def test_standalone_unique_index_conflicts_are_archived_without_page_recovery(self):
        db = sqlite3.connect(self.master, isolation_level=None)
        db.execute("PRAGMA journal_mode = DELETE")
        db.executescript("""
            CREATE TABLE metadata (id TEXT, body TEXT);
            INSERT INTO metadata VALUES ('a', 'one'), ('b', 'two');
            CREATE UNIQUE INDEX metadata_id ON metadata(id);
        """)
        page = db.execute("SELECT rootpage FROM sqlite_master WHERE name='metadata'").fetchone()[0]
        size = db.execute("PRAGMA page_size").fetchone()[0]
        db.close()
        data = bytearray(self.master.read_bytes())
        offset = data.index(b"btwo", (page - 1) * size, page * size)
        data[offset] = ord("a")
        self.master.write_bytes(data)
        with mock.patch.object(self.module["subprocess"], "run") as recover:
            backup = self.repair(self.config, salvage_conflicts=True)
            recover.assert_not_called()
        self.assertEqual(self.rows(self.master, "SELECT * FROM metadata"), [("a", "one")])
        self.assertEqual(self.rows(backup / "conflicts.db", "SELECT table_name FROM conflicts"),
                         [("metadata",)])


if __name__ == "__main__":
    unittest.main()
