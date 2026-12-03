"""Integration and hardening regression tests for Phase 2B review gaps."""
import contextlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from droidlab.apk_runner import load_approved_synthetic_apk_provenance, validate_apk_transfer
from droidlab.backends import validate_execution_request
from droidlab.errors import LabError
from droidlab.evidence import BoundedLogTransport, manifest_from_decoded_files
from droidlab.github_backend import GitHubActionsBackend
from droidlab.gradle import build_gradle_plan, discover_built_apks, run_gradle_build, validate_gradle_wrapper
from droidlab.proc import run_bounded_command
from droidlab import store
from tests.test_cloud_proof import make_fake_png
from tests.test_phase2b import _encode_log_block
from tools import cloud_execute as ce
from tools import proof_journey as pj

ROOT = Path(__file__).resolve().parents[1]


class Phase2BIntegrationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo_url = "https://github.com/ALternate-cloud/DroidLab"
        self.rev = "846564f446be221b46c8f32217252b28bab49acf"

    def _copy_gradle_fixture(self, name: str = "gradle") -> Path:
        dest = self.root / name
        shutil.copytree(ROOT / "fixtures" / "native" / "gradle-hello", dest)
        return dest

    def test_placeholder_missing_jar_and_invalid_wrapper_config_rejected(self):
        proj = self._copy_gradle_fixture()
        validate_gradle_wrapper(proj)

        # Placeholder gradlew
        (proj / "gradlew").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        with self.assertRaises(LabError) as stub_ctx:
            validate_gradle_wrapper(proj)
        self.assertEqual(stub_ctx.exception.code, "invalid_wrapper")

        # Restore gradlew, remove gradle-wrapper.jar
        shutil.copyfile(ROOT / "fixtures/native/gradle-hello/gradlew", proj / "gradlew")
        (proj / "gradlew").chmod(0o755)
        (proj / "gradle/wrapper/gradle-wrapper.jar").unlink()
        with self.assertRaises(LabError) as jar_ctx:
            validate_gradle_wrapper(proj)
        self.assertEqual(jar_ctx.exception.code, "invalid_wrapper")

        # Restore jar, remove distributionUrl
        shutil.copyfile(
            ROOT / "fixtures/native/gradle-hello/gradle/wrapper/gradle-wrapper.jar",
            proj / "gradle/wrapper/gradle-wrapper.jar",
        )
        (proj / "gradle/wrapper/gradle-wrapper.properties").write_text("networkTimeout=10000\n", encoding="utf-8")
        with self.assertRaises(LabError) as prop_ctx:
            validate_gradle_wrapper(proj)
        self.assertEqual(prop_ctx.exception.code, "invalid_wrapper")

    def test_multiple_gradle_modules_and_stale_apk_rejection(self):
        proj = self._copy_gradle_fixture("multi")
        (proj / "settings.gradle.kts").write_text('include(":app", ":wear")\n', encoding="utf-8")
        shutil.copytree(proj / "app", proj / "wear")
        with self.assertRaises(LabError) as amb_ctx:
            build_gradle_plan(proj)
        self.assertEqual(amb_ctx.exception.code, "ambiguous_module")
        plan = build_gradle_plan(proj, module=":wear", variant="debug")
        self.assertEqual(plan["task"], ":wear:assembleDebug")

        # Stale APK created before build start is rejected
        stale_apk = proj / "app/build/outputs/apk/debug/app-debug.apk"
        stale_apk.parent.mkdir(parents=True)
        stale_apk.write_bytes(b"stale")
        with self.assertRaises(LabError) as stale_ctx:
            discover_built_apks(proj, "app", "debug", min_mtime_ns=stale_apk.stat().st_mtime_ns + 1_000_000_000)
        self.assertEqual(stale_ctx.exception.code, "stale_build_output")

    def test_revision_mismatch_and_branch_movement_fail_closed(self):
        other_sha = "1" * 40
        with self.assertRaises(LabError) as rev_ctx:
            ce.verify_checked_out_revision(ROOT, other_sha, run_cmd=lambda _c, cwd: (0, self.rev + "\n"))
        self.assertEqual(rev_ctx.exception.code, "revision_mismatch")

        # Evidence manifest rejects revision mismatch even if workflow succeeded on moved branch
        report_bytes = json.dumps({
            "schema_version": 1,
            "execution_id": "exec-1",
            "actual_source_revision": other_sha,
            "status": "passed",
        }).encode("utf-8")
        decoded = BoundedLogTransport().retrieve(
            {"log_text": _encode_log_block("report.json", report_bytes), "project_id": "gradle-hello"},
            self.root / "ev_rev",
        )
        with self.assertRaises(LabError) as ev_rev_ctx:
            manifest_from_decoded_files(
                execution_id="exec-1",
                project_id="gradle-hello",
                backend_id="github-actions",
                workflow_run_id="123",
                decoded=decoded,
                source_revision=self.rev,
            )
        self.assertEqual(ev_rev_ctx.exception.code, "revision_mismatch")

    def test_stale_runs_concurrent_delayed_ambiguous_and_cancel_protection(self):
        dispatched_ids: list[str] = []
        list_calls = {"n": 0}

        def delayed_runner(cmd, timeout=30.0):
            if cmd[:3] == ["gh", "auth", "status"]:
                return 0, "ok", "", False
            if cmd[:3] == ["gh", "repo", "view"]:
                return 0, json.dumps({"nameWithOwner": "ALternate-cloud/DroidLab", "isPrivate": False, "viewerPermission": "ADMIN"}), "", False
            if cmd[:3] == ["gh", "workflow", "list"]:
                return 0, json.dumps([{"name": "DroidLab", "path": ".github/workflows/droidlab-execute.yml", "state": "active"}]), "", False
            if cmd[:2] == ["gh", "api"]:
                return 0, json.dumps({"object": {"sha": self.rev}}), "", False
            if cmd[:3] == ["gh", "workflow", "run"]:
                for i, a in enumerate(cmd):
                    if a == "-f" and cmd[i + 1].startswith("execution_id="):
                        dispatched_ids.append(cmd[i + 1].split("=", 1)[1])
                return 0, "", "", False
            if cmd[:3] == ["gh", "run", "list"]:
                list_calls["n"] += 1
                eid = dispatched_ids[-1]
                # Attempt 1 returns only stale/unrelated runs (must NOT fall back to runs[0]!)
                if list_calls["n"] == 1:
                    return 0, json.dumps([
                        {"databaseId": 100, "displayTitle": "DroidLab old-id · run", "headSha": self.rev, "status": "completed", "conclusion": "success", "url": "https://ex/100"}
                    ]), "", False
                # Attempt 2 sees concurrent runs and near-matches; selects only exact execution_id+title+repo+headSha match
                return 0, json.dumps([
                    {"databaseId": 101, "displayTitle": "DroidLab other-concurrent · build · gradle-hello", "workflowName": "DroidLab", "headSha": self.rev, "status": "queued", "conclusion": "", "url": "https://github.com/ALternate-cloud/DroidLab/actions/runs/101"},
                    {"databaseId": 103, "displayTitle": f"DroidLab {eid} · build · gradle-hello", "workflowName": "DroidLab", "headSha": "2" * 40, "status": "queued", "conclusion": "", "url": "https://github.com/ALternate-cloud/DroidLab/actions/runs/103"},
                    {"databaseId": 104, "displayTitle": f"DroidLab {eid} · build · gradle-hello", "workflowName": "DroidLab", "headSha": self.rev, "status": "queued", "conclusion": "", "url": "https://github.com/OtherOwner/DroidLab/actions/runs/104"},
                    {"databaseId": 102, "displayTitle": f"DroidLab {eid} · build · gradle-hello", "workflowName": "DroidLab", "headSha": self.rev, "status": "queued", "conclusion": "", "url": "https://github.com/ALternate-cloud/DroidLab/actions/runs/102"},
                ]), "", False
            return 1, "", "err", False

        backend = GitHubActionsBackend(
            cmd_runner=delayed_runner,
            which_fn=lambda _n: "/usr/bin/gh",
            correlation_attempts=2,
            sleep_fn=lambda _s: None,
        )
        rec = backend.submit({
            "project_id": "p1",
            "backend_id": "github-actions",
            "operation": "build",
            "project_source": "gradle-hello",
            "repository": self.repo_url,
            "revision": self.rev,
            "authorized": True,
        })
        self.assertEqual(rec["workflow_run_id"], "102")
        self.assertEqual(len(dispatched_ids), 1)  # Never re-dispatched

        # When visibility never appears during submit -> pending_correlation, and cancel refuses to touch unrelated runs!
        cancelled_runs = []

        def pending_runner(cmd, timeout=30.0):
            if cmd[:3] == ["gh", "run", "list"]:
                return 0, json.dumps([
                    {"databaseId": 777, "displayTitle": "DroidLab unrelated · run", "headSha": self.rev, "status": "in_progress", "conclusion": "", "url": "https://ex/777"}
                ]), "", False
            if cmd[:3] == ["gh", "run", "cancel"]:
                cancelled_runs.append(cmd)
                return 0, "", "", False
            return delayed_runner(cmd, timeout)

        p_backend = GitHubActionsBackend(
            cmd_runner=pending_runner,
            which_fn=lambda _n: "/usr/bin/gh",
            correlation_attempts=1,
            sleep_fn=lambda _s: None,
        )
        pending_rec = p_backend.submit({
            "project_id": "p1",
            "backend_id": "github-actions",
            "operation": "build",
            "project_source": "gradle-hello",
            "repository": self.repo_url,
            "revision": self.rev,
            "authorized": True,
        })
        self.assertEqual(pending_rec["status"], "pending_correlation")
        self.assertIsNone(pending_rec["workflow_run_id"])
        with self.assertRaises(LabError) as cancel_err:
            p_backend.cancel(pending_rec)
        self.assertEqual(cancel_err.exception.code, "correlation_pending")
        self.assertEqual(cancelled_runs, [])

        # Ambiguous runs -> raises ambiguous_run and refuses to cancel
        def amb_runner(cmd, timeout=30.0):
            if cmd[:3] == ["gh", "run", "list"]:
                eid = pending_rec["execution_id"]
                title = p_backend.expected_run_title(eid, "build", "gradle-hello")
                return 0, json.dumps([
                    {"databaseId": 801, "displayTitle": title, "workflowName": "DroidLab", "headSha": self.rev, "url": "https://github.com/ALternate-cloud/DroidLab/actions/runs/801", "status": "queued"},
                    {"databaseId": 802, "displayTitle": title, "workflowName": "DroidLab", "headSha": self.rev, "url": "https://github.com/ALternate-cloud/DroidLab/actions/runs/802", "status": "queued"},
                ]), "", False
            return 0, "", "", False

        a_backend = GitHubActionsBackend(cmd_runner=amb_runner, which_fn=lambda _n: "/usr/bin/gh")
        with self.assertRaises(LabError) as amb_ctx:
            a_backend.cancel(pending_rec)
        self.assertEqual(amb_ctx.exception.code, "ambiguous_run")

    def test_confirmed_cancellation_lifecycle(self):
        def cancel_runner(cmd, timeout=30.0):
            if cmd[:3] == ["gh", "run", "cancel"]:
                return 0, "", "", False
            if cmd[:3] == ["gh", "run", "view"]:
                return 0, json.dumps({"status": "completed", "conclusion": "cancelled", "url": "https://ex/55"}), "", False
            return 1, "", "bad", False

        backend = GitHubActionsBackend(cmd_runner=cancel_runner, which_fn=lambda _n: "/usr/bin/gh")
        res = backend.cancel({"execution_id": "e55", "workflow_run_id": "55", "repo_slug": "ALternate-cloud/DroidLab"})
        self.assertEqual(res["status"], "cancelled")

    def test_strict_authorization_types_and_unsupported_devices(self):
        for bad_auth in ("false", "true", 1, 0, "yes"):
            with self.assertRaises(LabError) as ctx:
                validate_execution_request({
                    "project_id": "p1",
                    "backend_id": "github-actions",
                    "operation": "build",
                    "authorized": bad_auth,
                })
            self.assertEqual(ctx.exception.code, "invalid_request")

        backend = GitHubActionsBackend()
        for bad_dev in (
            {"api": 34, "abi": "x86_64", "profile": "default"},
            {"api": 35, "abi": "arm64-v8a", "profile": "default"},
            {"api": 35, "abi": "x86_64", "profile": "tablet"},
        ):
            with self.assertRaises(LabError) as dev_ctx:
                backend.validate_request({
                    "project_id": "p1",
                    "backend_id": "github-actions",
                    "operation": "run",
                    "project_source": "gradle-hello",
                    "repository": self.repo_url,
                    "revision": self.rev,
                    "device": bad_dev,
                })
            self.assertEqual(dev_ctx.exception.code, "unsupported_device")

    def test_workflow_input_routing_and_screenshot_provenance_restrictions(self):
        backend = GitHubActionsBackend()
        dry = backend.submit({
            "project_id": "p1",
            "backend_id": "github-actions",
            "operation": "run",
            "project_source": "gradle-hello",
            "module": ":app",
            "variant": "debug",
            "repository": self.repo_url,
            "revision": self.rev,
            "device": {"api": 35, "abi": "x86_64", "profile": "default"},
            "dry_run": True,
        })
        cmd = dry["plan"]["dispatch_command"]
        self.assertIn("droidlab-execute.yml", cmd)
        self.assertIn(f"execution_id={dry['execution_id']}", cmd)
        self.assertIn("operation=run", cmd)
        self.assertIn("project_source=gradle-hello", cmd)
        self.assertIn(f"expected_source_revision={self.rev}", cmd)
        self.assertIn("gradle_module=:app", cmd)
        self.assertIn("build_variant=debug", cmd)

        # Untrusted project_source cannot extract screenshots
        png = make_fake_png(8, 8)
        decoded = BoundedLogTransport().retrieve(
            {
                "log_text": _encode_log_block("before.png", png),
                "project_id": "custom-user-app",
                "project_source": "custom-user-app",
                "allow_fixture_screenshots": True,
            },
            self.root / "untrusted_ss",
        )
        self.assertNotIn("before.png", decoded["files"])

    def test_bounded_subprocess_memory_and_accurate_log_truncation(self):
        rc, out, err, truncated = run_bounded_command(
            [sys.executable, "-c", "import sys; sys.stdout.write('A' * 50000); sys.stdout.flush()"],
            timeout=5.0,
            max_bytes=1024,
        )
        self.assertTrue(truncated)
        self.assertEqual(len(out.encode("utf-8")), 1024)

        backend = GitHubActionsBackend(
            cmd_runner=lambda cmd, timeout=60.0: (0, "L" * 1024, "", True),
            which_fn=lambda _n: "/usr/bin/gh",
        )
        log_res = backend.logs({
            "execution_id": "e1",
            "workflow_run_id": "42",
            "repo_slug": "ALternate-cloud/DroidLab",
        })
        self.assertTrue(log_res["truncated"])

    def test_independent_synthetic_apk_fixture_without_gradle_build(self):
        prov = load_approved_synthetic_apk_provenance()
        self.assertIsNotNone(prov)
        apk_path = ROOT / prov["apk_path"]
        self.assertTrue(apk_path.is_file())
        # CLI import + run dry-run routes synthetic-apk without Gradle build
        state = self.root / "syn_state"

        def cli(*args):
            p = subprocess.run(
                [sys.executable, "-m", "droidlab", "--state", str(state), *args],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=True,
            )
            return json.loads(p.stdout)["data"]

        proj = cli("import", str(apk_path))
        transfer = validate_apk_transfer(proj, "github-actions")
        self.assertEqual(transfer["mode"], "approved_synthetic_apk_fixture")
        dry = cli(
            "run", proj["id"],
            "--backend", "github-actions",
            "--repository", self.repo_url,
            "--revision", self.rev,
            "--dry-run",
        )
        self.assertEqual(dry["project_source"], "synthetic-apk")
        self.assertNotIn("gradle_plan", dry)
        self.assertIn("project_source=synthetic-apk", dry["plan"]["dispatch_command"])

    def test_run6_preflight_final_integration_checks(self):
        # 1. Legacy incompatible workflow is rejected by reusable backend
        backend = GitHubActionsBackend()
        with self.assertRaises(LabError) as wf_ctx:
            backend.validate_request({
                "project_id": "p1",
                "backend_id": "github-actions",
                "operation": "run",
                "project_source": "gradle-hello",
                "repository": self.repo_url,
                "revision": self.rev,
                "workflow": "android-proof.yml",
                "device": {"api": 35, "abi": "x86_64", "profile": "default"},
            })
        self.assertEqual(wf_ctx.exception.code, "unapproved_workflow")

        # 2. Branch movement between approval and dispatch fails closed with branch_moved
        moved_sha = "f" * 40
        moved_backend = GitHubActionsBackend(
            cmd_runner=lambda cmd, timeout=30.0: (
                (0, "ok", "", False) if cmd[:3] == ["gh", "auth", "status"]
                else (0, json.dumps({"nameWithOwner": "ALternate-cloud/DroidLab", "isPrivate": False, "viewerPermission": "ADMIN"}), "", False) if cmd[:3] == ["gh", "repo", "view"]
                else (0, json.dumps([{"name": "DroidLab", "path": ".github/workflows/droidlab-execute.yml", "state": "active"}]), "", False) if cmd[:3] == ["gh", "workflow", "list"]
                else (0, json.dumps({"object": {"sha": moved_sha}}), "", False) if cmd[:2] == ["gh", "api"]
                else (1, "", "unexpected", False)
            ),
            which_fn=lambda _n: "/usr/bin/gh",
        )
        with self.assertRaises(LabError) as bm_ctx:
            moved_backend.submit({
                "project_id": "p1",
                "backend_id": "github-actions",
                "operation": "build",
                "project_source": "gradle-hello",
                "repository": self.repo_url,
                "revision": self.rev,
                "authorized": True,
            })
        self.assertEqual(bm_ctx.exception.code, "branch_moved")

        # 3. Workflow revision mismatch fails closed in cloud_execute entrypoint
        wf_req = ce.ExecuteRequest(
            execution_id="exec-wf-check",
            operation="build",
            project_source="gradle-hello",
            expected_source_revision=self.rev,
            workflow_revision="0" * 40,
            expected_workflow_revision=self.rev,
            out_dir=self.root / "wf_out",
        )
        with contextlib.redirect_stdout(io.StringIO()):
            rc, wf_report = ce.execute_request(wf_req, work_dir=self.root / "wf_work")
        self.assertEqual(rc, 1)
        self.assertEqual(wf_report["failure"]["category"], "revision_mismatch")

        # 4. Execution record preserved when dispatch succeeds but correlation is interrupted
        con = store.connect(self.root / "state")
        try:
            proj = store.save(
                con,
                str(ROOT / "fixtures" / "native" / "gradle-hello"),
                {"kind": "native", "path": str(ROOT / "fixtures" / "native" / "gradle-hello")},
                "android",
                {"modules": [":app"]},
                {},
            )

            def crash_correlate_runner(cmd, timeout=30.0):
                if cmd[:3] == ["gh", "auth", "status"]:
                    return 0, "ok", "", False
                if cmd[:3] == ["gh", "repo", "view"]:
                    return 0, json.dumps({"nameWithOwner": "ALternate-cloud/DroidLab", "isPrivate": False, "viewerPermission": "ADMIN"}), "", False
                if cmd[:3] == ["gh", "workflow", "list"]:
                    return 0, json.dumps([{"name": "DroidLab", "path": ".github/workflows/droidlab-execute.yml", "state": "active"}]), "", False
                if cmd[:2] == ["gh", "api"]:
                    return 0, json.dumps({"object": {"sha": self.rev}}), "", False
                if cmd[:3] == ["gh", "workflow", "run"]:
                    return 0, "", "", False
                raise RuntimeError("interrupted after dispatch")

            corr_backend = GitHubActionsBackend(cmd_runner=crash_correlate_runner, which_fn=lambda _n: "/usr/bin/gh")
            with self.assertRaises(RuntimeError):
                corr_backend.submit(
                    {
                        "project_id": proj["id"],
                        "backend_id": "github-actions",
                        "operation": "build",
                        "project_source": "gradle-hello",
                        "repository": self.repo_url,
                        "revision": self.rev,
                        "authorized": True,
                    },
                    on_dispatched=lambda rec: store.save_execution(con, rec),
                )
            persisted = store.list_executions(con, proj["id"])
            self.assertEqual(len(persisted), 1)
            self.assertEqual(persisted[0]["status"], "pending_correlation")
        finally:
            con.close()

        # 5. Missing Android SDK platform/build-tools fails BEFORE Gradle build
        missing_sdk = self.root / "incomplete_sdk"
        missing_sdk.mkdir()
        with self.assertRaises(LabError) as sdk_ctx:
            ce._ensure_android_sdk_build_tools(missing_sdk, auto_install=False)
        self.assertEqual(sdk_ctx.exception.code, "missing_sdk_tool")

        # 6. Wrapper checksum and application source completeness enforced
        bad_proj = self._copy_gradle_fixture("missing_sha")
        props = bad_proj / "gradle" / "wrapper" / "gradle-wrapper.properties"
        props.write_text("distributionUrl=https\\://services.gradle.org/distributions/gradle-8.9-bin.zip\n", encoding="utf-8")
        with self.assertRaises(LabError) as w_ctx:
            validate_gradle_wrapper(bad_proj)
        self.assertEqual(w_ctx.exception.code, "invalid_wrapper")

        no_src_proj = self._copy_gradle_fixture("no_src")
        shutil.rmtree(no_src_proj / "app" / "src" / "main" / "java")
        with self.assertRaises(LabError) as s_ctx:
            build_gradle_plan(no_src_proj, module=":app", variant="debug")
        self.assertEqual(s_ctx.exception.code, "invalid_project")

        # 7. Preflight rejects empty/broken ldd output or failed -accel-check
        sdk = self.root / "pf_sdk"
        for sub in ("platforms/android-35", "build-tools/35.0.0", "platform-tools", "emulator", "cmdline-tools", "system-images/android-35/google_apis/x86_64"):
            (sdk / sub).mkdir(parents=True, exist_ok=True)
        (sdk / "platforms/android-35/android.jar").write_text("jar", encoding="utf-8")
        (sdk / "system-images/android-35/google_apis/x86_64/source.properties").write_text("Pkg.Revision=1\n", encoding="utf-8")
        kvm = self.root / "pf_kvm"
        kvm.write_text("", encoding="utf-8")
        kvm.chmod(0o666)
        proc_root = self.root / "pf_proc"
        proc_root.mkdir()
        (proc_root / "meminfo").write_text("MemAvailable: 10000000 kB\n", encoding="utf-8")
        avd_home = self.root / "pf_avd"
        avd_home.mkdir()
        (avd_home / "proof.ini").write_text("path=x\n", encoding="utf-8")
        (avd_home / "proof.avd").mkdir()
        bad_diag = {
            "qemu_dependencies": {"qemu_binary": "/sdk/qemu", "missing_libraries": [], "ldd_sample": ""},
            "emulator_version": {"returncode": 1, "output": ""},
            "avd_visibility": {"avd_home": str(avd_home), "ini_exists": True, "avd_dir_exists": True, "emulator_list_avds": []},
            "system_image": {"source_properties": "ok"},
            "kvm": {"exists": True, "readable": True, "writable": True},
            "accel_check": {"returncode": 0, "output": "accel not supported"},
            "memory": {"MemAvailable_kB": 10000000},
            "disk": {"/tmp": {"free_bytes": 10_000_000_000}, str(sdk): {"free_bytes": 10_000_000_000}},
        }
        pf = pj.run_preflight(
            pj.ProofConfig(android_home=sdk, avd_home=avd_home, kvm_path=kvm, proc_root=proc_root, min_free_disk_bytes=1),
            host_diag=bad_diag,
            adb_global_fn=lambda *_a: b"List of devices attached\n",
            which_fn=lambda _n: "/usr/bin/tool",
        )
        self.assertFalse(pf["passed"])
        self.assertIn("native_libraries", pf["failed_checks"])
        self.assertIn("kvm", pf["failed_checks"])
        self.assertIn("avd_visibility", pf["failed_checks"])
