import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

from .apk_runner import validate_apk_for_execution, validate_apk_transfer
from .backends import MAX_CLOUD_TIMEOUT_MS, get_backend, list_backends, negotiate_backend
from .errors import LabError
from .evidence import export_evidence_zip
from .gradle import build_gradle_plan
from .projects import import_project
from .store import (
    connect,
    get_execution,
    get_project,
    save_execution,
    update_execution,
)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise LabError("invalid_arguments", message)


def _resolve_repo_and_revision(project: dict, args) -> tuple[str | None, str | None]:
    source = project.get("source") or {}
    if source.get("kind") == "github":
        return args.repository or source.get("location"), args.revision or source.get("revision")
    return args.repository, args.revision


def _infer_project_source(project: dict, explicit_source: str | None) -> str | None:
    if explicit_source:
        return explicit_source
    source = project.get("source") or {}
    loc = str(source.get("location") or "")
    if "gradle-hello" in loc:
        return "gradle-hello"
    if "journey" in loc:
        return "journey-fixture"
    if source.get("kind") == "directory" and loc and (Path(loc) / "gradlew").is_file():
        return "gradle-hello"
    return None


def _submit_operation(con, args, operation: str) -> dict:
    project = get_project(con, args.project_id)
    if args.dry_run and args.authorize:
        raise LabError("invalid_arguments", "Choose either --dry-run or --authorize, not both.")
    source = project.get("source") or {}
    adapter = project.get("adapter")
    request: dict = {
        "project_id": project["id"],
        "backend_id": args.backend,
        "operation": operation,
        "timeout_ms": args.timeout_ms,
        "dry_run": bool(args.dry_run),
        "authorized": bool(args.authorize),
        "workflow": args.workflow or "droidlab-execute.yml",
        "evidence_transport": args.evidence_transport,
    }

    if adapter == "apk":
        if operation == "build":
            raise LabError("unsupported_operation", "Prebuilt APK projects do not support build; use run.")
        apk_meta = validate_apk_for_execution(
            Path(source["location"]),
            expected_sha256=source.get("sha256"),
            target_api=args.device_api,
            target_abi=args.device_abi,
        )
        transfer = validate_apk_transfer(project, args.backend)
        request["apk"] = apk_meta
        request["project_source"] = args.project_source or transfer.get("project_source")
        repo_url, revision = _resolve_repo_and_revision(project, args)
        request["repository"] = repo_url
        request["revision"] = revision
    else:
        repo_url, revision = _resolve_repo_and_revision(project, args)
        request["repository"] = repo_url
        request["revision"] = revision
        variant = args.variant or (project.get("config") or {}).get("variant") or "debug"
        request["variant"] = variant
        project_source = _infer_project_source(project, args.project_source)
        if project_source:
            request["project_source"] = project_source
        if source.get("kind") == "directory" and Path(source["location"]).is_dir():
            src_dir = Path(source["location"])
            if (src_dir / "gradlew").is_file():
                request["gradle_plan"] = build_gradle_plan(src_dir, module=args.module, variant=variant)
                request["module"] = request["gradle_plan"]["module"]
            elif operation == "build":
                raise LabError("missing_wrapper", "Native build requires a gradlew wrapper script.")
        if args.module:
            request["module"] = args.module

    if operation == "run":
        request["device"] = {
            "api": args.device_api,
            "abi": args.device_abi,
            "profile": args.device_profile,
            "serial": args.serial,
        }

    backend = negotiate_backend(args.backend, request)
    persisted = {"saved": False}

    def persist_pending(pending_rec: dict) -> None:
        if "gradle_plan" in request:
            pending_rec["gradle_plan"] = request["gradle_plan"]
        save_execution(con, pending_rec)
        persisted["saved"] = True

    try:
        record = backend.submit(request, on_dispatched=persist_pending)
    except TypeError:
        record = backend.submit(request)

    if "gradle_plan" in request:
        record["gradle_plan"] = request["gradle_plan"]
    if persisted["saved"]:
        return update_execution(con, record["execution_id"], record)
    return save_execution(con, record)


def _format_text(data) -> str:
    if isinstance(data, dict):
        lines = []
        for key, value in data.items():
            if isinstance(value, (dict, list)):
                lines.append(f"{key}: {json.dumps(value)}")
            else:
                lines.append(f"{key}: {value}")
        return "\n".join(lines)
    if isinstance(data, list):
        return "\n".join(json.dumps(item) for item in data)
    return str(data)


def run():
    parser = Parser(prog="droidlab")
    default = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "droidlab"
    parser.add_argument("--state", type=Path, default=default)
    parser.add_argument("--format", choices=("json", "text"), default="json")
    subs = parser.add_subparsers(dest="command", required=True)

    add = subs.add_parser("import")
    add.add_argument("source")
    add.add_argument("--revision")
    subs.add_parser("list")
    subs.add_parser("inspect").add_argument("project_id")
    subs.add_parser("doctor")

    caps = subs.add_parser("capabilities")
    caps.add_argument("--backend")

    for op_name in ("build", "run"):
        cmd = subs.add_parser(op_name)
        cmd.add_argument("project_id")
        cmd.add_argument("--backend", required=True)
        cmd.add_argument("--project-source", choices=("gradle-hello", "journey-fixture", "synthetic-apk"))
        cmd.add_argument("--variant")
        cmd.add_argument("--module")
        cmd.add_argument("--workflow")
        cmd.add_argument("--repository")
        cmd.add_argument("--revision")
        cmd.add_argument("--evidence-transport", choices=("bounded_log", "synthetic_fixture_log"))
        cmd.add_argument("--timeout-ms", type=int, default=MAX_CLOUD_TIMEOUT_MS)
        cmd.add_argument("--dry-run", action="store_true")
        cmd.add_argument("--authorize", action="store_true")
        if op_name == "run":
            cmd.add_argument("--device-api", type=int, default=35)
            cmd.add_argument("--device-abi", default="x86_64")
            cmd.add_argument("--device-profile", default="default")
            cmd.add_argument("--serial", default="emulator-5554")

    st = subs.add_parser("status")
    st.add_argument("execution_id")
    st.add_argument("--refresh", action="store_true")

    lg = subs.add_parser("logs")
    lg.add_argument("execution_id")

    ev = subs.add_parser("evidence")
    ev.add_argument("execution_id")
    ev.add_argument("--out-dir", type=Path)
    ev.add_argument("--bundle-zip", type=Path)

    cn = subs.add_parser("cancel")
    cn.add_argument("execution_id")

    args = parser.parse_args()
    fmt = args.format

    if args.command == "doctor":
        from .android import doctor
        return doctor(), fmt
    if args.command == "capabilities":
        if args.backend:
            if args.backend == "all":
                return {"schema_version": 1, "backends": list_backends()}, fmt
            return get_backend(args.backend).describe(), fmt
        from .execution import capabilities
        return capabilities(), fmt

    with closing(connect(args.state)) as con:
        if args.command == "import":
            return import_project(con, args.source, args.revision), fmt
        if args.command == "list":
            return [json.loads(row[0]) for row in con.execute("SELECT record FROM projects ORDER BY rowid")], fmt
        if args.command == "inspect":
            return get_project(con, args.project_id), fmt
        if args.command in {"build", "run"}:
            return _submit_operation(con, args, args.command), fmt
        if args.command == "status":
            execution = get_execution(con, args.execution_id)
            if args.refresh and not execution.get("dry_run"):
                backend = get_backend(execution["backend_id"])
                execution = update_execution(con, args.execution_id, backend.status(execution))
            return execution, fmt
        if args.command == "logs":
            execution = get_execution(con, args.execution_id)
            backend = get_backend(execution["backend_id"])
            return backend.logs(execution), fmt
        if args.command == "evidence":
            execution = get_execution(con, args.execution_id)
            backend = get_backend(execution["backend_id"])
            dest = args.out_dir or (args.state / "runs" / execution["project_id"] / execution["execution_id"])
            result = backend.evidence(execution, dest_dir=dest)
            if args.bundle_zip:
                bundle = export_evidence_zip(dest, result["manifest"], args.bundle_zip)
                return {"manifest": result["manifest"], "bundle": bundle}, fmt
            return result["manifest"], fmt
        if args.command == "cancel":
            execution = get_execution(con, args.execution_id)
            backend = get_backend(execution["backend_id"])
            cancelled = backend.cancel(execution)
            cleanup = backend.cleanup(cancelled)
            cancelled["cleanup"] = cleanup
            return update_execution(con, args.execution_id, cancelled), fmt
    raise LabError("invalid_arguments", "Unknown command.")


def main():
    fmt = "json"
    try:
        data, fmt = run()
    except (LabError, OSError, sqlite3.Error, subprocess.TimeoutExpired) as exc:
        code = getattr(exc, "code", "timeout" if isinstance(exc, subprocess.TimeoutExpired) else "storage_error")
        if fmt == "text":
            print(f"error [{code}]: {exc}", file=sys.stderr)
        else:
            print(json.dumps(dict(schema_version=1, ok=False, error=dict(code=code, message=str(exc)))))
        return 1
    if fmt == "text":
        print(_format_text(data))
    else:
        print(json.dumps(dict(schema_version=1, ok=True, data=data), allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
