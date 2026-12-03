"""Representative native Android Gradle discovery, build planning, and APK discovery."""
from pathlib import Path
import re
import subprocess

from .android import inspect_apk
from .errors import LabError
from .native import inspect_native

_MAX_BUILD_LOG_BYTES = 1024 * 1024
_BLOCK_DECL = re.compile(r"^\s*([A-Za-z_]\w*)\s*\{", re.M)
_DIST_URL_RE = re.compile(r"^\s*distributionUrl\s*=\s*(.+)$", re.M)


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


def discover_gradle_project(source_dir: Path) -> dict:
    """Statically inspect a Gradle Android project without executing Gradle build logic."""
    root = source_dir.resolve()
    if not root.is_dir():
        raise LabError("missing_source", f"Gradle project directory missing: {root}")
    native_meta = inspect_native(root)
    gradlew = root / "gradlew"
    wrapper_props = root / "gradle" / "wrapper" / "gradle-wrapper.properties"
    if wrapper_props.is_symlink() or gradlew.is_symlink():
        raise LabError("unsafe_source", "Symlinked Gradle wrapper files are not permitted.")

    distribution_url = None
    if wrapper_props.is_file():
        text = wrapper_props.read_text(encoding="utf-8", errors="replace")
        m = _DIST_URL_RE.search(text)
        if m:
            distribution_url = m.group(1).strip().replace("\\:", ":")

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
            found_types = _extract_named_blocks(script_text, "buildTypes")
            for bt in found_types:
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
        "has_gradlew": gradlew.is_file(),
        "gradlew_executable": gradlew.is_file() and bool(gradlew.stat().st_mode & 0o111),
        "wrapper_properties": wrapper_props.is_file(),
        "distribution_url": distribution_url,
        "jdk_major": 17,
        "modules": modules_info,
    }


def build_gradle_plan(source_dir: Path, module: str | None = None, variant: str = "debug") -> dict:
    """Resolve module, variant, Gradle assemble task, and SDK/JDK requirements statically."""
    info = discover_gradle_project(source_dir)
    if not info["has_gradlew"]:
        raise LabError("missing_wrapper", "Gradle project requires a gradlew wrapper script.")
    modules = info["modules"]
    if not modules:
        raise LabError("invalid_project", "No Android application module detected.")

    if module:
        selected = next((m for m in modules if m["module"] == module), None)
        if not selected:
            raise LabError("unknown_module", f"Module '{module}' not found in project.")
    else:
        selected = modules[0]

    chosen_variant = variant or "debug"
    if chosen_variant not in selected["variants"]:
        raise LabError(
            "invalid_variant",
            f"Variant '{chosen_variant}' not available in {selected['module']}: {selected['variants']}",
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


def discover_built_apks(source_dir: Path, module_rel_dir: str = ".", variant: str = "debug") -> list[dict]:
    """Locate built APK outputs under build/outputs/apk/<variant> and extract metadata + SHA-256."""
    root = source_dir.resolve()
    mod_dir = root if module_rel_dir == "." else (root / module_rel_dir)
    apk_base = mod_dir / "build" / "outputs" / "apk"
    if not apk_base.is_dir() or apk_base.is_symlink():
        return []
    variant_dir = apk_base / variant
    search_root = variant_dir if variant_dir.is_dir() else apk_base
    results: list[dict] = []
    for path in sorted(search_root.rglob("*.apk")):
        if path.is_symlink() or not path.is_file():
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
    return results


def _default_gradle_runner(cmd: list[str], cwd: Path, timeout: float = 600.0) -> tuple[int, str]:
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    return proc.returncode, ((proc.stdout or "") + (proc.stderr or ""))[:_MAX_BUILD_LOG_BYTES]


def run_gradle_build(
    source_dir: Path,
    module: str | None = None,
    variant: str = "debug",
    cmd_runner=_default_gradle_runner,
    timeout: float = 600.0,
) -> dict:
    """Execute a planned Gradle build and collect bounded build logs and APK metadata."""
    plan = build_gradle_plan(source_dir, module=module, variant=variant)
    rc, log_text = cmd_runner(plan["command"], source_dir.resolve(), timeout=timeout)
    if rc != 0:
        raise LabError("build_failed", f"Gradle build failed (exit {rc}) for {plan['task']}.")
    apks = discover_built_apks(source_dir, module_rel_dir=plan["relative_dir"], variant=plan["variant"])
    if not apks:
        raise LabError("missing_build_output", f"Gradle build succeeded but produced no APK under {plan['relative_dir']}.")
    return {
        "schema_version": 1,
        "status": "succeeded",
        "plan": plan,
        "apks": apks,
        "primary_apk": apks[0],
        "build_log": log_text[:_MAX_BUILD_LOG_BYTES],
    }
