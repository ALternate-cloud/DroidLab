"""Versioned execution evidence manifest and pluggable transport interfaces."""
import base64
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
from typing import Protocol
import zipfile

from .errors import LabError
from .ui import decode_and_validate_png

APPROVED_SCREENSHOT_FIXTURE_SOURCES = ("journey-fixture", "gradle-hello", "synthetic-apk")
APPROVED_SCREENSHOT_PROJECT_IDS = ("standalone-journey-fixture",)
MAX_BOUNDED_SCREENSHOT_BYTES = 200 * 1024
MAX_BOUNDED_TEXT_BYTES = 500_000
SCREENSHOT_ALLOWLIST = ("before.png", "after.png", "failure.png")


def utc_now() -> datetime:
    """Return current UTC datetime."""
    return datetime.now(timezone.utc)


def utc_now_iso() -> str:
    """Return an RFC 3339 UTC timestamp string."""
    return utc_now().isoformat().replace("+00:00", "Z")


class EvidenceTransport(Protocol):
    """Pluggable evidence transport separating collection from retrieval."""

    transport_id: str

    def is_available(self) -> bool: ...
    def retrieve(self, run_context: dict, dest_dir: Path) -> dict: ...


@dataclass(frozen=True)
class BoundedLogTransport:
    """Decode bounded DROIDLAB_FILE log evidence; PNGs permitted only for approved synthetic fixtures."""

    transport_id: str = "bounded_log"
    max_text_bytes: int = MAX_BOUNDED_TEXT_BYTES
    max_screenshot_bytes: int = MAX_BOUNDED_SCREENSHOT_BYTES

    def is_available(self) -> bool:
        return True

    def retrieve(self, run_context: dict, dest_dir: Path) -> dict:
        """Decode bounded log payloads from run_context['log_text'] into dest_dir."""
        log_text = run_context.get("log_text")
        if not isinstance(log_text, str):
            raise LabError("missing_logs", "BoundedLogTransport requires log_text string.")
        project_id = run_context.get("project_id")
        project_source = run_context.get("project_source")
        trusted_fixture = (
            project_source in APPROVED_SCREENSHOT_FIXTURE_SOURCES
            or project_id in APPROVED_SCREENSHOT_PROJECT_IDS
        )
        allow_screenshots = bool(run_context.get("allow_fixture_screenshots") and trusted_fixture)
        return decode_bounded_log_payloads(
            log_text=log_text,
            dest_dir=dest_dir,
            allow_screenshots=allow_screenshots,
            max_text_bytes=self.max_text_bytes,
            max_screenshot_bytes=self.max_screenshot_bytes,
        )


@dataclass(frozen=True)
class LocalDirectoryTransport:
    """Copy bounded evidence files from an already-collected local workspace directory."""

    transport_id: str = "local_directory"
    max_file_bytes: int = 8 * 1024 * 1024

    def is_available(self) -> bool:
        return True

    def retrieve(self, run_context: dict, dest_dir: Path) -> dict:
        source_raw = run_context.get("source_dir")
        if not source_raw:
            raise LabError("missing_evidence", "LocalDirectoryTransport requires source_dir.")
        source_dir = Path(source_raw)
        if not source_dir.is_dir():
            raise LabError("missing_evidence", f"Evidence source directory missing: {source_dir}")
        dest_dir.mkdir(parents=True, exist_ok=True)
        files: dict[str, dict] = {}
        skipped: list[str] = []
        for item in sorted(source_dir.iterdir()):
            if not item.is_file() or item.is_symlink():
                continue
            size = item.stat().st_size
            if size > self.max_file_bytes:
                skipped.append(f"{item.name} (size={size} > {self.max_file_bytes})")
                continue
            target = dest_dir / item.name
            shutil.copyfile(item, target)
            raw = target.read_bytes()
            entry: dict = {
                "path": str(target),
                "size_bytes": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
            }
            if target.suffix.lower() == ".png":
                entry["png"] = decode_and_validate_png(raw)
            files[item.name] = entry
        return {"transport": self.transport_id, "files": files, "skipped": skipped}


@dataclass(frozen=True)
class DisabledArtifactTransport:
    """Placeholder transport for GitHub Actions downloadable artifacts pending billing verification."""

    transport_id: str = "github_artifacts"
    reason: str = "GitHub Actions artifact uploads remain disabled until account storage allowance is verified."

    def is_available(self) -> bool:
        return False

    def retrieve(self, run_context: dict, dest_dir: Path) -> dict:
        raise LabError("artifact_uploads_disabled", self.reason)


def decode_bounded_log_payloads(
    log_text: str,
    dest_dir: Path,
    allow_screenshots: bool = False,
    max_text_bytes: int = MAX_BOUNDED_TEXT_BYTES,
    max_screenshot_bytes: int = MAX_BOUNDED_SCREENSHOT_BYTES,
) -> dict:
    """Decode DROIDLAB_FILE blocks, enforce size/allowlist policies, and verify SHA-256 + PNGs."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    files: dict[str, dict] = {}
    skipped: list[str] = []
    name: str | None = None
    expected_sha: str | None = None
    chunks: list[str] = []

    for line in log_text.splitlines():
        if "DROIDLAB_FILE_SKIPPED " in line:
            skipped.append(line.split("DROIDLAB_FILE_SKIPPED ", 1)[1].strip())
        elif "DROIDLAB_FILE " in line:
            part = line.split("DROIDLAB_FILE ", 1)[1].strip()
            name, expected_sha = part.split(" ", 1)
            chunks = []
        elif "DROIDLAB_DATA " in line:
            chunks.append(line.split("DROIDLAB_DATA ", 1)[1].strip())
        elif line.rstrip().endswith("DROIDLAB_END") and name is not None:
            safe_name = Path(name).name
            is_png = safe_name.lower().endswith(".png")
            if is_png and (not allow_screenshots or safe_name not in SCREENSHOT_ALLOWLIST):
                skipped.append(f"{safe_name} (screenshot log transport not authorized)")
                name = None
                continue
            raw = base64.b64decode("".join(chunks))
            limit = max_screenshot_bytes if is_png else max_text_bytes
            if len(raw) > limit:
                skipped.append(f"{safe_name} (size={len(raw)} exceeds limit={limit})")
                name = None
                continue
            actual_sha = hashlib.sha256(raw).hexdigest()
            if actual_sha != expected_sha:
                raise LabError(
                    "evidence_corrupted",
                    f"SHA-256 mismatch for {safe_name}: got {actual_sha}, expected {expected_sha}",
                )
            target = dest_dir / safe_name
            target.write_bytes(raw)
            entry: dict = {"path": str(target), "size_bytes": len(raw), "sha256": actual_sha}
            if is_png:
                try:
                    entry["png"] = decode_and_validate_png(raw)
                except ValueError as exc:
                    raise LabError("corrupted_screenshot", f"Invalid PNG in {safe_name}: {exc}") from exc
            files[safe_name] = entry
            name = None

    return {"transport": "bounded_log", "files": files, "skipped": skipped}


def build_evidence_manifest(
    *,
    execution_id: str,
    project_id: str,
    source_revision: str | None,
    backend_id: str,
    workflow_run_id: str | None = None,
    status: str,
    build: dict | None = None,
    install: dict | None = None,
    apk: dict | None = None,
    device: dict | None = None,
    toolchain: dict | None = None,
    events: list[dict] | None = None,
    foreground_activity: str | None = None,
    assertions: list[dict] | None = None,
    screenshots: list[dict] | None = None,
    logs: dict | None = None,
    exit_statuses: dict | None = None,
    duration_seconds: float | None = None,
    cleanup: dict | None = None,
    limitations: list[str] | None = None,
    transport: str = "bounded_log",
) -> dict:
    """Build a version 1 execution evidence manifest conforming to schemas/evidence-v1.json."""
    default_limitations = [
        "Downloadable GitHub Actions artifact uploads remain disabled pending verified account storage allowance.",
    ]
    return {
        "schema_version": 1,
        "execution_id": execution_id,
        "project_id": project_id,
        "source_revision": source_revision,
        "backend_id": backend_id,
        "workflow_run_id": workflow_run_id,
        "status": status,
        "transport": transport,
        "build": build or {"status": "not_run", "variant": None, "module": None, "log_ref": None},
        "install": install or {"status": "not_run", "exit_code": None, "output": None},
        "apk": apk or {"sha256": None, "size_bytes": None, "package": None, "launch_activity": None},
        "device": device or {"serial": None, "api": None, "abi": None, "profile": None},
        "toolchain": toolchain or {"emulator_version": None, "sdk_version": None},
        "events": list(events or []),
        "foreground_activity": foreground_activity,
        "assertions": list(assertions or []),
        "screenshots": list(screenshots or []),
        "logs": logs or {"emulator": None, "logcat": None, "build": None, "workflow": None},
        "exit_statuses": exit_statuses or {"workflow": None, "proof_runner": None, "emulator": None, "cleanup": None},
        "duration_seconds": duration_seconds,
        "cleanup": cleanup or {"attempted": False, "succeeded": False, "errors": []},
        "limitations": list(limitations) if limitations is not None else default_limitations,
    }


def manifest_from_decoded_files(
    *,
    execution_id: str,
    project_id: str,
    backend_id: str,
    workflow_run_id: str | None,
    decoded: dict,
    source_revision: str | None = None,
    workflow_exit: int | None = None,
) -> dict:
    """Validate identity + revision correlation and construct a versioned evidence manifest."""
    files = decoded.get("files") or {}
    if "report.json" not in files:
        raise LabError("missing_evidence", "Workflow logs did not contain report.json.")
    report = json.loads(Path(files["report.json"]["path"]).read_text(encoding="utf-8"))

    # Strict identity & source revision correlation
    report_exec_id = report.get("execution_id")
    if report_exec_id and str(report_exec_id) not in {str(execution_id), str(workflow_run_id)}:
        raise LabError(
            "evidence_mismatch",
            f"Evidence execution_id '{report_exec_id}' does not match '{execution_id}'.",
        )
    actual_rev = report.get("actual_source_revision") or report.get("source_revision")
    if source_revision and actual_rev and actual_rev.lower() != source_revision.lower():
        raise LabError(
            "revision_mismatch",
            f"Evidence revision '{actual_rev}' does not match expected '{source_revision}'.",
        )

    host_diag = {}
    if "host_diagnostics.json" in files:
        host_diag = json.loads(Path(files["host_diagnostics.json"]["path"]).read_text(encoding="utf-8"))

    screenshots = []
    for ss_name in SCREENSHOT_ALLOWLIST:
        if ss_name in files:
            entry = files[ss_name]
            png = entry.get("png") or {}
            screenshots.append({
                "name": ss_name,
                "path": entry["path"],
                "width": png.get("width"),
                "height": png.get("height"),
                "sha256": entry["sha256"],
                "size_bytes": entry["size_bytes"],
                "valid_png": bool(png.get("valid_png")),
            })
        elif ss_name in (report.get("screenshots") or {}):
            meta = report["screenshots"][ss_name]
            screenshots.append({
                "name": ss_name,
                "path": None,
                "width": meta.get("width"),
                "height": meta.get("height"),
                "sha256": meta.get("sha256"),
                "size_bytes": meta.get("size_bytes"),
                "valid_png": bool(meta.get("valid_png", meta.get("is_png"))),
            })

    emu_ver_out = ((host_diag.get("emulator_version") or {}).get("output") or "").splitlines()
    emu_version = emu_ver_out[0].strip() if emu_ver_out else None
    sys_img = (host_diag.get("system_image") or {}).get("configured")
    dev = report.get("device") or {}
    raw_status = report.get("status") or "failed"
    mapped_status = "succeeded" if raw_status == "passed" else raw_status

    launch_out = report.get("launch") or ""
    fg_activity = report.get("foreground_activity")
    if not fg_activity:
        for line in launch_out.splitlines():
            if line.startswith("Activity:"):
                fg_activity = line.split(":", 1)[1].strip()
                break

    events = []
    for idx, ev in enumerate(report.get("events") or [], start=1):
        events.append({
            "timestamp": ev.get("timestamp") or utc_now_iso(),
            "stage": ev.get("stage") or "ui_assertion",
            "status": "passed" if ev.get("passed") else "failed",
            "message": f"{idx}: {ev.get('assertion') or ev.get('message')}",
        })

    apk_info = report.get("apk") or {
        "sha256": report.get("apk_sha256"),
        "size_bytes": report.get("apk_size_bytes"),
        "package": report.get("apk_package"),
        "launch_activity": fg_activity,
    }
    build_info = report.get("build") or {"status": "not_run", "variant": None, "module": None, "log_ref": None}
    if "build.txt" in files and not build_info.get("log_ref"):
        build_info = {**build_info, "log_ref": files["build.txt"]["path"]}

    teardown = report.get("teardown") or {"attempted": True, "succeeded": True, "errors": []}

    return build_evidence_manifest(
        execution_id=execution_id,
        project_id=project_id,
        source_revision=actual_rev or source_revision,
        backend_id=backend_id,
        workflow_run_id=workflow_run_id,
        status=mapped_status,
        build=build_info,
        install={
            "status": "succeeded" if "Success" in (report.get("install") or "") else "not_run",
            "exit_code": 0 if "Success" in (report.get("install") or "") else None,
            "output": report.get("install"),
        },
        apk=apk_info,
        device={
            "serial": dev.get("serial"),
            "api": dev.get("api"),
            "abi": dev.get("abi") or ("x86_64" if sys_img and "x86_64" in sys_img else None),
            "profile": dev.get("profile") or "default",
        },
        toolchain={"emulator_version": emu_version, "sdk_version": str(dev.get("api")) if dev.get("api") else None},
        events=events,
        foreground_activity=fg_activity,
        assertions=list(report["assertions"] if report.get("assertions") is not None else (report.get("events") or [])),
        screenshots=screenshots,
        logs={
            "emulator": files["emulator.txt"]["path"] if "emulator.txt" in files else None,
            "logcat": files["logcat.txt"]["path"] if "logcat.txt" in files else None,
            "build": files["build.txt"]["path"] if "build.txt" in files else None,
            "workflow": None,
        },
        exit_statuses={
            "workflow": workflow_exit,
            "proof_runner": 0 if mapped_status == "succeeded" else 1,
            "emulator": (report.get("emulator_process") or {}).get("exit_code"),
            "cleanup": 0 if teardown.get("succeeded") else 1,
        },
        duration_seconds=report.get("duration_seconds"),
        cleanup=teardown,
        limitations=report.get("limitations") or None,
        transport=decoded.get("transport") or "bounded_log",
    )


_BUNDLE_CANDIDATES = (
    "report.json",
    "host_diagnostics.json",
    "preflight.json",
    "emulator.txt",
    "logcat.txt",
    "before.xml",
    "after.xml",
    "failure.xml",
    "build.txt",
    *SCREENSHOT_ALLOWLIST,
)


def export_evidence_zip(evidence_dir: Path, manifest: dict, zip_path: Path) -> dict:
    """Package retrieved evidence, manifest, and verified SHA-256 checksums into a local ZIP bundle."""
    if zip_path.is_symlink():
        raise LabError("unsafe_state", f"Refusing symlink bundle destination: {zip_path}")
    if not evidence_dir.is_dir():
        raise LabError("missing_evidence", f"Evidence directory missing: {evidence_dir}")

    payloads: dict[str, bytes] = {
        "manifest.json": (json.dumps(manifest, indent=2) + "\n").encode("utf-8"),
    }
    for fname in _BUNDLE_CANDIDATES:
        src = evidence_dir / fname
        if src.is_symlink():
            raise LabError("unsafe_state", f"Refusing symlink evidence file: {src.name}")
        if src.is_file():
            payloads[fname] = src.read_bytes()

    checksums = {
        name: {"size_bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
        for name, raw in sorted(payloads.items())
    }
    payloads["checksums.json"] = (json.dumps({"schema_version": 1, "files": checksums}, indent=2) + "\n").encode("utf-8")
    payloads["SHA256SUMS.txt"] = "".join(f"{checksums[n]['sha256']}  {n}\n" for n in sorted(checksums)).encode("utf-8")

    zip_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name in sorted(payloads):
            zf.writestr(name, payloads[name])

    with zipfile.ZipFile(zip_path, "r") as zf:
        bad_member = zf.testzip()
        if bad_member is not None:
            raise LabError("corrupted_bundle", f"ZIP integrity check failed on {bad_member}")
        recorded = json.loads(zf.read("checksums.json").decode("utf-8"))["files"]
        for name, meta in recorded.items():
            raw = zf.read(name)
            actual = hashlib.sha256(raw).hexdigest()
            if actual != meta["sha256"] or len(raw) != meta["size_bytes"]:
                raise LabError("corrupted_bundle", f"Checksum mismatch inside bundle for {name}")
        zip_names = sorted(zf.namelist())

    return {
        "zip_path": str(zip_path),
        "zip_sha256": hashlib.sha256(zip_path.read_bytes()).hexdigest(),
        "zip_size_bytes": zip_path.stat().st_size,
        "file_count": len(zip_names),
        "files": zip_names,
        "checksums": checksums,
        "valid_zip": True,
        "alternative_to": "GitHub Actions downloadable artifacts (disabled pending account storage allowance)",
    }
