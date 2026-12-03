"""Comprehensive local and mocked tests for DroidLab Phase 2B cloud execution core."""
import base64
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import zipfile

from jsonschema import Draft202012Validator

from droidlab.android import doctor
from droidlab.apk_runner import (
    execute_apk_journey,
    inspect_apk_abis,
    validate_apk_for_execution,
    validate_apk_transfer,
)
from droidlab.backends import (
    get_backend,
    list_backends,
    negotiate_backend,
    validate_execution_request,
)
from droidlab.errors import LabError
from droidlab.evidence import (
    MAX_BOUNDED_SCREENSHOT_BYTES,
    BoundedLogTransport,
    DisabledArtifactTransport,
    LocalDirectoryTransport,
    build_evidence_manifest,
)
from droidlab.github_backend import GitHubActionsBackend, redact_secrets
from droidlab.gradle import (
    build_gradle_plan,
    discover_built_apks,
    discover_gradle_project,
    run_gradle_build,
)
from droidlab.store import connect, get_execution, list_executions, save_execution
from tests.test_cloud_proof import make_fake_png, make_ui_xml

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE_SCHEMA = ROOT / "schemas" / "evidence-v1.json"


def _encode_log_block(name: str, raw: bytes) -> str:
    sha = hashlib.sha256(raw).hexdigest()
    b64 = base64.b64encode(raw).decode("ascii")
    return f"DROIDLAB_FILE {name} {sha}\nDROIDLAB_DATA {b64}\nDROIDLAB_END\n"


class Phase2BTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / "state"
        self.repo_url = "https://github.com/ALternate-cloud/DroidLab"
        self.rev = "b3bfab0c62d56a48c62b4e0949d5ce2ff176bf18"

    def _build_real_apk(self, dest: Path, extra_entries: dict[str, bytes] | None = None) -> Path:
        sdk = doctor()
        if not sdk["capabilities"]["generate_fixture"]:
            self.fail("aapt2 and android.jar required for zero-skip validation")
        subprocess.run(
            [
                sdk["tools"]["aapt2"],
                "link",
                "-I",
                sdk["android_jar"],
                "--manifest",
                str(ROOT / "tests/fixtures/apk/AndroidManifest.xml"),
                "-o",
                str(dest),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if extra_entries:
            with zipfile.ZipFile(dest, "a") as zf:
                for name, data in extra_entries.items():
                    zf.writestr(name, data)
        return dest

    def test_backend_discovery_and_unavailable_backend(self):
        backends = list_backends()
        self.assertTrue(any(b["backend_id"] == "github-actions" for b in backends))
        with self.assertRaises(LabError) as unknown_ctx:
            get_backend("nonexistent")
        self.assertEqual(unknown_ctx.exception.code, "unknown_backend")

        missing_cli = GitHubActionsBackend(which_fn=lambda _name: None)
        avail = missing_cli.check_availability()
        self.assertFalse(avail["available"])

        unauth = GitHubActionsBackend(
            which_fn=lambda _name: "/usr/bin/gh",
            cmd_runner=lambda _cmd, timeout=15.0: (1, "", "not logged in ghp_secret1234567890"),
        )
        avail_unauth = unauth.check_availability()
        self.assertFalse(avail_unauth["available"])
        self.assertNotIn("ghp_secret1234567890", avail_unauth["reason"])
        self.assertIn("[REDACTED]", avail_unauth["reason"])

    def test_execution_request_validation(self):
        with self.assertRaises(LabError) as auth_err:
            validate_execution_request(
                {"project_id": "p1", "backend_id": "github-actions", "operation": "build"}
            )
        self.assertEqual(auth_err.exception.code, "authorization_required")

        with self.assertRaises(LabError) as bad_timeout:
            validate_execution_request(
                {"project_id": "p1", "backend_id": "github-actions", "operation": "build", "dry_run": True, "timeout_ms": 0}
            )
        self.assertEqual(bad_timeout.exception.code, "invalid_request")

        with self.assertRaises(LabError) as bad_dev:
            validate_execution_request(
                {"project_id": "p1", "backend_id": "github-actions", "operation": "run", "dry_run": True, "device": {"api": 19, "abi": "x86_64"}}
            )
        self.assertEqual(bad_dev.exception.code, "invalid_request")

        # Unavailable backend rejected during non-dry-run negotiation
        from droidlab import backends as bk_mod
        bk_mod.register_backend(GitHubActionsBackend(which_fn=lambda _n: None))
        try:
            with self.assertRaises(LabError) as unavail_ctx:
                negotiate_backend(
                    "github-actions",
                    {
                        "project_id": "p1",
                        "backend_id": "github-actions",
                        "operation": "build",
                        "authorized": True,
                        "repository": self.repo_url,
                        "revision": self.rev,
                    },
                )
            self.assertEqual(unavail_ctx.exception.code, "unavailable_backend")
        finally:
            bk_mod.register_backend(GitHubActionsBackend())

    def test_mocked_github_workflow_lifecycle_and_evidence(self):
        before_png = make_fake_png(16, 16)
        captured_exec_id = {"id": None}
        poll_states = iter(["queued", "in_progress", "completed"])
        staging = self.root / "staging"
        staging.mkdir()
        (staging / "tmp.txt").write_text("temp", encoding="utf-8")

        def runner(cmd, timeout=30.0):
            if cmd[:3] == ["gh", "auth", "status"]:
                return 0, "Logged in", "", False
            if cmd[:3] == ["gh", "repo", "view"]:
                return 0, json.dumps({"nameWithOwner": "ALternate-cloud/DroidLab", "isPrivate": False, "viewerPermission": "ADMIN"}), "", False
            if cmd[:3] == ["gh", "workflow", "list"]:
                return 0, json.dumps([{"name": "DroidLab execution backend", "path": ".github/workflows/droidlab-execute.yml", "state": "active"}]), "", False
            if cmd[:2] == ["gh", "api"]:
                return 0, json.dumps({"object": {"sha": self.rev}}), "", False
            if cmd[:3] == ["gh", "workflow", "run"]:
                for idx, arg in enumerate(cmd):
                    if arg == "-f" and cmd[idx + 1].startswith("execution_id="):
                        captured_exec_id["id"] = cmd[idx + 1].split("=", 1)[1]
                return 0, "", "", False
            if cmd[:3] == ["gh", "run", "list"]:
                eid = captured_exec_id["id"]
                return 0, json.dumps([
                    {"databaseId": 999000, "displayTitle": "DroidLab unrelated", "workflowName": "DroidLab execution backend", "headSha": self.rev, "status": "completed", "conclusion": "success", "url": "https://github.com/ALternate-cloud/DroidLab/actions/runs/999000"},
                    {"databaseId": 999001, "displayTitle": f"DroidLab {eid} · run · journey-fixture", "workflowName": "DroidLab execution backend", "headSha": self.rev, "status": "queued", "conclusion": "", "url": "https://github.com/ALternate-cloud/DroidLab/actions/runs/999001"},
                ]), "", False
            if cmd[:3] == ["gh", "run", "view"] and "--log" in cmd:
                report_bytes = json.dumps(
                    {
                        "schema_version": 1,
                        "execution_id": captured_exec_id["id"],
                        "project_id": "journey-fixture",
                        "workflow_revision": self.rev,
                        "actual_source_revision": self.rev,
                        "source_revision": self.rev,
                        "device": {"serial": "emulator-5554", "api": 35},
                        "events": [{"assertion": "DroidLab welcome", "passed": True}],
                        "status": "passed",
                        "install": "Success\n",
                        "launch": "Activity: org.droidlab.journey/.Main\n",
                        "emulator_process": {"exit_code": None},
                        "duration_seconds": 42.5,
                    }
                ).encode("utf-8")
                log_payload = (
                    _encode_log_block("report.json", report_bytes)
                    + _encode_log_block("emulator.txt", b"emulator ok\n")
                    + _encode_log_block("logcat.txt", b"logcat ok\n")
                    + _encode_log_block("before.png", before_png)
                )
                return 0, log_payload, "", False
            if cmd[:3] == ["gh", "run", "view"]:
                st = next(poll_states)
                eid = captured_exec_id["id"]
                return 0, json.dumps({
                    "databaseId": 999001,
                    "displayTitle": f"DroidLab {eid} · run · journey-fixture",
                    "workflowName": "DroidLab execution backend",
                    "status": st,
                    "conclusion": "success" if st == "completed" else "",
                    "url": "https://github.com/ALternate-cloud/DroidLab/actions/runs/999001",
                    "headSha": self.rev,
                }), "", False
            return 1, "", "unexpected command", False

        backend = GitHubActionsBackend(cmd_runner=runner, which_fn=lambda _n: "/usr/bin/gh", sleep_fn=lambda _s: None)
        req = {
            "project_id": "standalone-journey-fixture",
            "backend_id": "github-actions",
            "operation": "run",
            "project_source": "journey-fixture",
            "evidence_transport": "synthetic_fixture_log",
            "repository": self.repo_url,
            "revision": self.rev,
            "device": {"api": 35, "abi": "x86_64", "profile": "default"},
            "authorized": True,
        }
        exec_rec = backend.submit(req)
        exec_rec["local_staging_dir"] = str(staging)
        self.assertEqual(exec_rec["workflow_run_id"], "999001")
        self.assertEqual(backend.status(exec_rec)["status"], "queued")
        self.assertEqual(backend.status(exec_rec)["status"], "running")
        final_rec = backend.status(exec_rec)
        self.assertEqual(final_rec["status"], "succeeded")

        ev_res = backend.evidence(final_rec, dest_dir=self.root / "ev_out")
        manifest = ev_res["manifest"]
        schema = json.loads(EVIDENCE_SCHEMA.read_text(encoding="utf-8"))
        Draft202012Validator(schema).validate(manifest)
        self.assertEqual(manifest["status"], "succeeded")
        self.assertEqual(manifest["foreground_activity"], "org.droidlab.journey/.Main")
        self.assertEqual(len(manifest["screenshots"]), 1)

        cleanup = backend.cleanup(exec_rec)
        self.assertTrue(cleanup["succeeded"])
        self.assertFalse(staging.exists())

    def test_github_auth_network_permission_cancel_and_timeout_failures(self):
        # Auth failure with token redaction
        auth_backend = GitHubActionsBackend(
            cmd_runner=lambda _c, timeout=30.0: (1, "", "HTTP 401 authentication failed token=ghp_abc1234567890"),
            which_fn=lambda _n: "/usr/bin/gh",
        )
        with self.assertRaises(LabError) as auth_exc:
            auth_backend.verify_repository_and_workflow("ALternate-cloud/DroidLab", "droidlab-execute.yml")
        self.assertEqual(auth_exc.exception.code, "auth_failed")
        self.assertNotIn("ghp_abc1234567890", str(auth_exc.exception))

        # Network failure
        net_backend = GitHubActionsBackend(
            cmd_runner=lambda _c, timeout=30.0: (1, "", "Could not resolve host: api.github.com"),
            which_fn=lambda _n: "/usr/bin/gh",
        )
        with self.assertRaises(LabError) as net_exc:
            net_backend.verify_repository_and_workflow("ALternate-cloud/DroidLab", "droidlab-execute.yml")
        self.assertEqual(net_exc.exception.code, "network_error")

        # Permission restriction (READ only)
        perm_backend = GitHubActionsBackend(
            cmd_runner=lambda _c, timeout=30.0: (0, json.dumps({"nameWithOwner": "o/r", "isPrivate": False, "viewerPermission": "READ"}), ""),
            which_fn=lambda _n: "/usr/bin/gh",
        )
        with self.assertRaises(LabError) as perm_exc:
            perm_backend.verify_repository_and_workflow("o/r", "droidlab-execute.yml")
        self.assertEqual(perm_exc.exception.code, "permission_denied")

        # Wall-clock timeout triggers cancellation across separate invocations
        cancelled_calls = []
        base_dt = datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc)

        def timeout_runner(cmd, timeout=30.0):
            if cmd[:3] == ["gh", "run", "view"]:
                return 0, json.dumps({"databaseId": 55, "displayTitle": "DroidLab e1 · run", "status": "in_progress", "conclusion": ""}), ""
            if cmd[:3] == ["gh", "run", "cancel"]:
                cancelled_calls.append(cmd)
                return 0, "", ""
            return 0, "", ""

        t_backend = GitHubActionsBackend(
            cmd_runner=timeout_runner,
            which_fn=lambda _n: "/usr/bin/gh",
            now_fn=lambda: base_dt + timedelta(seconds=10),
        )
        rec = {
            "execution_id": "e1",
            "workflow_run_id": "55",
            "repo_slug": "ALternate-cloud/DroidLab",
            "created_at": base_dt.isoformat().replace("+00:00", "Z"),
            "timeout_ms": 5000,
        }
        timed_out = t_backend.status(rec)
        self.assertEqual(timed_out["status"], "timed_out")
        self.assertEqual(len(cancelled_calls), 1)

    def test_gradle_discovery_and_build_output_discovery(self):
        fixture = ROOT / "fixtures" / "native" / "gradle-hello"
        info = discover_gradle_project(fixture)
        self.assertTrue(info["wrapper_valid"])
        self.assertEqual(info["modules"][0]["module"], ":app")
        self.assertEqual(info["modules"][0]["package"], "org.droidlab.gradlehello")
        self.assertIn("debug", info["modules"][0]["variants"])
        plan = build_gradle_plan(fixture)
        self.assertEqual(plan["task"], ":app:assembleDebug")

        # Copy fixture to temp dir and simulate built APK discovery without running gradlew
        import shutil
        proj = self.root / "gradle-hello"
        shutil.copytree(fixture, proj)

        def build_and_emit_apk(cmd, cwd, timeout=600.0):
            apk_out = proj / "app" / "build" / "outputs" / "apk" / "debug" / "app-debug.apk"
            apk_out.parent.mkdir(parents=True)
            self._build_real_apk(apk_out)
            return 0, f"BUILD SUCCESSFUL: {cmd}", False

        build_res = run_gradle_build(proj, cmd_runner=build_and_emit_apk)
        apk_out = proj / "app" / "build" / "outputs" / "apk" / "debug" / "app-debug.apk"
        self.assertEqual(build_res["status"], "succeeded")
        self.assertEqual(build_res["primary_apk"]["package"], "org.droidlab.fixture")
        self.assertEqual(build_res["primary_apk"]["sha256"], hashlib.sha256(apk_out.read_bytes()).hexdigest())
        self.assertEqual(len(discover_built_apks(proj, "app", "debug")), 1)

    def test_apk_validation_checksum_abi_and_sdk_checks(self):
        # Invalid APK
        bad = self.root / "bad.apk"
        bad.write_bytes(b"not an apk")
        with self.assertRaises(LabError) as bad_ctx:
            validate_apk_for_execution(bad)
        self.assertEqual(bad_ctx.exception.code, "invalid_apk")

        # Universal real APK passes x86_64 API 35, fails checksum mismatch, fails API 21
        univ = self._build_real_apk(self.root / "univ.apk")
        meta = validate_apk_for_execution(univ, target_api=35, target_abi="x86_64")
        self.assertEqual(meta["abi_mode"], "universal")
        with self.assertRaises(LabError) as csum_ctx:
            validate_apk_for_execution(univ, expected_sha256="0" * 64)
        self.assertEqual(csum_ctx.exception.code, "checksum_mismatch")
        with self.assertRaises(LabError) as sdk_ctx:
            validate_apk_for_execution(univ, target_api=21, target_abi="x86_64")
        self.assertEqual(sdk_ctx.exception.code, "incompatible_sdk")

        # ARM-only native APK rejected on x86_64
        arm_apk = self._build_real_apk(self.root / "arm.apk", {"lib/arm64-v8a/libnative.so": b"\x7fELF"})
        self.assertEqual(inspect_apk_abis(arm_apk), ["arm64-v8a"])
        with self.assertRaises(LabError) as abi_ctx:
            validate_apk_for_execution(arm_apk, target_api=35, target_abi="x86_64")
        self.assertEqual(abi_ctx.exception.code, "incompatible_abi")
        self.assertTrue(validate_apk_for_execution(arm_apk, target_api=35, target_abi="arm64-v8a")["abi_compatible"])

    def test_apk_runner_ui_selector_and_cleanup_failure_reporting(self):
        apk_path = self._build_real_apk(self.root / "runnable.apk")
        meta = validate_apk_for_execution(apk_path, target_api=35, target_abi="x86_64")
        png = make_fake_png(8, 8)
        steps = [
            {"action": "assert", "selector": {"text": "DroidLab welcome"}},
            {"action": "input", "selector": {"content_desc": "Name"}, "text": "Ada"},
            {"action": "tap", "selector": {"text": "Continue", "ignore_case": True}},
        ]

        def ok_adb(*args):
            if args[:2] == ("install", "-r"):
                return b"Success\n"
            if args[:3] == ("shell", "cmd", "package"):
                return b"org.droidlab.fixture/.MainActivity\n"
            if args[:3] == ("shell", "am", "start"):
                return b"Status: ok\n"
            if args[:2] == ("shell", "pidof"):
                return b"2222\n"
            if args[:2] == ("shell", "dumpsys"):
                if args[2] == "input_method":
                    return b"mInputShown=false\n"
                return b"mCurrentFocus=Window{1 u0 org.droidlab.fixture/.MainActivity}\n"
            if args == ("exec-out", "cat", "/sdcard/window.xml"):
                return make_ui_xml("DroidLab welcome", content_descs=("Name",), button_texts=("CONTINUE",))
            if args == ("exec-out", "screencap", "-p"):
                return png
            if args[:1] == ("logcat",):
                return b"logcat line\n"
            return b""

        res = execute_apk_journey(meta, "emulator-5554", ok_adb, out_dir=self.root / "apk_run", steps=steps)
        self.assertEqual(res["status"], "succeeded")
        self.assertTrue(res["cleanup"]["succeeded"])
        self.assertEqual(len(res["screenshots"]), 2)

        # Cleanup failure when force-stop fails
        def failing_cleanup_adb(*args):
            if args[:3] == ("shell", "am", "force-stop"):
                raise OSError("device disconnected during cleanup")
            return ok_adb(*args)

        res_clean_fail = execute_apk_journey(meta, "emulator-5554", failing_cleanup_adb, out_dir=self.root / "apk_clean_fail")
        self.assertFalse(res_clean_fail["cleanup"]["succeeded"])
        self.assertIn("force-stop", res_clean_fail["cleanup"]["errors"][0])

    def test_evidence_schema_transport_limits_and_corrupted_png_rejection(self):
        schema = json.loads(EVIDENCE_SCHEMA.read_text(encoding="utf-8"))
        manifest = build_evidence_manifest(
            execution_id="ex-1",
            project_id="proj-1",
            source_revision=self.rev,
            backend_id="github-actions",
            status="dry_run",
        )
        Draft202012Validator(schema).validate(manifest)

        # Disabled artifact transport refuses cleanly
        with self.assertRaises(LabError) as art_ctx:
            DisabledArtifactTransport().retrieve({}, self.root / "art")
        self.assertEqual(art_ctx.exception.code, "artifact_uploads_disabled")

        # BoundedLogTransport blocks PNGs for non-fixture project_id
        transport = BoundedLogTransport()
        png = make_fake_png(8, 8)
        decoded_blocked = transport.retrieve(
            {"log_text": _encode_log_block("before.png", png), "project_id": "personal-app", "allow_fixture_screenshots": True},
            self.root / "blocked_ss",
        )
        self.assertNotIn("before.png", decoded_blocked["files"])
        self.assertTrue(decoded_blocked["skipped"])

        # Oversized screenshot (> 200 KiB) skipped gracefully
        big_png = make_fake_png(8, 8, extra_bytes=MAX_BOUNDED_SCREENSHOT_BYTES + 1024)
        decoded_big = transport.retrieve(
            {"log_text": _encode_log_block("before.png", big_png), "project_id": "standalone-journey-fixture", "allow_fixture_screenshots": True},
            self.root / "big_ss",
        )
        self.assertNotIn("before.png", decoded_big["files"])

        # Corrupted PNG bytes rejected even with matching SHA-256
        bad_png = b"\x89PNG\r\n\x1a\ncorrupt-payload"
        with self.assertRaises(LabError) as corrupt_ctx:
            transport.retrieve(
                {"log_text": _encode_log_block("before.png", bad_png), "project_id": "standalone-journey-fixture", "allow_fixture_screenshots": True},
                self.root / "corrupt_ss",
            )
        self.assertEqual(corrupt_ctx.exception.code, "corrupted_screenshot")

        # LocalDirectoryTransport skips symlinks
        src_dir = self.root / "src_ev"
        src_dir.mkdir()
        (src_dir / "note.txt").write_text("ok", encoding="utf-8")
        (src_dir / "link.txt").symlink_to(src_dir / "note.txt")
        local_res = LocalDirectoryTransport().retrieve({"source_dir": str(src_dir)}, self.root / "dst_ev")
        self.assertEqual(set(local_res["files"]), {"note.txt"})

    def test_sqlite_v1_migration_and_project_isolation(self):
        # Create a Phase 1 user_version=1 DB
        v1_state = self.root / "v1_state"
        v1_state.mkdir(mode=0o700)
        db_path = v1_state / "projects.sqlite3"
        con1 = sqlite3.connect(db_path)
        con1.execute("CREATE TABLE projects (id TEXT PRIMARY KEY, origin TEXT UNIQUE, record TEXT NOT NULL)")
        con1.execute("INSERT INTO projects VALUES ('p-old', 'path:/old', '{\"id\":\"p-old\"}')")
        con1.execute("PRAGMA user_version = 1")
        con1.commit()
        con1.close()

        con2 = connect(v1_state)
        self.addCleanup(con2.close)
        self.assertEqual(con2.execute("PRAGMA user_version").fetchone()[0], 2)
        self.assertEqual(con2.execute("SELECT id FROM projects").fetchone()[0], "p-old")
        save_execution(con2, {"execution_id": "e1", "project_id": "p-old", "backend_id": "github-actions", "operation": "build", "status": "dry_run", "created_at": "2026-12-03T00:00:00Z"})
        save_execution(con2, {"execution_id": "e2", "project_id": "p-other", "backend_id": "github-actions", "operation": "run", "status": "dry_run", "created_at": "2026-12-03T00:00:00Z"})
        self.assertEqual([e["execution_id"] for e in list_executions(con2, "p-old")], ["e1"])
        self.assertEqual(get_execution(con2, "e2")["project_id"], "p-other")

    def test_cli_phase2b_dry_runs_and_safety_gates(self):
        def cli(*args, success=True, fmt="json"):
            proc = subprocess.run(
                [sys.executable, "-m", "droidlab", "--state", str(self.state), "--format", fmt, *map(str, args)],
                cwd=ROOT,
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode == 0, success, proc.stdout + proc.stderr)
            return json.loads(proc.stdout) if fmt == "json" else proc.stdout

        # Backward compatibility: Phase 1 capabilities() unchanged
        caps_v1 = cli("capabilities")
        self.assertEqual(caps_v1["data"]["mode"], "inspection_only")

        # Backend capability discovery
        caps_gh = cli("capabilities", "--backend", "github-actions")
        self.assertEqual(caps_gh["data"]["backend_id"], "github-actions")
        self.assertFalse(caps_gh["data"]["capabilities"]["transports"]["github_artifacts"])

        # Import Gradle fixture and run build/run dry-run + status + text format
        proj = cli("import", str(ROOT / "fixtures/native/gradle-hello"))["data"]
        # Without --authorize or --dry-run -> fails authorization_required
        unauth = cli("build", proj["id"], "--backend", "github-actions", "--repository", self.repo_url, "--revision", self.rev, success=False)
        self.assertEqual(unauth["error"]["code"], "authorization_required")

        build_dry = cli("build", proj["id"], "--backend", "github-actions", "--repository", self.repo_url, "--revision", self.rev, "--dry-run")["data"]
        self.assertEqual(build_dry["status"], "dry_run")
        self.assertEqual(build_dry["gradle_plan"]["task"], ":app:assembleDebug")

        run_dry = cli("run", proj["id"], "--backend", "github-actions", "--repository", self.repo_url, "--revision", self.rev, "--dry-run")["data"]
        self.assertEqual(run_dry["status"], "dry_run")
        status_out = cli("status", run_dry["execution_id"], fmt="text")
        self.assertIn("status: dry_run", status_out)
        logs_out = cli("logs", run_dry["execution_id"])["data"]
        self.assertTrue(logs_out["dry_run"])
        ev_fail = cli("evidence", run_dry["execution_id"], success=False)
        self.assertEqual(ev_fail["error"]["code"], "no_evidence")
        cancel_dry = cli("cancel", run_dry["execution_id"])["data"]
        self.assertEqual(cancel_dry["status"], "cancelled")

        # Private/local APK blocked from public github-actions transfer
        apk = self._build_real_apk(self.root / "local.apk")
        apk_proj = cli("import", str(apk))["data"]
        blocked = cli("run", apk_proj["id"], "--backend", "github-actions", "--dry-run", success=False)
        self.assertEqual(blocked["error"]["code"], "unsafe_transfer")
