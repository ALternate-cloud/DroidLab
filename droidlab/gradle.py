"""Native Android Gradle discovery, wrapper validation, build planning, and APK discovery."""
from pathlib import Path
import re
import time
import zipfile

from .android import inspect_apk
from .errors import LabError
from .native import inspect_native
from .proc import run_bounded_command

_MAX_BUILD_LOG_BYTES = 1024 * 1024
_DIST_URL_RE = re.compile(r"^\s*distributionUrl\s*=\s*(.+)$", re.M)
_DIST_SHA_RE = re.compile(r"^\s*distributionSha256Sum\s*=\s*([0-9a-fA-F]{64})\s*$", re.M)


def _extract_named_blocks(script_text: str, section_name: str) -> list[str]:
    """Statically extract block names inside buildTypes { ... } or productFlavors { ... }."""
    marker = re.search(rf"\b{re.escape(section_name)}\s*\{{", script_text)
    if not marker:
        return []
    pos = marker.end()
    depth = 1
    body_start = pos
    while pos < len(script_text) and depth > 0:
        ch = script_text[pos]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        pos += 1
    body = script_text[body_start:pos - 1]
    names: list[str] = []
    sub_depth = 0
    for line in body.splitlines():
        if sub_depth == 0:
            match = re.match(r"^\s*(?:create\(\s*[\"']([^\"']+)[\"']\s*\)|([A-Za-z_]\w*))\s*\{", line)
            if match:
                names.append(match.group(1) or match.group(2))
        sub_depth += line.count("{") - line.count("}")
    return names


def validate_gradle_wrapper(root: Path) -> dict:
    """Validate that gradlew, gradle-wrapper.jar, and gradle-wrapper.properties are genuine and complete."""
    gradlew = root / "gradlew"
    wrapper_jar = root / "gradle" / "wrapper" / "gradle-wrapper.jar"
    wrapper_props = root / "gradle" / "wrapper" / "gradle-wrapper.properties"

    for path in (gradlew, wrapper_jar, wrapper_props):
        if path.is_symlink():
            raise LabError("unsafe_source", f"Symlinked Gradle wrapper file not allowed: {path.name}")

    if not gradlew.is_file():
        raise LabError("missing_wrapper", "Gradle project requires a gradlew wrapper script.")
    if not (gradlew.stat().st_mode & 0o111):
        raise LabError("invalid_wrapper", "gradlew must have executable permissions.")
    script_text = gradlew.read_text(encoding="utf-8", errors="replace")
    if "GradleWrapperMain" not in script_text or "gradle-wrapper.jar" not in script_text:
        raise LabError("invalid_wrapper", "gradlew appears to be a placeholder or incomplete wrapper script.")

    if not wrapper_jar.is_file() or wrapper_jar.stat().st_size == 0:
        raise LabError("invalid_wrapper", "Missing or empty gradle/wrapper/gradle-wrapper.jar.")
    try:
        with zipfile.ZipFile(wrapper_jar, "r") as zf:
            if "org/gradle/wrapper/GradleWrapperMain.class" not in zf.namelist():
                raise LabError("invalid_wrapper", "gradle-wrapper.jar lacks GradleWrapperMain.")
    except zipfile.BadZipFile as exc:
        raise LabError("invalid_wrapper", "gradle/wrapper/gradle-wrapper.jar is not a valid JAR archive.") from exc

    if not wrapper_props.is_file():
        raise LabError("invalid_wrapper", "Missing gradle/wrapper/gradle-wrapper.properties.")
    props_text = wrapper_props.read_text(encoding="utf-8", errors="replace")
    url_match = _DIST_URL_RE.search(props_text)
    if not url_match or not url_match.group(1).strip():
        raise LabError("invalid_wrapper", "gradle-wrapper.properties lacks a valid distributionUrl.")
    distribution_url = url_match.group(1).strip().replace("\\:", ":")
    sha_match = _DIST_SHA_RE.search(props_text)
    if not sha_match:
        raise LabError("invalid_wrapper", "gradle-wrapper.properties lacks a pinned 64-hex distributionSha256Sum.")

    return {
        "valid": True,
        "distribution_url": distribution_url,
        "distribution_sha256": sha_match.group(1).lower(),
    }


def discover_gradle_project(source_dir: Path) -> dict:
    """Statically inspect a Gradle Android project without executing Gradle build logic."""
    root = source_dir.resolve()
    if not root.is_dir():
        raise LabError("missing_source", f"Gradle project directory missing: {root}")
    native_meta = inspect_native(root)
    wrapper_info = None
    wrapper_error = None
    try:
        wrapper_info = validate_gradle_wrapper(root)
    except LabError as exc:
        wrapper_error = exc.message

    modules_info: list[dict] = []
    for mod in native_meta["modules"]:
        mod_dir = root if mod["module"] == ":" else root / mod["module"].lstrip(":").replace(":", "/")
        script_path = mod_dir / "build.gradle.kts"
        if not script_path.is_file():
            script_path = mod_dir / "build.gradle"
        build_types = ["debug", "release"]
        flavors: list[str] = []
        if script_path.is_file() and not script_path.is_symlink():
            script_text = script_path.read_text(encoding="utf-8", errors="replace")
            for bt in _extract_named_blocks(script_text, "buildTypes"):
                if bt not in build_types:
                    build_types.append(bt)
            flavors = _extract_named_blocks(script_text, "productFlavors")
        variants = (
            [f"{fl}{bt.capitalize()}" for fl in flavors for bt in build_types]
            if flavors
            else list(build_types)
        )
        modules_info.append({
            "module": mod["module"],
            "relative_dir": "." if mod["module"] == ":" else str(mod_dir.relative_to(root)),
            "package": mod["package"]["value"],
            "compile_sdk": mod["compile_sdk"]["value"],
            "min_sdk": mod["min_sdk"]["value"],
            "target_sdk": mod["target_sdk"]["value"],
            "launch_activity": mod["launch_activity"]["value"],
            "variants": variants,
        })

    return {
        "schema_version": 1,
        "root": str(root),
        "wrapper_valid": wrapper_info is not None,
        "wrapper_error": wrapper_error,
        "distribution_url": wrapper_info["distribution_url"] if wrapper_info else None,
        "distribution_sha256": wrapper_info["distribution_sha256"] if wrapper_info else None,
        "jdk_major": 17,
        "modules": modules_info,
    }


def build_gradle_plan(source_dir: Path, module: str | None = None, variant: str = "debug") -> dict:
    """Resolve module, variant, Gradle assemble task, and wrapper integrity statically."""
    root = source_dir.resolve()
    validate_gradle_wrapper(root)
    info = discover_gradle_project(root)
    modules = info["modules"]
    if not modules:
        raise LabError("invalid_project", "No Android application module detected.")

    if module:
        selected = next((m for m in modules if m["module"] == module), None)
        if not selected:
            raise LabError("unknown_module", f"Module '{module}' not found in project.")
    elif len(modules) > 1:
        raise LabError(
            "ambiguous_module",
            f"Multiple Android application modules found ({[m['module'] for m in modules]}); specify --module explicitly.",
        )
    else:
        selected = modules[0]

    chosen_variant = variant or "debug"
    if chosen_variant not in selected["variants"]:
        raise LabError(
            "invalid_variant",
            f"Variant '{chosen_variant}' not available in {selected['module']}: {selected['variants']}",
        )

    mod_dir = root if selected["relative_dir"] == "." else (root / selected["relative_dir"])
    manifest_file = mod_dir / "src" / "main" / "AndroidManifest.xml"
    java_dir = mod_dir / "src" / "main" / "java"
    has_source = java_dir.is_dir() and any(
        p.is_file() and p.suffix in {".java", ".kt"} for p in java_dir.rglob("*")
    )
    if not manifest_file.is_file() or not has_source:
        raise LabError(
            "invalid_project",
            f"Module '{selected['module']}' lacks complete AndroidManifest.xml and Java/Kotlin source files.",
        )

    cap_variant = chosen_variant[0].upper() + chosen_variant[1:]
    prefix = "" if selected["module"] == ":" else selected["module"]
    task = f"{prefix}:assemble{cap_variant}"
    return {
        "schema_version": 1,
        "module": selected["module"],
        "relative_dir": selected["relative_dir"],
        "variant": chosen_variant,
        "task": task,
        "command": ["./gradlew", "--no-daemon", task],
        "jdk_major": info["jdk_major"],
        "compile_sdk": selected["compile_sdk"],
        "expected_package": selected["package"],
        "expected_launch_activity": selected["launch_activity"],
    }


def discover_built_apks(
    source_dir: Path,
    module_rel_dir: str = ".",
    variant: str = "debug",
    min_mtime_ns: int | None = None,
) -> list[dict]:
    """Locate fresh built APK outputs under build/outputs/apk/<variant> with SHA-256."""
    root = source_dir.resolve()
    mod_dir = root if module_rel_dir == "." else (root / module_rel_dir)
    apk_base = mod_dir / "build" / "outputs" / "apk"
    if not apk_base.is_dir() or apk_base.is_symlink():
        return []
    variant_dir = apk_base / variant
    search_root = variant_dir if variant_dir.is_dir() else apk_base
    results: list[dict] = []
    stale_found = False
    for path in sorted(search_root.rglob("*.apk")):
        if path.is_symlink() or not path.is_file():
            continue
        if min_mtime_ns is not None and path.stat().st_mtime_ns < min_mtime_ns:
            stale_found = True
            continue
        meta = inspect_apk(path)
        results.append({
            "path": str(path),
            "relative_path": str(path.relative_to(root)),
            "sha256": meta["sha256"],
            "size_bytes": meta["size_bytes"],
            "package": meta["package"],
            "launch_activity": meta["launch_activity"],
            "min_sdk": meta["min_sdk"],
            "target_sdk": meta["target_sdk"],
        })
    if not results and stale_found:
        raise LabError("stale_build_output", "Only stale pre-existing APKs were found; no fresh APK was produced.")
    return results


def _default_gradle_runner(cmd: list[str], cwd: Path, timeout: float = 600.0) -> tuple[int, str, bool]:
    rc, out, err, truncated = run_bounded_command(
        cmd, cwd=cwd, timeout=timeout, max_bytes=_MAX_BUILD_LOG_BYTES
    )
    return rc, (out + err), truncated


def run_gradle_build(
    source_dir: Path,
    module: str | None = None,
    variant: str = "debug",
    cmd_runner=_default_gradle_runner,
    timeout: float = 600.0,
) -> dict:
    """Execute a planned Gradle build and collect bounded build logs and fresh APK metadata."""
    plan = build_gradle_plan(source_dir, module=module, variant=variant)
    start_ns = time.time_ns()
    res = cmd_runner(plan["command"], source_dir.resolve(), timeout=timeout)
    if len(res) == 3:
        rc, log_text, truncated = res
    else:
        rc, log_text = res
        truncated = False
    if rc != 0:
        tail = "\n".join((log_text or "").splitlines()[-40:])
        raise LabError("build_failed", f"Gradle build failed (exit {rc}) for {plan['task']}:\n{tail}")
    apks = discover_built_apks(
        source_dir,
        module_rel_dir=plan["relative_dir"],
        variant=plan["variant"],
        min_mtime_ns=start_ns,
    )
    if not apks:
        raise LabError("missing_build_output", f"Gradle build succeeded but produced no APK under {plan['relative_dir']}.")
    return {
        "schema_version": 1,
        "status": "succeeded",
        "plan": plan,
        "apks": apks,
        "primary_apk": apks[0],
        "build_log": log_text,
        "build_log_truncated": truncated,
    }
