"""Independent APK validation, ABI/SDK compatibility, transfer policy, and device execution."""
import json
from pathlib import Path
import subprocess
import zipfile

from .android import inspect_apk
from .errors import LabError
from .ui import (
    Selector,
    UISelectorError,
    decode_and_validate_png,
    dismiss_keyboard_if_visible,
    verify_foreground_package,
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
) -> dict:
    """Install, launch, verify foreground, run optional UI steps, collect evidence, and clean up."""
    out_dir.mkdir(parents=True, exist_ok=True)
    package = apk_meta["package"]
    apk_path = apk_meta["apk_path"]
    result: dict = {
        "serial": serial,
        "package": package,
        "apk_sha256": apk_meta["sha256"],
        "events": [],
        "assertions": [],
        "screenshots": [],
        "cleanup": {"attempted": False, "succeeded": False, "errors": []},
    }

    def hierarchy() -> bytes:
        adb_device_fn("shell", "uiautomator", "dump", "/sdcard/window.xml")
        return adb_device_fn("exec-out", "cat", "/sdcard/window.xml")

    caught: Exception | None = None
    try:
        install_out = adb_device_fn("install", "-r", str(apk_path)).decode(errors="replace")
        if "Failure" in install_out:
            raise LabError("install_failed", f"ADB install failed: {install_out.strip()}")
        result["install"] = {"status": "succeeded", "output": install_out}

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
        fg_ok, fg_diag = verify_foreground_package(adb_device_fn, package)
        if fg_ok is False:
            raise LabError("foreground_mismatch", f"Unexpected foreground app after launch: {fg_diag}")
        result["foreground_activity"] = activity
        result["pid"] = pid

        before_xml = hierarchy()
        out_dir.joinpath("before.xml").write_bytes(before_xml)
        before_png = adb_device_fn("exec-out", "screencap", "-p")
        out_dir.joinpath("before.png").write_bytes(before_png)
        result["screenshots"].append({"name": "before.png", "path": str(out_dir / "before.png"), **decode_and_validate_png(before_png)})

        for step in steps or []:
            action = step.get("action")
            selector = Selector(**step["selector"])
            node, _ = wait_for_node(hierarchy, selector, timeout_seconds=float(step.get("timeout_seconds", 20.0)))
            if action == "assert":
                result["assertions"].append({"assertion": step.get("label") or selector.describe(), "passed": True})
            elif action == "tap":
                x, y = node.center()
                adb_device_fn("shell", "input", "tap", str(x), str(y))
            elif action == "input":
                x, y = node.center()
                adb_device_fn("shell", "input", "tap", str(x), str(y))
                adb_device_fn("shell", "input", "text", str(step["text"]))
                kb = dismiss_keyboard_if_visible(adb_device_fn, package)
                if kb.get("foreground_ok") is False:
                    raise LabError("foreground_mismatch", "Application left foreground during keyboard dismissal.")
            else:
                raise LabError("invalid_request", f"Unsupported UI step action '{action}'.")

        after_xml = hierarchy()
        out_dir.joinpath("after.xml").write_bytes(after_xml)
        after_png = adb_device_fn("exec-out", "screencap", "-p")
        out_dir.joinpath("after.png").write_bytes(after_png)
        result["screenshots"].append({"name": "after.png", "path": str(out_dir / "after.png"), **decode_and_validate_png(after_png)})
        logcat = adb_device_fn("logcat", "-d", "-t", "150")[:65536]
        out_dir.joinpath("logcat.txt").write_bytes(logcat)
        result["logcat_path"] = str(out_dir / "logcat.txt")
        result["status"] = "succeeded"
    except UISelectorError as exc:
        caught = LabError("ui_assertion_failed", str(exc))
    except (subprocess.SubprocessError, OSError, ValueError) as exc:
        caught = LabError("execution_failed", str(exc))
    except LabError as exc:
        caught = exc
    finally:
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
        if result["cleanup"]["errors"]:
            raise LabError(
                getattr(caught, "code", "execution_failed"),
                f"{caught} (cleanup errors: {result['cleanup']['errors']})",
            ) from caught
        raise caught
    return result
