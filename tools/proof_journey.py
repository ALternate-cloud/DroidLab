"""Single bounded device trial. Evidence is real device output."""
import argparse
import base64
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat as stat_mod
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from droidlab.ui import (  # noqa: E402
    PNG_SIGNATURE,
    Selector,
    UISelectorError,
    decode_and_validate_png,
    dismiss_keyboard_if_visible,
    parse_hierarchy,
    verify_foreground_package,
    wait_for_node,
)

DEFAULT_SERIAL = "emulator-5554"
DEFAULT_BOOT_TIMEOUT_SECONDS = 600
DEFAULT_POLL_INTERVAL_SECONDS = 2.0
DEFAULT_ADB_TIMEOUT_SECONDS = 30.0
DEFAULT_EMULATOR_LOG_MAX_BYTES = 32768
DEFAULT_LOGCAT_MAX_BYTES = 65536
DEFAULT_TRANSPORT_MAX_BYTES = 500000
DEFAULT_SCREENSHOT_MAX_BYTES = 200 * 1024
SCREENSHOT_ALLOWLIST = ("before.png", "after.png", "failure.png")
DEFAULT_MIN_FREE_MEM_KB = 3 * 1024 * 1024
DEFAULT_MIN_FREE_DISK_BYTES = 4 * 1024 * 1024 * 1024
PRIORITY_ORDER = (
    "report.json",
    "host_diagnostics.json",
    "preflight.json",
    "emulator.txt",
    "logcat.txt",
    "before.xml",
    "after.xml",
    "failure.xml",
)
ANDROID_ENV_KEYS = (
    "ANDROID_HOME",
    "ANDROID_SDK_ROOT",
    "ANDROID_SDK_HOME",
    "ANDROID_AVD_HOME",
    "HOME",
    "XDG_CONFIG_HOME",
)


class ProofError(RuntimeError):
    """Typed failure carrying an explicit diagnostic category."""

    def __init__(self, category: str, message: str):
        super().__init__(message)
        self.category = category


@dataclass
class ProofConfig:
    """Paths, identifiers, and bounded budgets for one proof execution."""

    serial: str = DEFAULT_SERIAL
    apk_path: Path = Path("/tmp/proof/app.apk")
    package: str = "org.droidlab.journey"
    project_id: str = "standalone-journey-fixture"
    avd_name: str = "proof"
    avd_home: Path | None = None
    out_dir: Path = Path("evidence")
    emulator_log_path: Path = Path("/tmp/proof/emulator.log")
    emulator_pid_path: Path = Path("/tmp/proof/emulator.pid")
    emulator_exit_path: Path = Path("/tmp/proof/emulator.exit")
    emulator_args_path: Path = Path("/tmp/proof/emulator-args.txt")
    accel_check_path: Path = Path("/tmp/proof/accel-check.txt")
    accel_rc_path: Path = Path("/tmp/proof/accel-check.rc")
    emulator_version_path: Path = Path("/tmp/proof/emulator-version.txt")
    emulator_version_rc_path: Path = Path("/tmp/proof/emulator-version.rc")
    qemu_path_file: Path = Path("/tmp/proof/qemu-path.txt")
    qemu_ldd_path: Path = Path("/tmp/proof/qemu-ldd.txt")
    list_avds_path: Path = Path("/tmp/proof/list-avds.txt")
    preflight_path: Path = Path("/tmp/proof/preflight.json")
    proc_root: Path = Path("/proc")
    kvm_path: Path = Path("/dev/kvm")
    android_home: Path | None = None
    system_image: str = "system-images;android-35;google_apis;x86_64"
    emulator_pid: int | None = None
    boot_timeout_seconds: float = DEFAULT_BOOT_TIMEOUT_SECONDS
    poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS
    adb_timeout_seconds: float = DEFAULT_ADB_TIMEOUT_SECONDS
    emulator_log_max_bytes: int = DEFAULT_EMULATOR_LOG_MAX_BYTES
    logcat_max_bytes: int = DEFAULT_LOGCAT_MAX_BYTES
    transport_max_bytes: int = DEFAULT_TRANSPORT_MAX_BYTES
    screenshot_max_bytes: int = DEFAULT_SCREENSHOT_MAX_BYTES
    allow_screenshot_transport: bool = False
    min_free_mem_kb: int = DEFAULT_MIN_FREE_MEM_KB
    min_free_disk_bytes: int = DEFAULT_MIN_FREE_DISK_BYTES
    execution_id: str = "local"
    source_revision: str = "unknown"

    @classmethod
    def from_env(cls) -> "ProofConfig":
        """Build configuration from the process environment."""
        pid_raw = os.environ.get("DROIDLAB_EMULATOR_PID", "").strip()
        pid = int(pid_raw) if pid_raw.isdigit() else None
        if pid is None:
            pid_file = Path("/tmp/proof/emulator.pid")
            if pid_file.is_file():
                text = pid_file.read_text(encoding="utf-8", errors="replace").strip()
                if text.isdigit():
                    pid = int(text)
        android_home_raw = os.environ.get("ANDROID_HOME")
        avd_home_raw = os.environ.get("ANDROID_AVD_HOME")
        project_id = "standalone-journey-fixture"
        allow_ss = (
            os.environ.get("DROIDLAB_ALLOW_FIXTURE_SCREENSHOT_LOG") == "1"
            and project_id == "standalone-journey-fixture"
        )
        return cls(
            android_home=Path(android_home_raw) if android_home_raw else None,
            avd_home=Path(avd_home_raw) if avd_home_raw else None,
            system_image=os.environ.get("DROIDLAB_SYSTEM_IMAGE", "system-images;android-35;google_apis;x86_64"),
            emulator_pid=pid,
            boot_timeout_seconds=float(os.environ.get("DROIDLAB_BOOT_TIMEOUT_SECONDS", DEFAULT_BOOT_TIMEOUT_SECONDS)),
            allow_screenshot_transport=allow_ss,
            execution_id=os.environ.get("GITHUB_RUN_ID", "local"),
            source_revision=os.environ.get("GITHUB_SHA", "unknown"),
        )


def inspect_process(pid: int | None, proc_root: Path = Path("/proc")) -> dict:
    """Return process state distinguishing running, zombie, and missing processes."""
    if pid is None:
        return {"pid": None, "state": "unknown"}
    stat_path = proc_root / str(pid) / "stat"
    if proc_root.is_dir():
        try:
            raw_stat = stat_path.read_text(encoding="utf-8", errors="replace")
        except (FileNotFoundError, ProcessLookupError):
            return {"pid": pid, "state": "missing"}
        except OSError as exc:
            return {"pid": pid, "state": "unknown", "error": str(exc)}
        # Comm field may contain spaces or parentheses; parse after the final ')'.
        tail = raw_stat.rsplit(")", 1)[-1].strip().split()
        proc_state = tail[0] if tail else "?"
        if proc_state == "Z":
            return {"pid": pid, "state": "zombie", "proc_state": proc_state}
        return {"pid": pid, "state": "running", "proc_state": proc_state}
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return {"pid": pid, "state": "missing"}
    except PermissionError:
        return {"pid": pid, "state": "running", "proc_state": "unknown"}
    return {"pid": pid, "state": "running", "proc_state": "unknown"}


def read_exit_code(exit_path: Path, wait_seconds: float = 0.5) -> int | None:
    """Read an integer exit status written by the emulator supervisor, waiting briefly if needed."""
    deadline = time.monotonic() + max(0.0, wait_seconds)
    while True:
        if exit_path.is_file():
            raw = exit_path.read_text(encoding="utf-8", errors="replace").strip()
            if raw.lstrip("-").isdigit():
                return int(raw)
            return None
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.05)


def read_bounded_log(path: Path, max_bytes: int = DEFAULT_EMULATOR_LOG_MAX_BYTES) -> bytes:
    """Read a log file preserving both startup head and failure tail within max_bytes."""
    raw = path.read_bytes()
    if len(raw) <= max_bytes:
        return raw
    if max_bytes < 128:
        return raw[:max_bytes]
    approx_marker = len(f"\n... [truncated {len(raw)} bytes] ...\n".encode("ascii"))
    available = max(0, max_bytes - approx_marker)
    head_len = available // 2
    tail_len = available - head_len
    omitted = len(raw) - head_len - tail_len
    marker = f"\n... [truncated {omitted} bytes] ...\n".encode("ascii")
    tail = raw[-tail_len:] if tail_len > 0 else b""
    return raw[:head_len] + marker + tail


def parse_adb_devices(output: str, serial: str) -> str:
    """Extract the adb device state for serial from `adb devices -l` output."""
    for line in output.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("List of devices"):
            continue
        parts = stripped.split()
        if parts and parts[0] == serial:
            return parts[1] if len(parts) > 1 else "unknown"
    return "absent"


def png_metadata(
    path: Path,
    max_transport_bytes: int = DEFAULT_SCREENSHOT_MAX_BYTES,
    allow_transport: bool = False,
) -> dict:
    """Summarize and validate a PNG screenshot artifact."""
    raw = path.read_bytes()
    within_limit = len(raw) <= max_transport_bytes
    can_transport = allow_transport and path.name in SCREENSHOT_ALLOWLIST and within_limit
    info: dict = {
        "file": path.name,
        "size_bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "is_png": raw.startswith(PNG_SIGNATURE),
        "within_transport_limit": within_limit,
        "omitted_from_log": not can_transport,
    }
    try:
        decoded = decode_and_validate_png(raw)
        info["valid_png"] = True
        info["width"] = decoded["width"]
        info["height"] = decoded["height"]
        info["decoded_bytes"] = decoded["decoded_bytes"]
    except Exception as exc:
        info["valid_png"] = False
        info["validation_error"] = f"{type(exc).__name__}: {exc}"
    return info


def _run_probe(errors: dict, name: str, fn):
    """Run one diagnostic probe independently so failures never suppress siblings."""
    try:
        return fn()
    except Exception as exc:
        errors[name] = f"{type(exc).__name__}: {exc}"
        return None


def _default_run_cmd(cmd: list[str], timeout: float = 15.0) -> tuple[int, str]:
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    combined = (proc.stdout or "") + (proc.stderr or "")
    return proc.returncode, combined.strip()


def _read_optional_rc(path: Path) -> int | None:
    if not path.is_file():
        return None
    text = path.read_text(encoding="utf-8", errors="replace").strip()
    return int(text) if text.lstrip("-").isdigit() else None


def _parse_meminfo(proc_root: Path) -> dict[str, int] | None:
    meminfo = proc_root / "meminfo"
    if not meminfo.is_file():
        return None
    wanted = ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree")
    parsed: dict[str, int] = {}
    for line in meminfo.read_text(encoding="utf-8", errors="replace").splitlines():
        key = line.split(":", 1)[0]
        if key in wanted:
            nums = re.findall(r"\d+", line.split(":", 1)[1])
            if nums:
                parsed[key + "_kB"] = int(nums[0])
    return parsed


def _parse_missing_libs(ldd_text: str) -> list[str]:
    return [line.strip() for line in ldd_text.splitlines() if "not found" in line]


def collect_host_diagnostics(config: ProofConfig, run_cmd=_default_run_cmd) -> dict:
    """Collect emulator, system-image, KVM, library, Android env, CPU, memory, and disk diagnostics."""
    errors: dict[str, str] = {}
    sdk = config.android_home
    emulator_bin = str(sdk / "emulator" / "emulator") if sdk else "emulator"

    def probe_android_env():
        env_map = {key: os.environ.get(key) for key in ANDROID_ENV_KEYS}
        if config.avd_home is not None:
            env_map["ANDROID_AVD_HOME"] = str(config.avd_home)
        if config.android_home is not None:
            env_map["ANDROID_HOME"] = str(config.android_home)
        return env_map

    def probe_emulator_version():
        if config.emulator_version_path.is_file():
            out = config.emulator_version_path.read_text(encoding="utf-8", errors="replace").strip()
            return {
                "returncode": _read_optional_rc(config.emulator_version_rc_path),
                "output": "\n".join(out.splitlines()[:10]),
                "source": "preflight_file",
            }
        rc, out = run_cmd([emulator_bin, "-version"], timeout=15.0)
        return {"returncode": rc, "output": "\n".join(out.splitlines()[:10]), "source": "live_probe"}

    def probe_accel_check():
        if config.accel_check_path.is_file():
            out = config.accel_check_path.read_text(encoding="utf-8", errors="replace").strip()
            return {
                "returncode": _read_optional_rc(config.accel_rc_path),
                "output": out,
                "source": "preflight_file",
            }
        rc, out = run_cmd([emulator_bin, "-accel-check"], timeout=15.0)
        return {"returncode": rc, "output": out, "source": "live_probe"}

    def probe_qemu_dependencies():
        qemu_path = None
        if config.qemu_path_file.is_file():
            qemu_path = config.qemu_path_file.read_text(encoding="utf-8", errors="replace").strip() or None
        elif sdk:
            found = list((sdk / "emulator").glob("**/qemu-system-x86_64"))
            qemu_path = str(found[0]) if found else None

        ldd_output = None
        if config.qemu_ldd_path.is_file():
            ldd_output = config.qemu_ldd_path.read_text(encoding="utf-8", errors="replace")
        elif qemu_path:
            _, ldd_output = run_cmd(["ldd", qemu_path], timeout=15.0)

        missing = _parse_missing_libs(ldd_output or "")
        return {
            "qemu_binary": qemu_path,
            "missing_libraries": missing,
            "ldd_sample": "\n".join((ldd_output or "").splitlines()[:40]),
        }

    def probe_system_image():
        info: dict = {"configured": config.system_image}
        if sdk:
            props_path = sdk.joinpath(*config.system_image.split(";"), "source.properties")
            if props_path.is_file():
                info["source_properties"] = props_path.read_text(encoding="utf-8", errors="replace").strip()
            else:
                info["source_properties_present"] = False
        try:
            rc, avds = run_cmd(["avdmanager", "list", "avd"], timeout=15.0)
            info["avdmanager_list_rc"] = rc
            info["avdmanager_list"] = avds[:4096]
        except Exception as exc:
            info["avdmanager_error"] = f"{type(exc).__name__}: {exc}"
        return info

    def probe_avd_visibility():
        avd_home = config.avd_home
        ini_exists = bool(avd_home and (avd_home / f"{config.avd_name}.ini").is_file())
        dir_exists = bool(avd_home and (avd_home / f"{config.avd_name}.avd").is_dir())
        if config.list_avds_path.is_file():
            list_out = config.list_avds_path.read_text(encoding="utf-8", errors="replace").strip()
        else:
            _, list_out = run_cmd([emulator_bin, "-list-avds"], timeout=15.0)
        return {
            "avd_home": str(avd_home) if avd_home else None,
            "ini_exists": ini_exists,
            "avd_dir_exists": dir_exists,
            "emulator_list_avds": [line.strip() for line in list_out.splitlines() if line.strip()],
        }

    def probe_emulator_args():
        if config.emulator_args_path.is_file():
            return config.emulator_args_path.read_text(encoding="utf-8", errors="replace").splitlines()
        return None

    def probe_cpu():
        info: dict = {"logical_cpus": os.cpu_count()}
        cpuinfo = config.proc_root / "cpuinfo"
        if cpuinfo.is_file():
            lines = cpuinfo.read_text(encoding="utf-8", errors="replace").splitlines()
            models = [line.split(":", 1)[1].strip() for line in lines if line.startswith("model name")]
            flags_lines = [line.split(":", 1)[1].strip().split() for line in lines if line.startswith("flags")]
            if models:
                info["model"] = models[0]
            if flags_lines:
                info["virt_flags"] = [flag for flag in ("vmx", "svm", "hypervisor") if flag in flags_lines[0]]
        return info

    def probe_memory():
        return _parse_meminfo(config.proc_root)

    def probe_disk():
        targets = [Path("/"), Path("/tmp")]
        if sdk and sdk.exists():
            targets.append(sdk)
        usage = {}
        for target in targets:
            du = shutil.disk_usage(target)
            usage[str(target)] = {
                "total_bytes": du.total,
                "used_bytes": du.used,
                "free_bytes": du.free,
            }
        return usage

    def probe_kvm():
        kvm = config.kvm_path
        if not kvm.exists():
            return {"exists": False}
        st = kvm.stat()
        return {
            "exists": True,
            "mode": oct(stat_mod.S_IMODE(st.st_mode)),
            "uid": st.st_uid,
            "gid": st.st_gid,
            "readable": os.access(kvm, os.R_OK),
            "writable": os.access(kvm, os.W_OK),
        }

    return {
        "android_env": _run_probe(errors, "android_env", probe_android_env),
        "emulator_version": _run_probe(errors, "emulator_version", probe_emulator_version),
        "accel_check": _run_probe(errors, "accel_check", probe_accel_check),
        "qemu_dependencies": _run_probe(errors, "qemu_dependencies", probe_qemu_dependencies),
        "system_image": _run_probe(errors, "system_image", probe_system_image),
        "avd_visibility": _run_probe(errors, "avd_visibility", probe_avd_visibility),
        "emulator_args": _run_probe(errors, "emulator_args", probe_emulator_args),
        "cpu": _run_probe(errors, "cpu", probe_cpu),
        "memory": _run_probe(errors, "memory", probe_memory),
        "disk": _run_probe(errors, "disk", probe_disk),
        "kvm": _run_probe(errors, "kvm", probe_kvm),
        "errors": errors,
    }


def _default_adb(serial: str, timeout: float, *args: str) -> bytes:
    return subprocess.check_output(["adb", "-s", serial, *args], timeout=timeout, stderr=subprocess.STDOUT)


def _default_adb_global(timeout: float, *args: str) -> bytes:
    return subprocess.check_output(["adb", *args], timeout=timeout, stderr=subprocess.STDOUT)


def run_preflight(
    config: ProofConfig,
    host_diag: dict | None = None,
    adb_global_fn=None,
    run_cmd=_default_run_cmd,
    which_fn=shutil.which,
) -> dict:
    """Validate SDK paths, executables, shared libs, AVD visibility, image, KVM, resources, and ADB."""
    diag = host_diag if host_diag is not None else collect_host_diagnostics(config, run_cmd=run_cmd)
    glob_adb = adb_global_fn or (lambda *a: _default_adb_global(config.adb_timeout_seconds, *a))
    checks: dict[str, dict] = {}

    sdk = config.android_home
    if sdk is None or not sdk.is_dir():
        checks["sdk_paths"] = {"ok": False, "detail": f"ANDROID_HOME missing or not a directory: {sdk}"}
    else:
        required_paths = [
            sdk / "platforms" / "android-35" / "android.jar",
            sdk / "build-tools" / "35.0.0",
            sdk / "platform-tools",
            sdk / "emulator",
            sdk / "cmdline-tools",
        ]
        missing = [str(p) for p in required_paths if not p.exists()]
        checks["sdk_paths"] = {
            "ok": not missing,
            "detail": "All SDK directories present" if not missing else f"Missing SDK paths: {missing}",
        }

    emu_bin = sdk / "emulator" / "emulator" if sdk else None
    adb_bin = sdk / "platform-tools" / "adb" if sdk else None
    avdmgr_bin = sdk / "cmdline-tools" / "latest" / "bin" / "avdmanager" if sdk else None
    qemu_bin_raw = (diag.get("qemu_dependencies") or {}).get("qemu_binary")
    exec_missing = []
    for label, path, cmd_name in (
        ("emulator", emu_bin, "emulator"),
        ("adb", adb_bin, "adb"),
        ("avdmanager", avdmgr_bin, "avdmanager"),
        ("qemu-system-x86_64", Path(qemu_bin_raw) if qemu_bin_raw else None, "qemu-system-x86_64"),
    ):
        found = bool((path and path.is_file() and os.access(path, os.X_OK)) or which_fn(cmd_name))
        if not found:
            exec_missing.append(label)
    checks["executables"] = {
        "ok": not exec_missing,
        "detail": "All required executables found" if not exec_missing else f"Missing executables: {exec_missing}",
    }

    qemu_deps = diag.get("qemu_dependencies") or {}
    missing_libs = qemu_deps.get("missing_libraries") or []
    ldd_sample = qemu_deps.get("ldd_sample") or ""
    emu_ver = diag.get("emulator_version") or {}
    ver_rc = emu_ver.get("returncode")
    lib_ok = (not missing_libs) and ("=>" in ldd_sample) and (ver_rc == 0) and bool(qemu_deps.get("qemu_binary"))
    checks["native_libraries"] = {
        "ok": lib_ok,
        "missing_libraries": missing_libs,
        "emulator_version_rc": ver_rc,
        "detail": "Native libraries and emulator -version verified"
        if lib_ok
        else f"Native dependency error (missing_libs={missing_libs}, emulator_version_rc={ver_rc})",
    }

    avd_vis = diag.get("avd_visibility") or {}
    listed = avd_vis.get("emulator_list_avds") or []
    avd_ok = bool(
        avd_vis.get("avd_home")
        and avd_vis.get("ini_exists")
        and avd_vis.get("avd_dir_exists")
        and config.avd_name in listed
    )
    checks["avd_visibility"] = {
        "ok": avd_ok,
        "avd_home": avd_vis.get("avd_home"),
        "ini_exists": avd_vis.get("ini_exists"),
        "avd_dir_exists": avd_vis.get("avd_dir_exists"),
        "listed_avds": listed,
        "detail": f"AVD '{config.avd_name}' visible in {avd_vis.get('avd_home')}"
        if avd_ok
        else f"AVD '{config.avd_name}' not ready/visible (avd_vis={avd_vis})",
    }

    sys_img = diag.get("system_image") or {}
    img_ok = bool(sys_img.get("source_properties"))
    checks["system_image"] = {
        "ok": img_ok,
        "configured": config.system_image,
        "detail": "System image source.properties verified"
        if img_ok
        else f"System image missing or unreadable: {config.system_image}",
    }

    kvm = diag.get("kvm") or {}
    accel = diag.get("accel_check") or {}
    accel_out = (accel.get("output") or "").lower()
    accel_text_ok = ("kvm" in accel_out) and ("not" not in accel_out) and ("unavailable" not in accel_out)
    kvm_ok = bool(
        kvm.get("exists")
        and kvm.get("readable")
        and kvm.get("writable")
        and accel.get("returncode") == 0
        and accel_text_ok
    )
    checks["kvm"] = {
        "ok": kvm_ok,
        "detail": "KVM device R/W and -accel-check succeeded"
        if kvm_ok
        else f"KVM/accel preflight failed (kvm={kvm}, accel_rc={accel.get('returncode')})",
    }

    mem = diag.get("memory") or {}
    mem_avail = mem.get("MemAvailable_kB") if mem.get("MemAvailable_kB") is not None else mem.get("MemTotal_kB")
    disk = diag.get("disk") or {}
    tmp_free = (disk.get("/tmp") or {}).get("free_bytes")
    sdk_free = (disk.get(str(sdk)) if sdk else None) or {}
    sdk_free_bytes = sdk_free.get("free_bytes", tmp_free)
    mem_ok = mem_avail is not None and mem_avail >= config.min_free_mem_kb
    disk_ok = tmp_free is not None and tmp_free >= config.min_free_disk_bytes and (
        sdk_free_bytes is not None and sdk_free_bytes >= config.min_free_disk_bytes
    )
    checks["resources"] = {
        "ok": mem_ok and disk_ok,
        "mem_available_kb": mem_avail,
        "tmp_free_bytes": tmp_free,
        "sdk_free_bytes": sdk_free_bytes,
        "detail": "Memory and disk thresholds satisfied"
        if (mem_ok and disk_ok)
        else f"Insufficient host resources (mem_avail_kb={mem_avail}, tmp_free={tmp_free}, sdk_free={sdk_free_bytes})",
    }

    try:
        adb_out = glob_adb("devices").decode(errors="replace").strip()
        checks["adb_server"] = {"ok": True, "detail": adb_out.splitlines()[0] if adb_out else "adb devices ok"}
    except Exception as exc:
        checks["adb_server"] = {"ok": False, "detail": f"ADB readiness check failed: {type(exc).__name__}: {exc}"}

    failed = [name for name, item in checks.items() if not item["ok"]]
    return {"passed": not failed, "failed_checks": failed, "checks": checks}


def poll_for_boot(
    config: ProofConfig,
    adb_device_fn,
    adb_global_fn,
    inspect_fn=inspect_process,
    exit_code_fn=read_exit_code,
    sleep_fn=time.sleep,
    monotonic_fn=time.monotonic,
) -> dict:
    """Wait up to config.boot_timeout_seconds for emulator boot, classifying failures cleanly."""
    deadline = monotonic_fn() + config.boot_timeout_seconds
    saw_device_online = False
    last_device_state = "unknown"
    last_adb_devices = None
    last_boot_prop: dict | None = None

    def check_alive():
        proc = inspect_fn(config.emulator_pid, config.proc_root)
        if proc["state"] in ("zombie", "missing"):
            exit_code = exit_code_fn(config.emulator_exit_path)
            raise ProofError(
                "emulator_process_crashed",
                f"Emulator process {proc['pid']} entered state '{proc['state']}' (exit_code={exit_code})",
            )
        return proc

    def query_devices():
        nonlocal last_adb_devices, last_device_state
        try:
            raw = adb_global_fn("devices", "-l").decode(errors="replace").strip()
            last_adb_devices = raw
            last_device_state = parse_adb_devices(raw, config.serial)
        except (subprocess.SubprocessError, OSError) as exc:
            last_adb_devices = f"error: {exc}"
            last_device_state = "adb_error"

    while monotonic_fn() < deadline:
        check_alive()
        try:
            prop_raw = adb_device_fn("shell", "getprop", "sys.boot_completed")
            value = prop_raw.decode(errors="replace").strip()
            last_boot_prop = {"ok": True, "value": value}
            saw_device_online = True
            last_device_state = "device"
            if value == "1":
                return {
                    "booted": True,
                    "device_state": last_device_state,
                    "last_boot_prop": last_boot_prop,
                }
        except (subprocess.SubprocessError, OSError) as exc:
            last_boot_prop = {"ok": False, "error": str(exc)}
            query_devices()
        sleep_fn(config.poll_interval_seconds)

    check_alive()
    query_devices()
    if saw_device_online or last_device_state == "device":
        raise ProofError(
            "boot_timeout",
            f"Emulator boot timed out after {config.boot_timeout_seconds:.0f}s "
            f"(device_state={last_device_state}, last_boot_prop={last_boot_prop})",
        )
    raise ProofError(
        "adb_failure",
        f"ADB could not reach {config.serial} within {config.boot_timeout_seconds:.0f}s "
        f"(device_state={last_device_state}, adb_devices={last_adb_devices})",
    )


def _priority_sort_key(path: Path) -> tuple[int, str]:
    try:
        return (PRIORITY_ORDER.index(path.name), path.name)
    except ValueError:
        return (len(PRIORITY_ORDER), path.name)


def emit_log_evidence(
    out_dir: Path,
    max_bytes: int = DEFAULT_TRANSPORT_MAX_BYTES,
    allow_screenshots: bool = False,
    screenshot_max_bytes: int = DEFAULT_SCREENSHOT_MAX_BYTES,
    stream=None,
) -> list[dict]:
    """Emit diagnostics first, and bounded allowlisted fixture screenshots last if authorized."""
    target = stream if stream is not None else sys.stdout
    emitted: list[dict] = []
    if not out_dir.is_dir():
        return emitted

    non_png = [p for p in out_dir.iterdir() if p.is_file() and p.suffix.lower() != ".png"]
    ordered_paths = sorted(non_png, key=_priority_sort_key)

    if allow_screenshots:
        for ss_name in SCREENSHOT_ALLOWLIST:
            ss_path = out_dir / ss_name
            if ss_path.is_file():
                ordered_paths.append(ss_path)

    for path in ordered_paths:
        is_ss = path.suffix.lower() == ".png"
        limit = screenshot_max_bytes if is_ss else max_bytes
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if len(raw) > limit:
            print(
                f"DROIDLAB_FILE_SKIPPED {path.name} size={len(raw)} sha256={digest} limit={limit}",
                file=target,
                flush=True,
            )
            emitted.append({"file": path.name, "status": "skipped_oversized", "size_bytes": len(raw), "sha256": digest})
            continue
        encoded = base64.b64encode(raw).decode("ascii")
        print(f"DROIDLAB_FILE {path.name} {digest}", file=target, flush=True)
        for offset in range(0, len(encoded), 3000):
            print(f"DROIDLAB_DATA {encoded[offset:offset + 3000]}", file=target, flush=True)
        print("DROIDLAB_END", file=target, flush=True)
        emitted.append({"file": path.name, "status": "emitted", "size_bytes": len(raw), "sha256": digest})
    return emitted


def extract_and_validate_log_evidence(log_text: str, dest_dir: Path) -> dict:
    """Decode DROIDLAB_FILE payloads from workflow logs, verify SHA-256, and validate PNGs."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    decoded_files: dict[str, dict] = {}
    skipped_files: list[str] = []
    name: str | None = None
    expected_sha: str | None = None
    chunks: list[str] = []

    for line in log_text.splitlines():
        if "DROIDLAB_FILE_SKIPPED " in line:
            skipped_files.append(line.split("DROIDLAB_FILE_SKIPPED ", 1)[1].strip())
        elif "DROIDLAB_FILE " in line:
            part = line.split("DROIDLAB_FILE ", 1)[1].strip()
            name, expected_sha = part.split(" ", 1)
            chunks = []
        elif "DROIDLAB_DATA " in line:
            chunks.append(line.split("DROIDLAB_DATA ", 1)[1].strip())
        elif line.rstrip().endswith("DROIDLAB_END") and name is not None:
            raw = base64.b64decode("".join(chunks))
            actual_sha = hashlib.sha256(raw).hexdigest()
            if actual_sha != expected_sha:
                raise ValueError(f"SHA-256 mismatch for {name}: got {actual_sha}, expected {expected_sha}")
            target = dest_dir / Path(name).name
            target.write_bytes(raw)
            entry: dict = {"path": str(target), "size_bytes": len(raw), "sha256": actual_sha}
            if target.suffix.lower() == ".png":
                entry["png"] = decode_and_validate_png(raw)
            decoded_files[Path(name).name] = entry
            name = None

    comparison = None
    if "before.png" in decoded_files and "after.png" in decoded_files:
        b = decoded_files["before.png"]
        a = decoded_files["after.png"]
        comparison = {
            "before_sha256": b["sha256"],
            "after_sha256": a["sha256"],
            "hashes_differ": b["sha256"] != a["sha256"],
            "dimensions_match": (
                b["png"]["width"] == a["png"]["width"] and b["png"]["height"] == a["png"]["height"]
            ),
        }

    return {
        "files": decoded_files,
        "skipped": skipped_files,
        "screenshot_comparison": comparison,
    }


def _collect_adb_diagnostics(config: ProofConfig, adb_device_fn, adb_global_fn) -> dict:
    """Capture ADB device listing and boot properties without raising."""
    result: dict = {}
    try:
        raw_devices = adb_global_fn("devices", "-l").decode(errors="replace").strip()
        result["devices_output"] = raw_devices
        result["device_state"] = parse_adb_devices(raw_devices, config.serial)
    except Exception as exc:
        result["devices_error"] = f"{type(exc).__name__}: {exc}"
        result["device_state"] = "adb_error"

    props: dict = {}
    for prop in ("sys.boot_completed", "dev.bootcomplete", "init.svc.bootanim"):
        try:
            props[prop] = adb_device_fn("shell", "getprop", prop).decode(errors="replace").strip()
        except Exception as exc:
            props[prop] = f"error: {exc}"
    result["boot_properties"] = props
    return result


def _base_report(config: ProofConfig) -> dict:
    limitations = ["Automated CI only"]
    if config.allow_screenshot_transport:
        limitations.append(
            f"Temporary synthetic-fixture Base64 screenshot log transport (max {config.screenshot_max_bytes} bytes per image)"
        )
    else:
        limitations.append("Screenshots omitted from public workflow logs")
    return {
        "schema_version": 1,
        "execution_id": config.execution_id,
        "project_id": config.project_id,
        "source_revision": config.source_revision,
        "backend": "github-actions",
        "device": {"serial": config.serial, "api": 35},
        "boot_timeout_seconds": config.boot_timeout_seconds,
        "events": [],
        "status": "running",
        "limitations": limitations,
        "diagnostic_errors": {},
    }


def _host_summary(host_diag: dict) -> dict:
    return {
        "android_env": host_diag.get("android_env"),
        "emulator_version": host_diag.get("emulator_version"),
        "qemu_dependencies": host_diag.get("qemu_dependencies"),
        "avd_visibility": host_diag.get("avd_visibility"),
        "emulator_args": host_diag.get("emulator_args"),
        "accel_check": host_diag.get("accel_check"),
        "kvm": host_diag.get("kvm"),
        "probe_errors": host_diag.get("errors"),
    }


def run_preflight_mode(
    config: ProofConfig,
    adb_global_fn=None,
    run_cmd=_default_run_cmd,
    which_fn=shutil.which,
    monotonic_fn=time.monotonic,
    stream=None,
) -> tuple[int, dict]:
    """Execute preflight checks before launching the emulator; emit diagnostics on failure."""
    start = monotonic_fn()
    config.out_dir.mkdir(parents=True, exist_ok=True)
    host_diag = collect_host_diagnostics(config, run_cmd=run_cmd)
    config.out_dir.joinpath("host_diagnostics.json").write_text(json.dumps(host_diag, indent=2), encoding="utf-8")
    preflight = run_preflight(
        config,
        host_diag=host_diag,
        adb_global_fn=adb_global_fn,
        run_cmd=run_cmd,
        which_fn=which_fn,
    )
    preflight_json = json.dumps(preflight, indent=2)
    config.out_dir.joinpath("preflight.json").write_text(preflight_json, encoding="utf-8")
    if config.preflight_path.parent.is_dir():
        config.preflight_path.write_text(preflight_json, encoding="utf-8")

    if preflight["passed"]:
        return 0, preflight

    report = _base_report(config)
    report["status"] = "failed"
    report["preflight"] = preflight
    report["host_diagnostics_summary"] = _host_summary(host_diag)
    report["failure"] = {
        "category": "preflight_failed",
        "type": "ProofError",
        "message": f"Preflight checks failed: {', '.join(preflight['failed_checks'])}",
    }
    report["duration_seconds"] = monotonic_fn() - start
    config.out_dir.joinpath("report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    emit_log_evidence(config.out_dir, max_bytes=config.transport_max_bytes, allow_screenshots=False, stream=stream)
    return 1, report


def run_proof(
    config: ProofConfig,
    adb_device_fn=None,
    adb_global_fn=None,
    run_cmd=_default_run_cmd,
    inspect_fn=inspect_process,
    exit_code_fn=read_exit_code,
    sleep_fn=time.sleep,
    monotonic_fn=time.monotonic,
    stream=None,
) -> tuple[int, dict]:
    """Execute the proof journey and guarantee bounded diagnostic reporting."""
    start = monotonic_fn()
    config.out_dir.mkdir(parents=True, exist_ok=True)
    dev_adb = adb_device_fn or (lambda *a: _default_adb(config.serial, config.adb_timeout_seconds, *a))
    glob_adb = adb_global_fn or (lambda *a: _default_adb_global(config.adb_timeout_seconds, *a))

    report = _base_report(config)
    events: list[dict] = report["events"]
    diagnostic_errors: dict[str, str] = report["diagnostic_errors"]

    def hierarchy() -> bytes:
        dev_adb("shell", "uiautomator", "dump", "/sdcard/window.xml")
        return dev_adb("exec-out", "cat", "/sdcard/window.xml")

    def tap_selector(selectors, timeout_seconds: float = 20.0) -> None:
        try:
            node, _ = wait_for_node(
                hierarchy,
                selectors,
                timeout_seconds=timeout_seconds,
                poll_interval_seconds=min(1.0, config.poll_interval_seconds),
                sleep_fn=sleep_fn,
                monotonic_fn=monotonic_fn,
            )
            x, y = node.center()
        except UISelectorError as exc:
            raise ProofError("application_failure", str(exc)) from exc
        dev_adb("shell", "input", "tap", str(x), str(y))

    def assertion(text: str, timeout_seconds: float = 20.0) -> bytes:
        try:
            _, xml_bytes = wait_for_node(
                hierarchy,
                Selector(text=text, enabled=True),
                timeout_seconds=timeout_seconds,
                poll_interval_seconds=min(1.0, config.poll_interval_seconds),
                sleep_fn=sleep_fn,
                monotonic_fn=monotonic_fn,
            )
        except UISelectorError as exc:
            raise ProofError("application_failure", f"UI assertion failed for '{text}': {exc}") from exc
        events.append({"assertion": text, "passed": True})
        return xml_bytes

    exit_status = 0
    try:
        report["boot"] = poll_for_boot(
            config,
            adb_device_fn=dev_adb,
            adb_global_fn=glob_adb,
            inspect_fn=inspect_fn,
            exit_code_fn=exit_code_fn,
            sleep_fn=sleep_fn,
            monotonic_fn=monotonic_fn,
        )
        try:
            dev_adb("shell", "input", "keyevent", "82")
            install_out = dev_adb("install", str(config.apk_path)).decode(errors="replace")
            report["install"] = install_out
            if "Failure" in install_out:
                raise ProofError("application_failure", f"APK install failed: {install_out.strip()}")
            resolved = dev_adb(
                "shell", "cmd", "package", "resolve-activity", "--brief", config.package
            ).decode(errors="replace").strip().splitlines()
            if not resolved:
                raise ProofError("application_failure", f"Unable to resolve launcher activity for {config.package}")
            activity = resolved[-1]
            report["launch"] = dev_adb("shell", "am", "start", "-W", "-n", activity).decode(errors="replace")
            report["pid"] = dev_adb("shell", "pidof", config.package).decode(errors="replace").strip()
            if not report["pid"]:
                raise ProofError("application_failure", "App process absent")

            config.out_dir.joinpath("before.xml").write_bytes(assertion("DroidLab welcome"))
            config.out_dir.joinpath("before.png").write_bytes(dev_adb("exec-out", "screencap", "-p"))

            tap_selector((
                Selector(resource_id=f"{config.package}:id/name", class_name="android.widget.EditText", enabled=True, clickable=True),
                Selector(content_desc="Name", class_name="android.widget.EditText", enabled=True, clickable=True),
            ))
            dev_adb("shell", "input", "text", "Ada")
            kb_result = dismiss_keyboard_if_visible(dev_adb, config.package)
            report["keyboard"] = kb_result
            if kb_result.get("foreground_ok") is not True:
                raise ProofError("application_failure", f"Application foreground verification failed after keyboard handling: {kb_result}")

            tap_selector((
                Selector(resource_id=f"{config.package}:id/continue", class_name="android.widget.Button", enabled=True, clickable=True),
                Selector(text="Continue", class_name="android.widget.Button", enabled=True, clickable=True, ignore_case=True),
            ))
            assertion("Hello Ada")

            tap_selector((
                Selector(resource_id=f"{config.package}:id/confirm", class_name="android.widget.Button", enabled=True, clickable=True),
                Selector(text="Confirm", class_name="android.widget.Button", enabled=True, clickable=True, ignore_case=True),
            ))
            config.out_dir.joinpath("after.xml").write_bytes(assertion("Journey complete"))
            config.out_dir.joinpath("after.png").write_bytes(dev_adb("exec-out", "screencap", "-p"))
            report["status"] = "passed"
        except ProofError:
            raise
        except (subprocess.SubprocessError, OSError) as exc:
            proc_now = inspect_fn(config.emulator_pid, config.proc_root)
            if proc_now["state"] in ("zombie", "missing"):
                code = exit_code_fn(config.emulator_exit_path, wait_seconds=0.1)
                raise ProofError(
                    "emulator_process_crashed",
                    f"Emulator died during app journey (state={proc_now['state']}, exit_code={code}): {exc}",
                ) from exc
            raise ProofError("adb_failure", f"ADB failed during app journey: {exc}") from exc
    except ProofError as exc:
        exit_status = 1
        report["status"] = "failed"
        report["failure"] = {"category": exc.category, "type": type(exc).__name__, "message": str(exc)}
    except Exception as exc:
        exit_status = 1
        report["status"] = "failed"
        report["failure"] = {"category": "unexpected_error", "type": type(exc).__name__, "message": str(exc)}
    finally:
        # Collect each diagnostic independently before process cleanup occurs.
        try:
            proc_info = inspect_fn(config.emulator_pid, config.proc_root)
            wait_s = 0.5 if proc_info["state"] in ("zombie", "missing") else 0.0
            proc_info["exit_code"] = exit_code_fn(config.emulator_exit_path, wait_seconds=wait_s)
            report["emulator_process"] = proc_info
        except Exception as exc:
            diagnostic_errors["emulator_process"] = f"{type(exc).__name__}: {exc}"

        try:
            report["adb_diagnostics"] = _collect_adb_diagnostics(config, dev_adb, glob_adb)
        except Exception as exc:
            diagnostic_errors["adb_diagnostics"] = f"{type(exc).__name__}: {exc}"

        try:
            fg_ok, fg_diag = verify_foreground_package(dev_adb, config.package)
            report["foreground_check"] = {"foreground_ok": fg_ok, **fg_diag}
        except Exception as exc:
            diagnostic_errors["foreground_check"] = f"{type(exc).__name__}: {exc}"

        try:
            host_diag = collect_host_diagnostics(config, run_cmd=run_cmd)
            config.out_dir.joinpath("host_diagnostics.json").write_text(json.dumps(host_diag, indent=2), encoding="utf-8")
            report["host_diagnostics_summary"] = _host_summary(host_diag)
        except Exception as exc:
            diagnostic_errors["host_diagnostics"] = f"{type(exc).__name__}: {exc}"

        try:
            if config.preflight_path.is_file():
                preflight_data = json.loads(config.preflight_path.read_text(encoding="utf-8"))
                report["preflight"] = preflight_data
                config.out_dir.joinpath("preflight.json").write_text(json.dumps(preflight_data, indent=2), encoding="utf-8")
        except Exception as exc:
            diagnostic_errors["preflight"] = f"{type(exc).__name__}: {exc}"

        try:
            if config.emulator_log_path.is_file():
                bounded = read_bounded_log(config.emulator_log_path, max_bytes=config.emulator_log_max_bytes)
                config.out_dir.joinpath("emulator.txt").write_bytes(bounded)
            else:
                diagnostic_errors["emulator_log"] = f"missing: {config.emulator_log_path}"
        except Exception as exc:
            diagnostic_errors["emulator_log"] = f"{type(exc).__name__}: {exc}"

        try:
            logcat_bytes = dev_adb("logcat", "-v", "time", "-d", "-t", "150")[: config.logcat_max_bytes]
            config.out_dir.joinpath("logcat.txt").write_bytes(logcat_bytes)
        except Exception as exc:
            diagnostic_errors["logcat"] = f"{type(exc).__name__}: {exc}"

        try:
            screenshots = {}
            for png_path in sorted(config.out_dir.glob("*.png")):
                screenshots[png_path.name] = png_metadata(
                    png_path,
                    max_transport_bytes=config.screenshot_max_bytes,
                    allow_transport=config.allow_screenshot_transport,
                )
            report["screenshots"] = screenshots
            if "before.png" in screenshots and "after.png" in screenshots:
                b_info = screenshots["before.png"]
                a_info = screenshots["after.png"]
                report["screenshot_comparison"] = {
                    "before_sha256": b_info["sha256"],
                    "after_sha256": a_info["sha256"],
                    "hashes_differ": b_info["sha256"] != a_info["sha256"],
                    "dimensions_match": (
                        b_info.get("width") == a_info.get("width")
                        and b_info.get("height") == a_info.get("height")
                    ),
                    "before_valid_png": b_info.get("valid_png"),
                    "after_valid_png": a_info.get("valid_png"),
                }
        except Exception as exc:
            diagnostic_errors["screenshots"] = f"{type(exc).__name__}: {exc}"

        report["duration_seconds"] = monotonic_fn() - start
        try:
            config.out_dir.joinpath("report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        except Exception as exc:
            diagnostic_errors["report_write"] = f"{type(exc).__name__}: {exc}"

        try:
            emit_log_evidence(
                config.out_dir,
                max_bytes=config.transport_max_bytes,
                allow_screenshots=config.allow_screenshot_transport,
                screenshot_max_bytes=config.screenshot_max_bytes,
                stream=stream,
            )
        except Exception as exc:
            print(f"DROIDLAB_TRANSPORT_ERROR {type(exc).__name__}: {exc}", file=stream or sys.stdout, flush=True)

    return exit_status, report


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for CI execution."""
    parser = argparse.ArgumentParser(description="DroidLab Android proof journey runner")
    parser.add_argument("--preflight-only", action="store_true", help="Validate environment before launching emulator")
    args = parser.parse_args(argv)
    config = ProofConfig.from_env()
    if args.preflight_only:
        status, result = run_preflight_mode(config)
        if status != 0:
            failure = result.get("failure") or {}
            print(f"Preflight failed: {failure.get('message', 'unknown preflight failure')}", file=sys.stderr)
        else:
            print("Preflight passed: all emulator readiness checks succeeded", flush=True)
        return status

    status, report = run_proof(config)
    if status != 0:
        failure = report.get("failure") or {}
        print(
            f"{failure.get('type', 'ProofError')} [{failure.get('category', 'unknown')}]: "
            f"{failure.get('message', 'proof failed')}",
            file=sys.stderr,
        )
    return status


if __name__ == "__main__":
    raise SystemExit(main())
