#!/usr/bin/env python3
"""Offline rebuild of Copilot's master and private session-store databases."""

import argparse
import base64
from contextlib import ExitStack
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import signal
import sqlite3
import subprocess
import tempfile


class RepairError(Exception):
    pass


class RawText(bytes):
    pass


def decode_text(value):
    try:
        return value.decode("utf-8")
    except UnicodeDecodeError:
        return RawText(value)


def placeholder(value):
    return "CAST(? AS TEXT)" if isinstance(value, RawText) else "?"


def open_archive(path):
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE conflicts (database_name TEXT, table_name TEXT, "
               "reason TEXT, record_json TEXT)")
    return db


def archive_record(archive, label, name, columns, row, reason):
    values = [
        {"type": "text-bytes" if isinstance(value, RawText) else "blob",
         "base64": base64.b64encode(value).decode("ascii")}
        if isinstance(value, bytes) else value for value in row]
    archive.execute("INSERT INTO conflicts VALUES (?, ?, ?, ?)",
                    (label, name, str(reason), json.dumps({"columns": columns, "values": values})))


def log(message):
    try:
        print(message, flush=True)
    except OSError:
        pass


def quote(name):
    return '"' + name.replace('"', '""') + '"'


def ensure_host():
    if Path("/proc/1/comm").read_text().strip() == "vm-init":
        raise RepairError("Run this script on the host, not inside a wrapper VM.")


def database_files(path):
    return [p for suffix in ("", "-wal", "-shm") if (p := Path(str(path) + suffix)).exists()]


def database_state(databases):
    state = {}
    for database in databases:
        for path in database_files(database):
            info = path.lstat()
            state[path] = (info.st_dev, info.st_ino, info.st_size,
                           info.st_mtime_ns, info.st_ctime_ns)
    return state


def ensure_unused(databases):
    identities = {(p.stat().st_dev, p.stat().st_ino)
                  for database in databases for p in database_files(database)}
    for process in Path("/proc").iterdir():
        if not process.name.isdecimal():
            continue
        try:
            if process.stat().st_uid != os.geteuid():
                continue
            if (process / "comm").read_text().strip() == "firecracker":
                raise RepairError(f"Firecracker PID {process.name} is active; close all wrappers first.")
            for fd in (process / "fd").iterdir():
                try:
                    info = fd.stat()
                except FileNotFoundError:
                    continue
                if (info.st_dev, info.st_ino) in identities:
                    raise RepairError(
                        f"Database is open in PID {process.name}; close all Copilot sessions first.")
        except (FileNotFoundError, ProcessLookupError):
            continue
        except PermissionError:
            log(f"Warning: cannot inspect protected PID {process.name}; "
                "open-file checks are incomplete. Keep all Copilot sessions closed; "
                "wrapper locks and database-change checks remain enforced.")


def lock(stack, path):
    if path.is_symlink():
        raise RepairError(f"Refusing a symbolic-link lock: {path}")
    stream = stack.enter_context(path.open("a+b"))
    try:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as e:
        raise RepairError(f"A wrapper is active (lock held: {path}); close all sessions first.") from e


def sync_file(path):
    with path.open("rb") as stream:
        os.fsync(stream.fileno())


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def verify_integrity(path, db):
    result = db.execute("PRAGMA integrity_check(5)").fetchall()
    if result != [("ok",)]:
        raise RepairError(f"Integrity check still fails for {path}: {result}")


def copy_table(source, destination, name, without_rowid, archive=None, label=None):
    details = list(source.execute(f"PRAGMA table_xinfo({quote(name)})"))
    columns = [row[1] for row in details if row[6] == 0]
    keys = [row[1] for row in details if row[5]]
    keyed = bool(keys) and not (len(keys) == 1 and
                               next(row[2] for row in details if row[1] == keys[0]).upper() == "INTEGER")
    if not without_rowid:
        # Preserve rowids: private snapshots use them to identify newly appended events.
        alias = next((name for name in ("rowid", "_rowid_", "oid")
                      if name not in {column.lower() for column in columns}), None)
        if alias is None:
            raise RepairError(f"Cannot safely preserve rowids of {name}.")
        columns.insert(0, alias)
    listed = ", ".join(map(quote, columns))
    rows = source.execute(f"SELECT {listed} FROM {quote(name)} NOT INDEXED")
    insert = f"INSERT INTO {quote(name)} ({listed}) VALUES ({', '.join('?' for _ in columns)})"
    duplicates = 0
    raw_fields = 0
    conflicts = 0
    for row in rows:
        raw_fields += sum(isinstance(value, RawText) for value in row)
        statement = insert
        if any(isinstance(value, RawText) for value in row):
            statement = (f"INSERT INTO {quote(name)} ({listed}) "
                         f"VALUES ({', '.join(map(placeholder, row))})")
        try:
            destination.execute(statement, row)
        except sqlite3.IntegrityError as e:
            start = int(not without_rowid and keyed and
                        all(row[columns.index(key)] is not None for key in keys))
            match = " AND ".join(f"{quote(column)} IS {placeholder(value)}"
                                 for column, value in zip(columns[start:], row[start:]))
            if not destination.execute(
                f"SELECT 1 FROM {quote(name)} WHERE {match} LIMIT 1", row[start:]).fetchone():
                if archive is None:
                    raise RepairError(f"Conflicting duplicate key or invalid record in {name}; "
                                      "refusing to discard it. Use --salvage-conflicts to archive it.") from e
                archive_record(archive, label, name, columns, row, e)
                conflicts += 1
                continue
            duplicates += 1
    if duplicates:
        log(f"  {name}: coalesced {duplicates} identical duplicate record(s)")
    if raw_fields:
        log(f"  {name}: preserved {raw_fields} undecodable TEXT field(s) byte-for-byte")
    if conflicts:
        log(f"  {name}: archived {conflicts} conflicting/invalid record(s)")


def recovery_statements(sql_path):
    statement = ""
    with sql_path.open(encoding="utf-8", errors="surrogateescape") as stream:
        for line in stream:
            if not statement and line.strip() == ".dbconfig defensive off":
                continue
            statement += line
            syntax = statement.encode("utf-8", errors="replace").decode("utf-8")
            if not sqlite3.complete_statement(syntax):
                continue

            def preserve_text(match):
                literal = match.group()
                if not any("\udc80" <= char <= "\udcff" for char in literal):
                    return literal
                raw = literal[1:-1].replace("''", "'").encode("utf-8", "surrogateescape")
                return f"CAST(X'{raw.hex()}' AS TEXT)"

            statement = re.sub(r"'(?:''|[^'])*'", preserve_text, statement)
            # .recover emits OR IGNORE; turn rejected rows into explicit archive records.
            yield re.sub(r"\A(\s*INSERT)\s+OR\s+IGNORE\b", r"\1", statement, flags=re.I)
            statement = ""
    if statement.strip():
        raise RepairError(f"Incomplete recovery SQL in {sql_path}.")


def import_recovery(sql_path, target, archive, label):
    unique = re.compile(r"\s*CREATE\s+UNIQUE\s+INDEX\b", re.I)
    indexes = [sql for sql in recovery_statements(sql_path) if unique.match(sql)]
    db = sqlite3.connect(target)
    try:
        for statement in recovery_statements(sql_path):
            if unique.match(statement):
                continue
            # Recovery emits indexes last; enforce uniqueness before loading table data.
            if re.match(r"\s*INSERT\b", statement, re.I) and not re.match(
                    r"\s*INSERT\s+INTO\s+sqlite_(schema|master)\b", statement, re.I):
                for sql in indexes:
                    db.execute(sql)
                indexes.clear()
            try:
                db.execute(statement)
            except sqlite3.IntegrityError as e:
                if not re.match(r"\s*INSERT\b", statement, re.I):
                    raise
                archive_record(archive, label, "recovery SQL", ["sql"], [statement], e)
        for sql in indexes:
            db.execute(sql)
        db.commit()
    finally:
        db.close()
    db = sqlite3.connect(target)
    db.text_factory = decode_text
    try:
        name = "__wrapper_recovery_unassigned"
        if db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (name,)).fetchone():
            cursor = db.execute(f"SELECT * FROM {quote(name)}")
            columns = [column[0] for column in cursor.description]
            for row in cursor:
                archive_record(archive, label, name, columns, row,
                               "SQLite could not assign this record to a table")
            db.execute(f"DROP TABLE {quote(name)}")
            db.commit()
    finally:
        db.close()


def table_names(path):
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        return {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
                if not name.startswith("sqlite_")}
    finally:
        db.close()


def repair_database(path, archive=None, label=None, sqlite_cli="sqlite3"):
    try:
        rebuild_database(path, archive, label)
        return
    except sqlite3.DatabaseError as e:
        if archive is None or isinstance(e, sqlite3.IntegrityError):
            raise
        log(f"  Logical rebuild failed ({e}); trying SQLite page recovery.")
    required = table_names(path)
    path.with_name("rebuilt.db").unlink(missing_ok=True)
    sql_path = path.with_name("recovery.sql")
    recovered = path.with_name("recovered.db")
    with sql_path.open("wb") as stream:
        result = subprocess.run(
            [sqlite_cli, "-batch", "-init", "/dev/null", "-readonly", str(path),
             ".recover --ignore-freelist --lost-and-found __wrapper_recovery_unassigned"],
            stdout=stream, stderr=subprocess.PIPE)
        stream.flush()
        os.fsync(stream.fileno())
    if result.returncode:
        raise RepairError(
            "SQLite .recover failed; use --sqlite3 with a recovery-enabled CLI: "
            + result.stderr.decode("utf-8", errors="replace").strip())
    log(f"  Recovery SQL retained at {sql_path}")
    import_recovery(sql_path, recovered, archive, label)
    missing = required - table_names(recovered)
    if missing:
        raise RepairError(f"Recovery is missing original table(s): {', '.join(sorted(missing))}")
    rebuild_database(recovered, archive, label)
    for sidecar in database_files(path)[1:]:
        sidecar.unlink()
    recovered.replace(path)
    sync_file(path)


def rebuild_database(path, archive=None, label=None):
    source = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)
    source.text_factory = decode_text
    rebuilt = path.with_name("rebuilt.db")
    db = sqlite3.connect(rebuilt, isolation_level=None, timeout=1)
    try:
        for pragma in ("user_version", "application_id"):
            value = source.execute(f"PRAGMA {pragma}").fetchone()[0]
            db.execute(f"PRAGMA {pragma} = {value}")
        schema = source.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master WHERE sql IS NOT NULL").fetchall()
        tables = {name: (kind, bool(wr)) for _, name, kind, _, wr, _ in
                  source.execute("PRAGMA table_list")}
        virtual = [(name, sql) for kind, name, _, sql in schema
                   if kind == "table" and tables[name][0] == "virtual"]
        for name, sql in virtual:
            if not re.search(r"\bUSING\s+fts5\s*\(", sql, re.I) or f"{name}_content" not in tables:
                raise RepairError(f"Unsupported virtual/contentless search table {name}; not discarding it.")
        db.execute("BEGIN IMMEDIATE")
        created_indexes = set()
        for kind, name, _, sql in schema:
            if kind == "table" and not name.startswith("sqlite_") and tables[name][0] == "table":
                log(f"  Copying table {name}")
                db.execute(sql)
                unique = {row[1] for row in source.execute(f"PRAGMA index_list({quote(name)})")
                          if row[2]}
                for index_kind, index_name, _, index_sql in schema:
                    if index_kind == "index" and index_name in unique:
                        db.execute(index_sql)
                        created_indexes.add(index_name)
                copy_table(source, db, name, tables[name][1], archive, label)
        if "sqlite_sequence" in tables:
            db.execute("DELETE FROM sqlite_sequence")
            copy_table(source, db, "sqlite_sequence", False, archive, label)
        for name, sql in virtual:
            log(f"  Rebuilding {name}")
            db.execute(sql)
            copy_table(source, db, f"{name}_content", tables[f"{name}_content"][1], archive, label)
            config = quote(f"{name}_config")
            db.executemany(f"INSERT OR REPLACE INTO {config} (k, v) VALUES (?, ?)",
                           source.execute(f"SELECT k, v FROM {config} WHERE k != 'version'"))
            table = quote(name)
            db.execute(f"INSERT INTO {table} ({table}) VALUES ('rebuild')")
            db.execute(f"INSERT INTO {table} ({table}) VALUES ('integrity-check')")
        # Installing triggers after the data prevents replaying their side effects.
        for kind, name, owner, sql in schema:
            if kind == "index" and name in created_indexes:
                continue
            if kind in ("index", "trigger", "view") and tables.get(owner, (None,))[0] != "shadow":
                db.execute(sql)
        verify_integrity(path, db)
        db.execute("COMMIT")
    finally:
        db.close()
        source.close()
    for sidecar in database_files(path)[1:]:
        sidecar.unlink()
    rebuilt.replace(path)
    sync_file(path)


def install(config, backup, candidates, original_state):
    retired = []
    published = []
    # Do not let Ctrl+C interrupt the short rename/rollback sequence.
    old_mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT, signal.SIGTERM})
    try:
        try:
            if database_state(original for original, _ in candidates) != original_state:
                raise RepairError("Databases changed during repair; close all host Copilot sessions "
                                  "and retry. Nothing was installed.")
            for original, candidate in candidates:
                for path in database_files(original):
                    target = backup / "retired" / path.relative_to(config)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    path.replace(target)
                    retired.append((path, target))
                published.append(original)
                candidate.replace(original)
            for directory in {p.parent for p, _ in retired} | {p.parent for _, p in retired}:
                sync_directory(directory)
        except BaseException:
            for path in reversed(published):
                path.unlink(missing_ok=True)
            for original, saved in reversed(retired):
                saved.replace(original)
            raise
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, old_mask)


def repair(config, salvage_conflicts=False, sqlite_cli="sqlite3"):
    ensure_host()
    config = config.resolve(strict=True)
    if config.stat().st_uid != os.geteuid():
        raise RepairError("Run as the configuration directory's owner, without sudo.")
    master = config / "session-store.db"
    private_root = config / ".copilot-wrapper-v2"
    if not master.is_file() or not private_root.is_dir():
        raise RepairError(f"Not a wrapper Copilot configuration directory: {config}")
    with ExitStack() as stack:
        lock(stack, private_root / "lock")
        databases = [master]
        for run in sorted(private_root.glob("run.*")):
            if run.is_symlink() or not run.is_dir():
                raise RepairError(f"Unexpected private run directory: {run}")
            lock(stack, run / "owner.lock")
            if (run / "session-store.db").is_file():
                databases.append(run / "session-store.db")
        files = [path for db in databases for path in database_files(db)]
        for path in files:
            if path.is_symlink():
                raise RepairError(f"Refusing a symbolic-link database file: {path}")
        ensure_unused(databases)
        original_state = database_state(databases)
        required = (sum(path.stat().st_size for path in files) *
                    (8 if salvage_conflicts else 3) + 64 * 1024**2)
        if shutil.disk_usage(config).free < required:
            raise RepairError(f"Need at least {required // 1024**2} MiB free for backups and repair.")
        backup = Path(tempfile.mkdtemp(prefix="history-repair-", dir=config))
        log(f"Backups: {backup}")
        archive = open_archive(backup / "conflicts.db") if salvage_conflicts else None
        if archive is not None:
            stack.callback(archive.close)
        candidates = []
        for original in databases:
            relative = original.relative_to(config)
            saved = backup / "originals" / relative
            candidate = backup / "candidates" / relative
            saved.parent.mkdir(parents=True, exist_ok=True)
            candidate.parent.mkdir(parents=True, exist_ok=True)
            for path in database_files(original):
                target = saved.parent / path.name
                shutil.copy2(path, target)
                sync_file(target)
                # SHM is kernel coordination state; rebuild it for the disposable copy.
                if not path.name.endswith("-shm"):
                    shutil.copy2(target, candidate.parent / path.name)
            base = Path(str(original) + ".base.json")
            if base.exists():
                shutil.copy2(base, saved.parent / base.name)
                sync_file(saved.parent / base.name)
            log(f"Checking and repairing disposable copy: {relative}")
            try:
                repair_database(candidate, archive, str(relative), sqlite_cli)
            finally:
                if archive is not None:
                    archive.commit()
            candidates.append((original, candidate))
        if archive is not None:
            count = archive.execute("SELECT count(*) FROM conflicts").fetchone()[0]
            log(f"Conflicting/invalid records archived: {count}; archive: {backup / 'conflicts.db'}")
            sync_file(backup / "conflicts.db")
        ensure_unused(databases)
        log("All candidates passed integrity checks; installing repaired databases.")
        install(config, backup, candidates, original_state)
        log(f"Repaired {len(candidates)} database(s). Original files are preserved in {backup}")
        return backup


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config-dir", type=Path, required=True,
                        help="host Copilot config directory; stop ALL wrapper and Copilot sessions first")
    parser.add_argument("--salvage-conflicts", action="store_true",
                        help="keep the first valid record and archive conflicting/invalid records "
                             "beside the backups instead of aborting")
    parser.add_argument("--sqlite3", default="sqlite3",
                        help="SQLite CLI with working .recover (used only for page-level salvage)")
    args = parser.parse_args()
    try:
        repair(args.config_dir, args.salvage_conflicts, args.sqlite3)
    except (RepairError, OSError, sqlite3.Error) as e:
        log(f"Repair failed: {e}")
        log("Do not delete the original databases or the printed backup directory.")
        return 1
    except KeyboardInterrupt:
        log("Interrupted. Check the printed backup directory before retrying.")
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
