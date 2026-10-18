#!/usr/bin/env python3
"""Give each microVM a private copy of an agent's WAL SQLite database and merge it back.

WAL SQLite needs shared memory between its writers, which separate VM kernels
reading one file over NFS don't have: concurrent writers get I/O errors and can
corrupt the file. So run.sh snapshots the database into a per-run file that only
its VM writes, and merges that VM's rows back on the host (one kernel, real locks)
when the VM exits.

  session-db.py snapshot MASTER PRIVATE   copy MASTER to PRIVATE (+ PRIVATE.base.json)
  session-db.py merge MASTER PRIVATE      add PRIVATE's changes since the snapshot to MASTER

The merge never deletes or rewrites what other writers added, so any number of VMs
(and processes on the host) can share one MASTER:
  - rows a table keys explicitly (e.g. sessions.id): added if missing; replaced only
    by a row with a newer updated_at, when the table has one;
  - rowid tables keyed by session_id (turns, events, ...): rows inserted since the
    snapshot are appended with fresh ids, replacing same-key rows (UNIQUE constraints);
  - FTS tables (which reuse rowids): rows added or changed since the snapshot
    replace rows with the same UNINDEXED columns (e.g. session_id, source_type,
    source_id);
  - tables and columns a newer agent added are created first; schema_version takes
    the larger value.

Connections to MASTER are never closed (the process exits with os._exit): closing
the last one deletes MASTER-wal/-shm, which running VMs bind their private copies
over, and unlinking those on the NFS server silently detaches the binds.
"""
import hashlib
import json
import os
import re
import sqlite3
import sys

MISSING_ROWID = 0
KEEP_OPEN = []  # MASTER connections: never closed, not even by the garbage collector


def connect(path):
    db = sqlite3.connect(path, timeout=60, isolation_level=None)
    db.execute("PRAGMA busy_timeout = 60000")
    return db


def q(name):
    return '"' + name.replace('"', '""') + '"'


def tables(db, schema="main"):
    """{name: sql} of user tables, skipping SQLite's own and FTS shadow tables."""
    rows = db.execute(
        f"SELECT name, sql FROM {schema}.sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
    ).fetchall()
    virtual = [n for n, sql in rows if is_virtual(sql)]
    return {n: sql for n, sql in rows if not any(n.startswith(v + "_") for v in virtual)}


def is_virtual(sql):
    return bool(sql) and sql.lstrip().upper().startswith("CREATE VIRTUAL TABLE")


def columns(db, schema, table):
    return [r[1] for r in db.execute(f"PRAGMA {schema}.table_info({q(table)})")]


def rowid_alias(db, schema, table):
    """The INTEGER PRIMARY KEY column (an alias for rowid), if any."""
    pk = [r for r in db.execute(f"PRAGMA {schema}.table_info({q(table)})") if r[5]]
    if len(pk) == 1 and pk[0][2].upper() == "INTEGER":
        return pk[0][1]
    return None


def explicit_key(db, schema, table):
    """Columns of a non-rowid PRIMARY KEY, else []."""
    pk = sorted((r[5], r[1]) for r in db.execute(f"PRAGMA {schema}.table_info({q(table)})") if r[5])
    if not pk or (len(pk) == 1 and rowid_alias(db, schema, table)):
        return []
    return [name for _, name in pk]


def unindexed(sql):
    return re.findall(r"(\w+)\s+UNINDEXED", sql or "", re.I)


def max_rowids(db):
    out = {}
    for name, sql in tables(db).items():
        if is_virtual(sql) or not explicit_key(db, "main", name):
            out[name] = db.execute(f"SELECT coalesce(max(rowid), 0) FROM {q(name)}").fetchone()[0]
    return out


def row_hash(row):
    return hashlib.blake2b(repr(tuple(row)).encode(), digest_size=8).hexdigest()


def virtual_rows(db, schema, name):
    """(row hash, row) for every row of a virtual table, over all its columns."""
    listed = ", ".join(map(q, columns(db, schema, name)))
    for row in db.execute(f"SELECT {listed} FROM {schema}.{q(name)}"):
        yield row_hash(row), row


def snapshot(master, private):
    tmp = private + ".tmp"
    for f in (tmp, tmp + "-wal", tmp + "-shm"):
        if os.path.exists(f):
            os.remove(f)
    out = connect(tmp)
    if os.path.isfile(master) and os.path.getsize(master) > 0:
        src = connect(master)
        KEEP_OPEN.append(src)
        src.backup(out)
    out.execute("PRAGMA journal_mode = WAL")
    base = {"max_rowid": max_rowids(out), "virtual_rows": {
        name: sorted(h for h, _ in virtual_rows(out, "main", name))
        for name, sql in tables(out).items() if is_virtual(sql)}}
    out.close()
    with open(private + ".base.json", "w") as f:
        json.dump(base, f)
    os.replace(tmp, private)


def ensure_schema(db, src):
    """Create tables/indexes/columns that exist in src but not in main."""
    have = tables(db)
    for name, sql in tables(db, src).items():
        if name not in have:
            db.execute(sql)
        elif not is_virtual(sql):
            mine = set(columns(db, "main", name))
            for row in db.execute(f"PRAGMA {src}.table_info({q(name)})").fetchall():
                if row[1] not in mine:
                    db.execute(f"ALTER TABLE {q(name)} ADD COLUMN {q(row[1])} {row[2]}")
    indexes = {r[0] for r in db.execute("SELECT name FROM main.sqlite_master WHERE type = 'index'")}
    for name, sql in db.execute(
        f"SELECT name, sql FROM {src}.sqlite_master WHERE type = 'index' AND sql IS NOT NULL"
    ).fetchall():
        if name not in indexes:
            db.execute(sql)


def merge(master, private):
    with open(private + ".base.json") as f:
        base = json.load(f)
    if not os.path.isfile(private):
        raise FileNotFoundError(private)
    db = connect(master)
    KEEP_OPEN.append(db)
    try:
        db.execute("PRAGMA journal_mode = WAL")
        db.execute("ATTACH DATABASE ? AS p", (private,))
        db.execute("BEGIN IMMEDIATE")
        ensure_schema(db, "p")
        for name, sql in tables(db, "p").items():
            if is_virtual(sql):
                merge_virtual(db, name, sql, set(base["virtual_rows"].get(name, ())))
            else:
                merge_table(db, name, base["max_rowid"].get(name, MISSING_ROWID))
        db.execute("COMMIT")
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise


def shared_columns(db, name):
    return [c for c in columns(db, "p", name) if c in set(columns(db, "main", name))]


def merge_virtual(db, name, sql, seen):
    """Rows this VM added or changed replace MASTER rows with the same UNINDEXED key."""
    t = q(name)
    cols = shared_columns(db, name)
    all_cols = columns(db, "p", name)
    keep = [all_cols.index(c) for c in cols]
    changed = [[row[i] for i in keep] for h, row in virtual_rows(db, "p", name) if h not in seen]
    if not changed:
        return
    listed = ", ".join(map(q, cols))
    db.execute(f"CREATE TEMP TABLE _sdb_changed AS SELECT {listed} FROM p.{t} WHERE 0")
    db.executemany(f"INSERT INTO temp._sdb_changed VALUES ({', '.join('?' * len(cols))})", changed)
    keys = [c for c in unindexed(sql) if c in cols]
    if keys:
        match = " AND ".join(f"m.{q(k)} IS n.{q(k)}" for k in keys)
        db.execute(f"DELETE FROM main.{t} WHERE rowid IN (SELECT m.rowid FROM main.{t} AS m "
                   f"JOIN temp._sdb_changed AS n ON {match})")
    db.execute(f"INSERT INTO main.{t} ({listed}) SELECT {listed} FROM temp._sdb_changed")
    db.execute("DROP TABLE temp._sdb_changed")


def merge_table(db, name, since):
    cols = shared_columns(db, name)
    t = q(name)
    if name == "schema_version" and cols == ["version"]:
        newest = f"(SELECT max(version) FROM p.{t})"
        db.execute(f"INSERT INTO main.{t} (version) SELECT {newest} "
                   f"WHERE NOT EXISTS (SELECT 1 FROM main.{t}) AND {newest} IS NOT NULL")
        db.execute(f"UPDATE main.{t} SET version = {newest} WHERE version < {newest}")
        return
    key = explicit_key(db, "p", name)
    if key:
        listed = ", ".join(map(q, cols))
        db.execute(f"INSERT OR IGNORE INTO main.{t} ({listed}) SELECT {listed} FROM p.{t}")
        if "updated_at" in cols:
            match = " AND ".join(f"m.{q(k)} IS s.{q(k)}" for k in key)
            sets = ", ".join(f"{q(c)} = s.{q(c)}" for c in cols if c not in key)
            db.execute(
                f"UPDATE main.{t} AS m SET {sets} FROM p.{t} AS s "
                f"WHERE {match} AND s.updated_at > m.updated_at")
        return
    if "session_id" not in cols:
        return
    alias = rowid_alias(db, "p", name)
    listed = ", ".join(q(c) for c in cols if c != alias)
    db.execute(f"INSERT OR REPLACE INTO main.{t} ({listed}) "
               f"SELECT {listed} FROM p.{t} WHERE rowid > ? ORDER BY rowid", (since,))


def main(argv):
    if len(argv) != 3 or argv[0] not in ("snapshot", "merge"):
        print(__doc__.split("\n\n")[2], file=sys.stderr)
        return 2
    try:
        (snapshot if argv[0] == "snapshot" else merge)(argv[1], argv[2])
    except (OSError, sqlite3.Error, ValueError, KeyError) as e:
        print(f"session-db: {argv[0]} {argv[2]} failed: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    rc = main(sys.argv[1:])
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(rc)  # never close MASTER (see above)
