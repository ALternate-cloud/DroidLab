"""Private, transactional metadata snapshots. Source trees are never managed here."""
import json
import os
from pathlib import Path
import sqlite3
import stat
import uuid

from .errors import LabError

_EXECUTIONS_DDL = (
    "CREATE TABLE IF NOT EXISTS executions ("
    "id TEXT PRIMARY KEY, "
    "project_id TEXT NOT NULL, "
    "backend_id TEXT NOT NULL, "
    "kind TEXT NOT NULL, "
    "status TEXT NOT NULL, "
    "created_at TEXT NOT NULL, "
    "record TEXT NOT NULL)"
)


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
            con.execute(_EXECUTIONS_DDL)
            con.execute("PRAGMA user_version = 2")
        elif version == 1:
            con.execute(_EXECUTIONS_DDL)
            con.execute("PRAGMA user_version = 2")
        elif version != 2:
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


def get_project(con, project_id: str) -> dict:
    """Fetch an imported project record or raise unknown_project."""
    row = con.execute("SELECT record FROM projects WHERE id=?", (project_id,)).fetchone()
    if not row:
        raise LabError("unknown_project", "No project with that ID.")
    return json.loads(row[0])


def save_execution(con, record: dict) -> dict:
    """Persist a new execution record in the isolated project database."""
    with con:
        con.execute(
            "INSERT INTO executions VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                record["execution_id"],
                record["project_id"],
                record["backend_id"],
                record["operation"],
                record["status"],
                record["created_at"],
                json.dumps(record, allow_nan=False),
            ),
        )
    return record


def update_execution(con, execution_id: str, record: dict) -> dict:
    """Update an existing execution record transactionally."""
    with con:
        cur = con.execute(
            "UPDATE executions SET status=?, record=? WHERE id=?",
            (record["status"], json.dumps(record, allow_nan=False), execution_id),
        )
        if cur.rowcount == 0:
            raise LabError("unknown_execution", f"No execution with ID '{execution_id}'.")
    return record


def get_execution(con, execution_id: str) -> dict:
    """Fetch a persisted execution record or raise unknown_execution."""
    row = con.execute("SELECT record FROM executions WHERE id=?", (execution_id,)).fetchone()
    if not row:
        raise LabError("unknown_execution", f"No execution with ID '{execution_id}'.")
    return json.loads(row[0])


def list_executions(con, project_id: str | None = None) -> list[dict]:
    """List persisted execution records, optionally filtered by project_id."""
    if project_id:
        rows = con.execute(
            "SELECT record FROM executions WHERE project_id=? ORDER BY rowid", (project_id,)
        ).fetchall()
    else:
        rows = con.execute("SELECT record FROM executions ORDER BY rowid").fetchall()
    return [json.loads(r[0]) for r in rows]
