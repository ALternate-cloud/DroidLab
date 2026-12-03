"""Independent APK validation, ABI/SDK compatibility, transfer policy, and device execution."""
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import time
import zipfile

from .android import inspect_apk
from .errors import LabError
from .evidence import utc_now_iso
from .ui import (
    Selector,
    UISelectorError,
    decode_and_validate_png,
    dismiss_keyboard_if_visible,
    require_foreground_package,
    wait_for_node,
)

_ABI_COMPAT_MAP = {
    "x86_64": {"x86_64", "x86"},
    "x86": {"x86"},
    "arm64-v8a": {"arm64-v8a", "armeabi-v7a", "armeabi"},
    "armeabi-v7a": {"armeabi-v7a", "armeabi"},
}
_PROVENANCE_PATH = Path(__file__).resolve().parents[1] / "fixtures" / "apk" / "PROVENANCE.json"


def load_approved_synthetic_apk_provenance() -> dict | None:
    """Load recorded provenance for the committed synthetic APK fixture, if present."""
    if not _PROVENANCE_PATH.is_file():
        return None
    return json.loads(_PROVENANCE_PATH.read_text(encoding="utf-8"))


def inspect_apk_abis(apk_path: Path) -> list[str]:
    """Inspect native shared-library ABI directories inside an APK zip archive."""
    if not apk_path.is_file():
        raise LabError("missing_source", f"APK file missing: {apk_path}")
    abis: set[str] = set()
    try:
        with zipfile.ZipFile(apk_path, "r") as zf:
            for name in zf.namelist():
                parts = Path(name).parts
                if len(parts) >= 3 and parts[0] == "lib" and parts[2].endswith(".so"):
                    abis.add(parts[1])
    except zipfile.BadZipFile as exc:
        raise LabError("invalid_apk", f"APK is not a valid ZIP archive: {apk_path}") from exc
    return sorted(abis)


def validate_apk_for_execution(
    apk_path: Path,
    *,
    expected_sha256: str | None = None,
    target_api: int = 35,
    target_abi: str = "x86_64",
) -> dict:
    """Validate APK manifest, checksum, launcher activity, SDK range, and ABI compatibility."""
    meta = inspect_apk(apk_path)
    if expected_sha256 and meta["sha256"] != expected_sha256:
        raise LabError(
            "checksum_mismatch",
            f"APK SHA-256 mismatch: expected {expected_sha256}, got {meta['sha256']}.",
        )
    if not meta.get("launch_activity"):
        raise LabError("missing_launcher", f"APK {meta['package']} declares no launchable activity.")

    min_sdk = int(meta["min_sdk"]) if meta.get("min_sdk") and str(meta["min_sdk"]).isdigit() else None
    if min_sdk is not None and min_sdk > target_api:
        raise LabError(
            "incompatible_sdk",
            f"APK requires minSdk {min_sdk}, exceeding target device API {target_api}.",
        )

    abis = inspect_apk_abis(apk_path)
    supported_abis = _ABI_COMPAT_MAP.get(target_abi, {target_abi})
    if abis and not (set(abis) & supported_abis):
        raise LabError(
            "incompatible_abi",
            f"APK native ABIs {abis} are incompatible with target ABI '{target_abi}' (supports {sorted(supported_abis)}).",
        )

    return {
        "apk_path": str(apk_path),
        "sha256": meta["sha256"],
        "size_bytes": meta["size_bytes"],
        "package": meta["package"],
        "launch_activity": meta["launch_activity"],
        "min_sdk": min_sdk,
        "target_sdk": int(meta["target_sdk"]) if meta.get("target_sdk") and str(meta["target_sdk"]).isdigit() else None,
        "native_abis": abis,
        "abi_compatible": True,
        "abi_mode": "universal" if not abis else "native_matched",
    }


def _find_apksigner(sdk_root: Path | None) -> str | None:
    if sdk_root is not None and (sdk_root / "build-tools").is_dir():
        versions: list[tuple[tuple[int, ...], Path]] = []
        for path in (sdk_root / "build-tools").iterdir():
            if path.is_dir() and re.fullmatch(r"\d+(?:\.\d+)*", path.name):
                versions.append((tuple(map(int, path.name.split("."))), path))
        for _, vdir in sorted(versions, reverse=True):
            candidate = vdir / "apksigner"
            if candidate.is_file():
                return str(candidate)
    return shutil.which("apksigner")


def verify_apk_signature(
    apk_path: Path,
    *,
    sdk_root: Path | None = None,
    require: bool = False,
    run_cmd=None,
) -> dict:
    """Verify APK cryptographic signatures using apksigner without altering the APK."""
    if not apk_path.is_file():
        raise LabError("missing_source", f"APK file missing: {apk_path}")

    tool = _find_apksigner(sdk_root) if run_cmd is None else "apksigner"
    if not tool:
        if require:
            raise LabError("missing_sdk_tool", "apksigner is required to verify the APK signature.")
        return {"verified": None, "status": "unavailable", "detail": "apksigner not found"}

    cmd = [tool, "verify", "--verbose", "--print-certs", str(apk_path)]
    if run_cmd is not None:
        rc, out = run_cmd(cmd)
    else:
        proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
        rc, out = proc.returncode, (proc.stdout or "") + (proc.stderr or "")

    if rc != 0:
        raise LabError("invalid_apk_signature", f"APK signature verification failed: {out.strip()}")

    schemes = {
        "v1": "Verified using v1 scheme (JAR signing): true" in out,
        "v2": "Verified using v2 scheme (APK Signature Scheme v2): true" in out,
        "v3": "Verified using v3 scheme (APK Signature Scheme v3): true" in out,
    }
    dn_match = re.search(r"Signer #1 certificate DN:\s*(.+)", out)
    sha_match = re.search(r"Signer #1 certificate SHA-256 digest:\s*([0-9a-fA-F]{64})", out)
    return {
        "verified": True,
        "schemes": schemes,
        "signer_dn": dn_match.group(1).strip() if dn_match else None,
        "signer_sha256": sha_match.group(1).lower() if sha_match else None,
    }


def validate_apk_transfer(project_record: dict, backend_id: str) -> dict:
    """Allow approved committed synthetic APK fixture; refuse uploading arbitrary/private APKs publicly."""
    source = project_record.get("source") or {}
    kind = source.get("kind")
    if backend_id == "github-actions" and kind == "apk":
        provenance = load_approved_synthetic_apk_provenance()
        if provenance and source.get("sha256") == provenance.get("sha256"):
            return {
                "allowed": True,
                "mode": "approved_synthetic_apk_fixture",
                "project_source": provenance.get("fixture_id", "synthetic-apk"),
            }
        raise LabError(
            "unsafe_transfer",
            "Refusing to upload local/private APK to a public GitHub repository or public workflow logs. "
            "No free private binary transfer channel is enabled on github-actions; only the approved committed synthetic APK fixture is permitted.",
        )
    return {"allowed": True, "mode": "public_source_checkout" if kind == "github" else "local_device"}


def execute_apk_journey(
    apk_meta: dict,
    serial: str,
    adb_device_fn,
    *,
    out_dir: Path,
    steps: list[dict] | None = None,
    uninstall_after: bool = False,
    foreground_attempts: int = 4,
    foreground_retry_delay_seconds: float = 0.5,
    sleep_fn=time.sleep,
    result_out: dict | None = None,
) -> dict:
    """Install, launch, affirmatively verify foreground, run UI steps, collect evidence before cleanup."""
    out_dir.mkdir(parents=True, exist_ok=True)
    package = apk_meta["package"]
    apk_path = apk_meta["apk_path"]
    result = result_out if result_out is not None else {}
    result.clear()
    result.update({
        "serial": serial,
        "package": package,
        "apk_sha256": apk_meta["sha256"],
        "install": {"status": "not_run", "output": None},
        "foreground_activity": None,
        "foreground": None,
        "pid": None,
        "events": [],
        "assertions": [],
        "screenshots": [],
        "hierarchy_files": [],
        "logcat_path": None,
        "diagnostic_errors": {},
        "failure": None,
        "cleanup": {"attempted": False, "succeeded": False, "errors": []},
        "status": "running",
    })

    def hierarchy() -> bytes:
        adb_device_fn("shell", "uiautomator", "dump", "/sdcard/window.xml")
        return adb_device_fn("exec-out", "cat", "/sdcard/window.xml")

    def capture_screenshot(filename: str) -> dict:
        png_bytes = adb_device_fn("exec-out", "screencap", "-p")
        out_path = out_dir / filename
        out_path.write_bytes(png_bytes)
        meta = {"name": filename, "path": str(out_path), **decode_and_validate_png(png_bytes)}
        result["screenshots"].append(meta)
        return meta

    caught: Exception | None = None
    try:
        if Path(apk_path).is_file() and apk_meta.get("sha256"):
            actual_sha = hashlib.sha256(Path(apk_path).read_bytes()).hexdigest()
            if actual_sha != apk_meta["sha256"]:
                raise LabError(
                    "checksum_mismatch",
                    f"Pre-install APK SHA-256 mismatch: expected {apk_meta['sha256']}, got {actual_sha}.",
                )
        install_out = adb_device_fn("install", "-r", str(apk_path)).decode(errors="replace")
        if "Failure" in install_out:
            raise LabError("install_failed", f"ADB install failed: {install_out.strip()}")
        result["install"] = {"status": "succeeded", "output": install_out}
        result["events"].append({
            "timestamp": utc_now_iso(), "stage": "install", "passed": True,
            "assertion": f"installed {package}",
        })

        resolved = adb_device_fn("shell", "cmd", "package", "resolve-activity", "--brief", package).decode(
            errors="replace"
        ).strip().splitlines()
        if not resolved:
            raise LabError("launch_failed", f"Unable to resolve launcher activity for {package}.")
        activity = resolved[-1]
        adb_device_fn("shell", "am", "start", "-W", "-n", activity)
        pid = adb_device_fn("shell", "pidof", package).decode(errors="replace").strip()
        if not pid:
            raise LabError("launch_failed", f"Process absent after launch for {package}.")
        result["foreground_activity"] = activity
        result["pid"] = pid
        result["events"].append({
            "timestamp": utc_now_iso(), "stage": "launch", "passed": True,
            "assertion": f"launched {activity} pid={pid}",
        })

        fg_info = require_foreground_package(
            adb_device_fn,
            package,
            attempts=foreground_attempts,
            retry_delay_seconds=foreground_retry_delay_seconds,
            sleep_fn=sleep_fn,
        )
        result["foreground"] = fg_info
        result["events"].append({
            "timestamp": utc_now_iso(), "stage": "foreground_verify", "passed": True,
            "assertion": f"foreground={package} (attempts={fg_info['attempts']})",
        })

        before_xml = hierarchy()
        out_dir.joinpath("before.xml").write_bytes(before_xml)
        result["hierarchy_files"].append("before.xml")
        capture_screenshot("before.png")
        result["events"].append({
            "timestamp": utc_now_iso(), "stage": "before_capture", "passed": True,
            "assertion": "captured before.xml and before.png",
        })

        for step in steps or []:
            action = step.get("action")
            selector = Selector(**step["selector"])
            node, _ = wait_for_node(hierarchy, selector, timeout_seconds=float(step.get("timeout_seconds", 20.0)))
            if action == "assert":
                label = step.get("label") or selector.describe()
                assertion_rec = {"timestamp": utc_now_iso(), "stage": "ui_assertion", "passed": True, "assertion": label}
                result["assertions"].append(assertion_rec)
                result["events"].append(assertion_rec)
            elif action == "tap":
                x, y = node.center()
                adb_device_fn("shell", "input", "tap", str(x), str(y))
                result["events"].append({
                    "timestamp": utc_now_iso(), "stage": "ui_step", "passed": True,
                    "assertion": f"tap {selector.describe()}",
                })
            elif action == "input":
                x, y = node.center()
                adb_device_fn("shell", "input", "tap", str(x), str(y))
                adb_device_fn("shell", "input", "text", str(step["text"]))
                kb = dismiss_keyboard_if_visible(
                    adb_device_fn,
                    package,
                    sleep_fn=sleep_fn,
                    foreground_attempts=foreground_attempts,
                    foreground_retry_delay_seconds=foreground_retry_delay_seconds,
                )
                fg_state = kb.get("foreground_ok")
                if fg_state is False:
                    raise LabError("foreground_mismatch", f"Application left foreground during keyboard dismissal: {kb.get('foreground_diag')}")
                if fg_state is None:
                    raise LabError("foreground_unknown", f"Foreground state inconclusive after keyboard dismissal: {kb.get('foreground_diag')}")
                result["events"].append({
                    "timestamp": utc_now_iso(), "stage": "ui_step", "passed": True,
                    "assertion": f"input {selector.describe()} keyboard={kb['action']}",
                })
            else:
                raise LabError("invalid_request", f"Unsupported UI step action '{action}'.")

        after_xml = hierarchy()
        out_dir.joinpath("after.xml").write_bytes(after_xml)
        result["hierarchy_files"].append("after.xml")
        capture_screenshot("after.png")
        result["events"].append({
            "timestamp": utc_now_iso(), "stage": "after_capture", "passed": True,
            "assertion": "captured after.xml and after.png",
        })
        result["status"] = "succeeded"
    except UISelectorError as exc:
        caught = LabError("ui_assertion_failed", str(exc))
    except (subprocess.SubprocessError, OSError, ValueError) as exc:
        caught = LabError("execution_failed", str(exc))
    except LabError as exc:
        if isinstance(exc.details, dict) and "foreground" in exc.details:
            result["foreground"] = exc.details["foreground"]
        caught = exc
    finally:
        # Collect logcat (and failure UI/screenshot diagnostics if failed) BEFORE application cleanup.
        try:
            logcat = adb_device_fn("logcat", "-v", "time", "-d", "-t", "150")[:65536]
            out_dir.joinpath("logcat.txt").write_bytes(logcat)
            result["logcat_path"] = str(out_dir / "logcat.txt")
        except Exception as exc:
            result["diagnostic_errors"]["logcat"] = f"{type(exc).__name__}: {exc}"

        if caught is not None:
            orig_code = getattr(caught, "code", "execution_failed")
            orig_msg = str(caught)
            result["status"] = "failed"
            result["failure"] = {"category": orig_code, "type": type(caught).__name__, "message": orig_msg}
            result["events"].append({
                "timestamp": utc_now_iso(), "stage": orig_code, "passed": False,
                "assertion": orig_msg,
            })
            try:
                fail_xml = hierarchy()
                out_dir.joinpath("failure.xml").write_bytes(fail_xml)
                result["hierarchy_files"].append("failure.xml")
            except Exception as exc:
                result["diagnostic_errors"]["failure_hierarchy"] = f"{type(exc).__name__}: {exc}"
            try:
                capture_screenshot("failure.png")
            except Exception as exc:
                result["diagnostic_errors"]["failure_screenshot"] = f"{type(exc).__name__}: {exc}"

        cleanup_errors: list[str] = []
        result["cleanup"]["attempted"] = True
        try:
            adb_device_fn("shell", "am", "force-stop", package)
        except Exception as exc:
            cleanup_errors.append(f"force-stop: {exc}")
        if uninstall_after:
            try:
                adb_device_fn("uninstall", package)
            except Exception as exc:
                cleanup_errors.append(f"uninstall: {exc}")
        result["cleanup"]["errors"] = cleanup_errors
        result["cleanup"]["succeeded"] = not cleanup_errors

    if caught is not None:
        orig_code = getattr(caught, "code", "execution_failed")
        orig_msg = str(caught)
        raise LabError(orig_code, orig_msg, details=result) from caught
    return result
