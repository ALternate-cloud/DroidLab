"""Validated GitHub Actions execution entrypoint routed from DroidLab CLI requests."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from droidlab.android import inspect_apk  # noqa: E402
from droidlab.apk_runner import (  # noqa: E402
    execute_apk_journey,
    load_approved_synthetic_apk_provenance,
    validate_apk_for_execution,
    verify_apk_signature,
)
from droidlab.errors import LabError  # noqa: E402
from droidlab.evidence import utc_now_iso  # noqa: E402
from droidlab.gradle import run_gradle_build  # noqa: E402
from droidlab.ui import Selector, dismiss_keyboard_if_visible, verify_foreground_package, wait_for_node  # noqa: E402
from tools import proof_journey as pj  # noqa: E402

_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")
_MODULE_RE = re.compile(r"^:[A-Za-z0-9_:-]{1,64}$")
_UUID_OR_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{4,80}$")
SUPPORTED_SOURCES = ("gradle-hello", "journey-fixture", "synthetic-apk")


@dataclass(frozen=True)
class ExecuteRequest:
    """Validated workflow dispatch parameters."""

    execution_id: str
    operation: str
    project_source: str
    expected_source_revision: str
    workflow_revision: str
    expected_workflow_revision: str = ""
    gradle_module: str = ":app"
    build_variant: str = "debug"
    device_profile: str = "default"
    device_api: int = 35
    device_abi: str = "x86_64"
    timeout_seconds: int = 600
    evidence_transport: str = "bounded_log"
    out_dir: Path = Path("evidence")

    @classmethod
    def from_env(cls) -> "ExecuteRequest":
        """Parse and strictly validate workflow inputs from environment variables."""
        exec_id = os.environ.get("DROIDLAB_EXECUTION_ID", "").strip()
        if not _UUID_OR_ID_RE.fullmatch(exec_id):
            raise LabError("invalid_request", f"Invalid DROIDLAB_EXECUTION_ID: {exec_id!r}")
        op = os.environ.get("DROIDLAB_OPERATION", "").strip()
        if op not in ("build", "run"):
            raise LabError("unsupported_operation", f"Unsupported operation: {op!r}")
        src = os.environ.get("DROIDLAB_PROJECT_SOURCE", "").strip()
        if src not in SUPPORTED_SOURCES:
            raise LabError("unsupported_project_source", f"Unsupported project_source: {src!r}")
        expected_rev = os.environ.get("DROIDLAB_EXPECTED_SOURCE_REVISION", "").strip()
        if not _SHA_RE.fullmatch(expected_rev):
            raise LabError("invalid_revision", f"Invalid expected_source_revision: {expected_rev!r}")
        wf_rev = os.environ.get("DROIDLAB_WORKFLOW_REVISION", os.environ.get("GITHUB_SHA", "")).strip() or "unknown"
        expected_wf_rev = os.environ.get("DROIDLAB_EXPECTED_WORKFLOW_REVISION", "").strip() or expected_rev
        if not _SHA_RE.fullmatch(expected_wf_rev):
            raise LabError("invalid_revision", f"Invalid expected_workflow_revision: {expected_wf_rev!r}")
        module = os.environ.get("DROIDLAB_GRADLE_MODULE", ":app").strip() or ":app"
        if not _MODULE_RE.fullmatch(module):
            raise LabError("invalid_request", f"Invalid gradle_module: {module!r}")
        variant = os.environ.get("DROIDLAB_BUILD_VARIANT", "debug").strip() or "debug"
        if variant not in ("debug", "release"):
            raise LabError("invalid_variant", f"Invalid build_variant: {variant!r}")
        profile = os.environ.get("DROIDLAB_DEVICE_PROFILE", "default").strip() or "default"
        api_raw = os.environ.get("DROIDLAB_DEVICE_API", "35").strip() or "35"
        abi = os.environ.get("DROIDLAB_DEVICE_ABI", "x86_64").strip() or "x86_64"
        if not api_raw.isdigit() or int(api_raw) != 35 or abi != "x86_64" or profile != "default":
            raise LabError(
                "unsupported_device",
                f"Unsupported hosted device configuration: api={api_raw}, abi={abi}, profile={profile}",
            )
        if src == "synthetic-apk" and op == "build":
            raise LabError("unsupported_operation", "synthetic-apk cannot run a build operation.")
        timeout_raw = os.environ.get("DROIDLAB_TIMEOUT_SECONDS", "600").strip() or "600"
        if not timeout_raw.isdigit() or not (60 <= int(timeout_raw) <= 600):
            raise LabError("invalid_request", f"timeout_seconds must be 60..600, got {timeout_raw!r}")
        ev_transport = os.environ.get("DROIDLAB_EVIDENCE_TRANSPORT", "bounded_log").strip() or "bounded_log"
        if ev_transport not in ("bounded_log", "synthetic_fixture_log"):
            raise LabError("invalid_request", f"Invalid evidence_transport: {ev_transport!r}")
        return cls(
            execution_id=exec_id,
            operation=op,
            project_source=src,
            expected_source_revision=expected_rev.lower(),
            workflow_revision=wf_rev.lower(),
            expected_workflow_revision=expected_wf_rev.lower(),
            gradle_module=module,
            build_variant=variant,
            device_profile=profile,
            device_api=int(api_raw),
            device_abi=abi,
            timeout_seconds=int(timeout_raw),
            evidence_transport=ev_transport,
        )


def verify_checked_out_revision(repo_root: Path, expected_revision: str, run_cmd=None) -> str:
    """Verify the checked-out Git HEAD matches expected_revision before executing builds."""
    if run_cmd is None:
        proc = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo_root, capture_output=True, text=True, timeout=15)
        if proc.returncode != 0:
            raise LabError("revision_mismatch", f"Unable to determine checked-out Git revision: {proc.stderr.strip()}")
        actual = proc.stdout.strip().lower()
    else:
        rc, out = run_cmd(["git", "rev-parse", "HEAD"], cwd=repo_root)
        if rc != 0:
            raise LabError("revision_mismatch", f"Unable to determine checked-out Git revision: {out}")
        actual = out.strip().lower()
    if actual != expected_revision.lower():
        raise LabError(
            "revision_mismatch",
            f"Checked-out revision '{actual}' does not match expected '{expected_revision}'.",
        )
    return actual


def _compile_journey_fixture(work_dir: Path, sdk: Path) -> dict:
    """Compile and sign fixtures/journey without invoking shell strings."""
    bt = sdk / "build-tools" / "35.0.0"
    jar = sdk / "platforms" / "android-35" / "android.jar"
    classes = work_dir / "classes"
    dex = work_dir / "dex"
    classes.mkdir(parents=True, exist_ok=True)
    dex.mkdir(parents=True, exist_ok=True)
    base_apk = work_dir / "base.apk"
    aligned_apk = work_dir / "aligned.apk"
    final_apk = work_dir / "app.apk"
    keystore = work_dir / "key.jks"
    for p in (base_apk, aligned_apk, final_apk, keystore):
        if p.exists():
            p.unlink()

    subprocess.run([str(bt / "aapt2"), "link", "-I", str(jar), "--manifest", "fixtures/journey/AndroidManifest.xml", "-o", str(base_apk)], check=True)
    subprocess.run(["javac", "--release", "8", "-cp", str(jar), "-d", str(classes), "fixtures/journey/Main.java"], check=True)
    subprocess.run([str(bt / "d8"), "--lib", str(jar), "--min-api", "23", "--output", str(dex), str(classes / "org/droidlab/journey/Main.class")], check=True)
    subprocess.run(["zip", "-q", str(base_apk), "classes.dex"], cwd=dex, check=True)
    subprocess.run([str(bt / "zipalign"), "4", str(base_apk), str(aligned_apk)], check=True)
    subprocess.run([
        "keytool", "-genkeypair", "-keystore", str(keystore), "-storepass", "android",
        "-keypass", "android", "-alias", "test", "-keyalg", "RSA", "-dname", "CN=Test", "-validity", "1",
    ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run([
        str(bt / "apksigner"), "sign", "--ks", str(keystore), "--ks-pass", "pass:android",
        "--out", str(final_apk), str(aligned_apk),
    ], check=True)
    meta = inspect_apk(final_apk)
    return {
        "apk_path": str(final_apk),
        "sha256": meta["sha256"],
        "size_bytes": meta["size_bytes"],
        "package": meta["package"],
        "launch_activity": meta["launch_activity"],
    }


def _ensure_android_sdk_build_tools(sdk: Path | None, *, auto_install: bool = False) -> None:
    """Verify Android SDK platform 35 and build-tools 35.0.0 exist before compilation."""
    if sdk is None or not sdk.is_dir():
        raise LabError("missing_sdk_tool", f"ANDROID_HOME is missing or not a directory: {sdk}")
    required = (
        sdk / "platforms" / "android-35" / "android.jar",
        sdk / "build-tools" / "35.0.0" / "aapt2",
        sdk / "build-tools" / "35.0.0" / "d8",
        sdk / "build-tools" / "35.0.0" / "apksigner",
    )
    missing = [str(p) for p in required if not p.is_file()]
    if missing and auto_install:
        sdkmanager = sdk / "cmdline-tools" / "latest" / "bin" / "sdkmanager"
        cmd = str(sdkmanager) if sdkmanager.is_file() else shutil.which("sdkmanager")
        if cmd:
            subprocess.run([cmd, "platforms;android-35", "build-tools;35.0.0"], check=True, stdout=subprocess.DEVNULL)
            missing = [str(p) for p in required if not p.is_file()]
    if missing:
        raise LabError("missing_sdk_tool", f"Required Android SDK components missing before build: {missing}")


def _prepare_hosted_emulator(work_dir: Path, sdk: Path) -> Path:
    """Install libpulse0, verify QEMU shared libraries, create AVD in /tmp/proof/avd, and start adb."""
    avd_home = work_dir / "avd"
    avd_home.mkdir(parents=True, exist_ok=True)
    os.environ["ANDROID_AVD_HOME"] = str(avd_home)
    os.environ["PATH"] = (
        f"{sdk / 'cmdline-tools/latest/bin'}:{sdk / 'platform-tools'}:{sdk / 'emulator'}:{os.environ.get('PATH', '')}"
    )
    image = "system-images;android-35;google_apis;x86_64"
    emu_bin = sdk / "emulator" / "emulator"

    subprocess.run(["sdkmanager", "platforms;android-35", "build-tools;35.0.0", "emulator", image], check=True, stdout=subprocess.DEVNULL)
    if not Path("/dev/kvm").exists():
        raise LabError("unavailable_backend", "/dev/kvm device is absent on runner.")
    subprocess.run(["sudo", "chmod", "666", "/dev/kvm"], check=True)
    subprocess.run(["sudo", "apt-get", "update", "-qq"], check=True)
    subprocess.run(["sudo", "DEBIAN_FRONTEND=noninteractive", "apt-get", "install", "-y", "--no-install-recommends", "libpulse0"], check=True)

    qemu_bin = next((sdk / "emulator").glob("**/qemu-system-x86_64"), None)
    work_dir.joinpath("qemu-path.txt").write_text(f"{qemu_bin or ''}\n", encoding="utf-8")
    if qemu_bin:
        lib_dirs = [
            str(d) for d in (
                sdk / "emulator/lib64",
                sdk / "emulator/lib64/qt/lib",
                sdk / "emulator/lib64/gles_swiftshader",
                sdk / "emulator/lib64/vulkan",
            ) if d.is_dir()
        ]
        env_ld = dict(os.environ)
        env_ld["LD_LIBRARY_PATH"] = ":".join(lib_dirs + ([env_ld["LD_LIBRARY_PATH"]] if env_ld.get("LD_LIBRARY_PATH") else []))
        ldd_proc = subprocess.run(["ldd", str(qemu_bin)], env=env_ld, capture_output=True, text=True)
        work_dir.joinpath("qemu-ldd.txt").write_text(ldd_proc.stdout + ldd_proc.stderr, encoding="utf-8")

    ver_proc = subprocess.run([str(emu_bin), "-version"], capture_output=True, text=True)
    work_dir.joinpath("emulator-version.txt").write_text(ver_proc.stdout + ver_proc.stderr, encoding="utf-8")
    work_dir.joinpath("emulator-version.rc").write_text(f"{ver_proc.returncode}\n", encoding="utf-8")

    acc_proc = subprocess.run([str(emu_bin), "-accel-check"], capture_output=True, text=True)
    work_dir.joinpath("accel-check.txt").write_text(acc_proc.stdout + acc_proc.stderr, encoding="utf-8")
    work_dir.joinpath("accel-check.rc").write_text(f"{acc_proc.returncode}\n", encoding="utf-8")

    subprocess.run(["avdmanager", "create", "avd", "-n", "proof", "-k", image, "--force"], input="no\n", text=True, check=True)
    avds_proc = subprocess.run([str(emu_bin), "-list-avds"], capture_output=True, text=True)
    work_dir.joinpath("list-avds.txt").write_text(avds_proc.stdout + avds_proc.stderr, encoding="utf-8")
    subprocess.run(["adb", "start-server"], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return emu_bin


def execute_request(
    req: ExecuteRequest,
    *,
    repo_root: Path = ROOT,
    work_dir: Path = Path("/tmp/proof"),
    verify_revision_fn=verify_checked_out_revision,
) -> tuple[int, dict]:
    """Execute a validated DroidLab workflow request and emit bounded evidence."""
    start = time.monotonic()
    req.out_dir.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)
    events: list[dict] = []
    expected_wf_rev = (req.expected_workflow_revision or req.expected_source_revision).lower()
    report: dict = {
        "schema_version": 1,
        "execution_id": req.execution_id,
        "project_id": req.project_source,
        "expected_source_revision": req.expected_source_revision,
        "expected_workflow_revision": expected_wf_rev,
        "workflow_revision": req.workflow_revision,
        "actual_source_revision": None,
        "source_revision": req.expected_source_revision,
        "operation": req.operation,
        "backend": "github-actions",
        "device": {"serial": "emulator-5554", "api": req.device_api, "abi": req.device_abi, "profile": req.device_profile},
        "events": events,
        "status": "running",
        "build": {
            "status": "not_run",
            "variant": None if req.project_source == "synthetic-apk" else req.build_variant,
            "module": None if req.project_source == "synthetic-apk" else req.gradle_module,
            "log_ref": None,
        },
        "teardown": {"attempted": False, "succeeded": False, "errors": []},
        "limitations": [
            "Automated CI only",
            "Bounded log transport; no GitHub Actions artifact uploads",
        ],
    }

    emu_proc: subprocess.Popen | None = None
    emulator_log_path = work_dir / "emulator.log"
    emulator_exit_path = work_dir / "emulator.exit"
    apk_meta: dict | None = None
    exit_status = 0

    try:
        if not _SHA_RE.fullmatch(req.workflow_revision) or req.workflow_revision.lower() != expected_wf_rev:
            raise LabError(
                "revision_mismatch",
                f"Workflow revision mismatch: expected {expected_wf_rev}, got {req.workflow_revision}",
            )
        events.append({"timestamp": utc_now_iso(), "stage": "workflow_verify", "passed": True, "assertion": f"verified {req.workflow_revision}"})

        actual_rev = verify_revision_fn(repo_root, req.expected_source_revision)
        report["actual_source_revision"] = actual_rev
        report["source_revision"] = actual_rev
        events.append({"timestamp": utc_now_iso(), "stage": "checkout_verify", "passed": True, "assertion": f"verified {actual_rev}"})

        sdk_raw = os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT")
        sdk = Path(sdk_raw) if sdk_raw else None
        auto_install_sdk = os.environ.get("GITHUB_ACTIONS") == "true"

        if req.project_source == "gradle-hello":
            _ensure_android_sdk_build_tools(sdk, auto_install=auto_install_sdk)
            gradle_dir = repo_root / "fixtures" / "native" / "gradle-hello"
            build_res = run_gradle_build(gradle_dir, module=req.gradle_module, variant=req.build_variant)
            req.out_dir.joinpath("build.txt").write_text(build_res["build_log"][-65536:], encoding="utf-8")
            primary = build_res["primary_apk"]
            apk_meta = {
                "apk_path": primary["path"],
                "sha256": primary["sha256"],
                "size_bytes": primary["size_bytes"],
                "package": primary["package"],
                "launch_activity": primary["launch_activity"],
            }
            report["build"] = {"status": "succeeded", "variant": req.build_variant, "module": req.gradle_module, "log_ref": "build.txt"}
            report["apk"] = {k: v for k, v in apk_meta.items() if k != "apk_path"}
            events.append({"timestamp": utc_now_iso(), "stage": "gradle_build", "passed": True, "assertion": f"built {primary['sha256']}"})
        elif req.project_source == "journey-fixture":
            _ensure_android_sdk_build_tools(sdk, auto_install=auto_install_sdk)
            apk_meta = _compile_journey_fixture(work_dir, sdk)
            report["build"] = {"status": "succeeded", "variant": "debug", "module": ":", "log_ref": None}
            report["apk"] = {k: v for k, v in apk_meta.items() if k != "apk_path"}
            events.append({"timestamp": utc_now_iso(), "stage": "javac_build", "passed": True, "assertion": f"built {apk_meta['sha256']}"})
        elif req.project_source == "synthetic-apk":
            prov = load_approved_synthetic_apk_provenance()
            if not prov:
                raise LabError("missing_source", "Missing fixtures/apk/PROVENANCE.json")
            apk_path = repo_root / prov["apk_path"]
            apk_meta = validate_apk_for_execution(
                apk_path,
                expected_sha256=prov["sha256"],
                target_api=req.device_api,
                target_abi=req.device_abi,
            )
            if apk_meta["size_bytes"] != prov.get("size_bytes"):
                raise LabError(
                    "checksum_mismatch",
                    f"APK size mismatch: expected {prov.get('size_bytes')}, got {apk_meta['size_bytes']}.",
                )
            if apk_meta["package"] != prov.get("package") or apk_meta["launch_activity"] != prov.get("launch_activity"):
                raise LabError(
                    "invalid_apk",
                    f"APK manifest metadata mismatch against PROVENANCE.json: {apk_meta}",
                )
            sig = verify_apk_signature(apk_path, sdk_root=sdk, require=False)
            report["signature"] = sig
            report["apk"] = {k: v for k, v in apk_meta.items() if k != "apk_path"}
            events.append({"timestamp": utc_now_iso(), "stage": "apk_verify", "passed": True, "assertion": f"verified {apk_meta['sha256']}"})
            if sig.get("verified"):
                events.append({"timestamp": utc_now_iso(), "stage": "apk_signature_verify", "passed": True, "assertion": f"verified {sig.get('signer_sha256') or 'apksigner'}"})

        if req.operation == "build":
            report["status"] = "passed"
            return 0, report

        if sdk is None:
            raise LabError("missing_sdk_tool", "ANDROID_HOME is required for Android emulator execution.")
        emu_bin = _prepare_hosted_emulator(work_dir, sdk)
        if req.project_source == "synthetic-apk" and not (report.get("signature") or {}).get("verified"):
            sig = verify_apk_signature(Path(apk_meta["apk_path"]), sdk_root=sdk, require=True)
            report["signature"] = sig
            events.append({"timestamp": utc_now_iso(), "stage": "apk_signature_verify", "passed": True, "assertion": f"verified {sig.get('signer_sha256') or 'apksigner'}"})
        emu_args = [
            str(emu_bin), "-avd", "proof", "-port", "5554",
            "-no-window", "-no-audio", "-no-boot-anim", "-no-snapshot",
            "-gpu", "swiftshader_indirect", "-memory", "2048", "-verbose",
        ]
        work_dir.joinpath("emulator-args.txt").write_text("\n".join(emu_args) + "\n", encoding="utf-8")

        cfg = pj.ProofConfig(
            serial="emulator-5554",
            apk_path=Path(apk_meta["apk_path"]),
            package=apk_meta["package"],
            project_id=req.project_source,
            avd_home=work_dir / "avd",
            out_dir=req.out_dir,
            emulator_log_path=emulator_log_path,
            emulator_exit_path=emulator_exit_path,
            emulator_args_path=work_dir / "emulator-args.txt",
            accel_check_path=work_dir / "accel-check.txt",
            accel_rc_path=work_dir / "accel-check.rc",
            emulator_version_path=work_dir / "emulator-version.txt",
            emulator_version_rc_path=work_dir / "emulator-version.rc",
            qemu_path_file=work_dir / "qemu-path.txt",
            qemu_ldd_path=work_dir / "qemu-ldd.txt",
            list_avds_path=work_dir / "list-avds.txt",
            preflight_path=work_dir / "preflight.json",
            android_home=sdk,
            boot_timeout_seconds=float(req.timeout_seconds),
            allow_screenshot_transport=(req.evidence_transport == "synthetic_fixture_log"),
            execution_id=req.execution_id,
            source_revision=actual_rev,
        )
        host_diag = pj.collect_host_diagnostics(cfg)
        req.out_dir.joinpath("host_diagnostics.json").write_text(json.dumps(host_diag, indent=2), encoding="utf-8")
        preflight = pj.run_preflight(cfg, host_diag=host_diag)
        work_dir.joinpath("preflight.json").write_text(json.dumps(preflight, indent=2), encoding="utf-8")
        report["preflight"] = preflight
        if not preflight["passed"]:
            raise LabError("preflight_failed", f"Preflight checks failed: {preflight['failed_checks']}")

        log_fh = emulator_log_path.open("wb")
        try:
            emu_proc = subprocess.Popen(emu_args, stdout=log_fh, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        finally:
            log_fh.close()
        cfg.emulator_pid = emu_proc.pid

        def dev_adb(*args):
            return subprocess.check_output(["adb", "-s", "emulator-5554", *args], timeout=30.0, stderr=subprocess.STDOUT)

        def glob_adb(*args):
            return subprocess.check_output(["adb", *args], timeout=30.0, stderr=subprocess.STDOUT)

        def inspect_live(pid, proc_root=Path("/proc")):
            if emu_proc is not None and emu_proc.poll() is not None:
                emulator_exit_path.write_text(f"{emu_proc.returncode}\n", encoding="utf-8")
                return {"pid": pid, "state": "missing"}
            return pj.inspect_process(pid, proc_root)

        report["boot"] = pj.poll_for_boot(cfg, dev_adb, glob_adb, inspect_fn=inspect_live)
        events.append({"timestamp": utc_now_iso(), "stage": "boot", "passed": True, "assertion": "sys.boot_completed=1"})

        dev_adb("shell", "input", "keyevent", "82")
        steps = None
        if req.project_source == "gradle-hello":
            steps = [{
                "action": "assert",
                "label": "Gradle Hello",
                "selector": {
                    "resource_id": f"{apk_meta['package']}:id/hello_message",
                    "text": "Gradle Hello",
                },
            }]
        elif req.project_source == "synthetic-apk":
            steps = [{
                "action": "assert",
                "label": "Synthetic APK ready",
                "selector": {
                    "text": "Synthetic APK ready",
                    "class_name": "android.widget.TextView",
                    "enabled": True,
                },
            }]
        else:
            steps = [
                {"action": "assert", "label": "DroidLab welcome", "selector": {"text": "DroidLab welcome"}},
                {"action": "input", "selector": {"content_desc": "Name", "class_name": "android.widget.EditText"}, "text": "Ada"},
                {"action": "tap", "selector": {"text": "Continue", "class_name": "android.widget.Button", "ignore_case": True}},
                {"action": "assert", "label": "Hello Ada", "selector": {"text": "Hello Ada"}},
                {"action": "tap", "selector": {"text": "Confirm", "class_name": "android.widget.Button", "ignore_case": True}},
                {"action": "assert", "label": "Journey complete", "selector": {"text": "Journey complete"}},
            ]

        apk_run: dict = {}
        try:
            execute_apk_journey(
                apk_meta,
                "emulator-5554",
                dev_adb,
                out_dir=req.out_dir,
                steps=steps,
                result_out=apk_run,
            )
            report["status"] = "passed"
        finally:
            if apk_run.get("install") and apk_run["install"].get("output") is not None:
                report["install"] = apk_run["install"]["output"]
            if apk_run.get("foreground_activity") is not None:
                report["foreground_activity"] = apk_run["foreground_activity"]
            if apk_run.get("foreground") is not None:
                report["foreground"] = apk_run["foreground"]
            if apk_run.get("pid") is not None:
                report["pid"] = apk_run["pid"]
            if apk_run.get("events"):
                events.extend(apk_run["events"])
            if apk_run.get("assertions"):
                report["assertions"] = apk_run["assertions"]
            if apk_run.get("diagnostic_errors"):
                report["diagnostic_errors"] = apk_run["diagnostic_errors"]
            if apk_run.get("cleanup"):
                report["app_cleanup"] = apk_run["cleanup"]
    except Exception as exc:
        exit_status = 1
        report["status"] = "failed"
        code = getattr(exc, "code", getattr(exc, "category", "execution_failed"))
        report["failure"] = {"category": code, "type": type(exc).__name__, "message": str(exc)}
    finally:
        # Collect host diagnostics + bounded emulator/logcat before terminating emulator process.
        try:
            host_diag = pj.collect_host_diagnostics(pj.ProofConfig(
                android_home=Path(os.environ["ANDROID_HOME"]) if os.environ.get("ANDROID_HOME") else None,
                avd_home=work_dir / "avd",
                emulator_args_path=work_dir / "emulator-args.txt",
                accel_check_path=work_dir / "accel-check.txt",
                accel_rc_path=work_dir / "accel-check.rc",
                emulator_version_path=work_dir / "emulator-version.txt",
                emulator_version_rc_path=work_dir / "emulator-version.rc",
                qemu_path_file=work_dir / "qemu-path.txt",
                qemu_ldd_path=work_dir / "qemu-ldd.txt",
                list_avds_path=work_dir / "list-avds.txt",
            ))
            req.out_dir.joinpath("host_diagnostics.json").write_text(json.dumps(host_diag, indent=2), encoding="utf-8")
        except Exception:
            pass
        if emulator_log_path.is_file():
            req.out_dir.joinpath("emulator.txt").write_bytes(pj.read_bounded_log(emulator_log_path))
        if work_dir.joinpath("preflight.json").is_file():
            shutil.copyfile(work_dir / "preflight.json", req.out_dir / "preflight.json")

        # Deterministic emulator teardown with explicit result tracking
        td_errors: list[str] = []
        if emu_proc is not None:
            try:
                if emu_proc.poll() is None:
                    emu_proc.terminate()
                    try:
                        emu_proc.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        emu_proc.kill()
                        emu_proc.wait(timeout=5)
                report["emulator_process"] = {"pid": emu_proc.pid, "state": "terminated", "exit_code": emu_proc.returncode}
            except Exception as exc:
                td_errors.append(str(exc))
        report["teardown"] = {"attempted": True, "succeeded": not td_errors, "errors": td_errors}
        report["duration_seconds"] = time.monotonic() - start
        req.out_dir.joinpath("report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        pj.emit_log_evidence(
            req.out_dir,
            allow_screenshots=(req.evidence_transport == "synthetic_fixture_log"),
        )

    return exit_status, report


def main() -> int:
    try:
        req = ExecuteRequest.from_env()
    except LabError as exc:
        out = Path("evidence")
        out.mkdir(parents=True, exist_ok=True)
        report = {
            "schema_version": 1,
            "execution_id": os.environ.get("DROIDLAB_EXECUTION_ID", "invalid"),
            "status": "failed",
            "failure": {"category": exc.code, "type": "LabError", "message": exc.message},
            "teardown": {"attempted": False, "succeeded": True, "errors": []},
        }
        out.joinpath("report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        pj.emit_log_evidence(out, allow_screenshots=False)
        print(f"LabError [{exc.code}]: {exc.message}", file=sys.stderr)
        return 1
    status, report = execute_request(req)
    if status != 0:
        f = report.get("failure") or {}
        print(f"{f.get('type', 'Error')} [{f.get('category', 'failed')}]: {f.get('message', '')}", file=sys.stderr)
    return status


if __name__ == "__main__":
    raise SystemExit(main())
