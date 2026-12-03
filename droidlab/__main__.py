import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

from .errors import LabError
from .projects import import_project
from .store import connect


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise LabError("invalid_arguments", message)


def run():
    parser = Parser(prog="droidlab")
    default = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "droidlab"
    parser.add_argument("--state", type=Path, default=default)
    subs = parser.add_subparsers(dest="command", required=True)
    add = subs.add_parser("import")
    add.add_argument("source")
    add.add_argument("--revision")
    subs.add_parser("list")
    subs.add_parser("inspect").add_argument("project_id")
    subs.add_parser("doctor")
    subs.add_parser("capabilities")
    args = parser.parse_args()
    if args.command == "doctor":
        from .android import doctor
        return doctor()
    if args.command == "capabilities":
        from .execution import capabilities
        return capabilities()
    with closing(connect(args.state)) as con:
        if args.command == "import":
            return import_project(con, args.source, args.revision)
        if args.command == "list":
            return [json.loads(row[0]) for row in con.execute("SELECT record FROM projects ORDER BY rowid")]
        row = con.execute("SELECT record FROM projects WHERE id=?", (args.project_id,)).fetchone()
        if not row:
            raise LabError("unknown_project", "No project with that ID.")
        return json.loads(row[0])


def main():
    try:
        data = run()
    except (LabError, OSError, sqlite3.Error, subprocess.TimeoutExpired) as exc:
        code = getattr(exc, "code", "timeout" if isinstance(exc, subprocess.TimeoutExpired) else "storage_error")
        print(json.dumps(dict(schema_version=1, ok=False, error=dict(code=code, message=str(exc)))))
        return 1
    print(json.dumps(dict(schema_version=1, ok=True, data=data), allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
