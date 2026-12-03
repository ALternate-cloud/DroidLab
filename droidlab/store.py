"""Private, transactional metadata snapshots. Source trees are never managed here."""
import json
import os
from pathlib import Path
import sqlite3
import stat
import uuid

from .errors import LabError


def connect(directory: Path) -> sqlite3.Connection:
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise LabError("unsafe_state", "Use a private state directory owned by the current user (0700).")
    path = directory / "projects.sqlite3"
    if path.is_symlink():
        raise LabError("unsafe_state", "The database must be a regular file.")
    con = sqlite3.connect(path, timeout=10)
    try:
        con.execute("BEGIN IMMEDIATE")
        version = con.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            con.execute("CREATE TABLE projects (id TEXT PRIMARY KEY, origin TEXT UNIQUE, record TEXT NOT NULL)")
            con.execute("PRAGMA user_version = 1")
        elif version != 1:
            raise LabError("unsupported_database", f"Unsupported database version {version}")
        con.commit()
        return con
    except Exception:
        con.close()
        raise


def save(con, origin, source, adapter, metadata, config):
    record = dict(schema_version=1, id=str(uuid.uuid4()), source=source,
                  adapter=adapter, metadata=metadata, config=config)
    try:
        with con:
            con.execute("INSERT INTO projects VALUES (?, ?, ?)",
                        (record["id"], origin, json.dumps(record, allow_nan=False)))
    except sqlite3.IntegrityError as exc:
        row = con.execute("SELECT id FROM projects WHERE origin=?", (origin,)).fetchone()
        if row:
            raise LabError("duplicate_import", f"Already imported as {row[0]}") from exc
        raise
    return record
