"""Local Android SDK discovery and read-only inspection of compiled APKs."""
import hashlib
import os
from pathlib import Path
import re
import selectors
import shutil
import stat
import subprocess
import tempfile
import time

from .errors import LabError


_MAX_APK = 512 * 1024 * 1024
_MAX_OUTPUT = 2 * 1024 * 1024


def _versions(directory, pattern):
    if not directory.is_dir():
        return []
    entries = []
    for path in directory.iterdir():
        match = re.fullmatch(pattern, path.name)
        if match and path.is_dir():
            entries.append((tuple(map(int, match[1].split("."))), path))
    return [path for _, path in sorted(entries, reverse=True)]


def _tool(name, candidates):
    for path in candidates:
        if path.is_file() and os.access(path, os.X_OK):
            return str(path.absolute())
    return shutil.which(name)


def doctor() -> dict:
    """Report local executable and platform availability without starting services."""
    root = Path(os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT")
                or Path.home() / "Android/Sdk").expanduser()
    try:
        builds = _versions(root / "build-tools", r"(\d+(?:\.\d+)*)")
        platforms = _versions(root / "platforms", r"android-(\d+)")
        jar = next((str(p / "android.jar") for p in platforms
                    if (p / "android.jar").is_file() and os.access(p / "android.jar", os.R_OK)), None)
        tools = {
            "git": shutil.which("git"),
            "emulator": _tool("emulator", [root / "emulator/emulator"]),
            "scrcpy": shutil.which("scrcpy"),
            "aapt2": _tool("aapt2", (p / "aapt2" for p in builds)),
            "adb": _tool("adb", [root / "platform-tools/adb"]),
            "sdkmanager": _tool("sdkmanager", [root / "cmdline-tools/latest/bin/sdkmanager"]),
            "java": _tool("java", [Path(os.environ["JAVA_HOME"]) / "bin/java"]
                          if os.environ.get("JAVA_HOME") else []),
        }
    except OSError as exc:
        raise LabError("sdk_unreadable", "Check read permissions on the Android SDK.") from exc
    missing = [key for key, value in {**tools, "android.jar": jar}.items() if not value]
    return dict(schema_version=1, status="partial" if missing else "ok",
                kvm_access=os.access("/dev/kvm", os.R_OK | os.W_OK),
                sdk_root=str(root), android_jar=jar, tools=tools, missing=missing,
                capabilities=dict(inspect_apk=bool(tools["aapt2"]),
                                  generate_fixture=bool(tools["aapt2"] and jar)))


def _badging(tool, apk):
    deadline = time.monotonic() + 20
    output = bytearray()
    try:
        proc = subprocess.Popen([tool, "dump", "badging", apk], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError as exc:
        raise LabError("sdk_tool_failed", "Could not start aapt2. Check SDK Build Tools.") from exc
    with proc, proc.stdout, selectors.DefaultSelector() as selector:
        selector.register(proc.stdout, selectors.EVENT_READ)
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not selector.select(remaining):
                    raise LabError("inspection_timeout", "aapt2 exceeded the inspection deadline.")
                chunk = os.read(proc.stdout.fileno(), 65536)
                if not chunk:
                    break
                output.extend(chunk)
                if len(output) > _MAX_OUTPUT:
                    raise LabError("inspection_limit", "APK badging exceeds the output limit.")
            if proc.wait(timeout=max(0, deadline - time.monotonic())):
                raise LabError("invalid_apk", "aapt2 could not read the compiled APK manifest.")
        except subprocess.TimeoutExpired as exc:
            raise LabError("inspection_timeout", "aapt2 exceeded the inspection deadline.") from exc
        finally:
            if proc.poll() is None:
                proc.kill()
    return output.decode("utf-8", errors="replace")


def inspect_apk(path: Path) -> dict:
    """Hash and inspect the same bounded private copy, including for direct API calls."""
    if not path.is_file():
        raise LabError("missing_source", "Select a readable regular APK file.")
    tool = doctor()["tools"]["aapt2"]
    if not tool:
        raise LabError("missing_sdk_tool", "Install Android SDK Build Tools or add aapt2 to PATH.")
    digest = hashlib.sha256()
    size = 0
    try:
        with tempfile.TemporaryDirectory() as tmp:
            apk = Path(tmp) / "input.apk"
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK), "rb") as src, apk.open("wb") as dst:
                info = os.fstat(src.fileno())
                if not stat.S_ISREG(info.st_mode):
                    raise LabError("missing_source", "Select a regular APK file.")
                if info.st_size > _MAX_APK:
                    raise LabError("inspection_limit", "APK exceeds the 512 MiB inspection limit.")
                while chunk := src.read(1024 * 1024):
                    size += len(chunk)
                    if size > _MAX_APK:
                        raise LabError("inspection_limit", "APK exceeds the 512 MiB inspection limit.")
                    digest.update(chunk)
                    dst.write(chunk)
            output = _badging(tool, apk)
    except OSError as exc:
        raise LabError("apk_io_error", "Check APK readability and temporary disk space.") from exc

    fields = dict(package=None, version_code=None, version_name=None, min_sdk=None,
                  target_sdk=None, launch_activity=None)
    evidence = []
    permissions = set()
    for line in output.splitlines():
        kind, _, value = line.partition(":")
        if kind == "package":
            attrs = dict(re.findall(r"(\w+)='([^']*)'", value))
            fields.update(package=attrs.get("name"), version_code=attrs.get("versionCode"),
                          version_name=attrs.get("versionName"))
        elif kind in {"sdkVersion", "minSdkVersion", "targetSdkVersion"}:
            fields["target_sdk" if kind == "targetSdkVersion" else "min_sdk"] = value.strip().strip("'")
        elif kind in {"launchable-activity", "uses-permission", "uses-permission-sdk-23"}:
            match = re.match(r"\s*name='([^']+)'", value)
            if match:
                if kind == "launchable-activity":
                    fields["launch_activity"] = match[1]
                else:
                    permissions.add(match[1])
        else:
            continue
        evidence.append(line)
    if not fields["package"]:
        raise LabError("invalid_apk", "No package name in aapt2 manifest badging.")
    return dict(schema_version=1, status="ok", sha256=digest.hexdigest(), size_bytes=size,
                **fields, permissions=sorted(permissions), evidence=evidence)
