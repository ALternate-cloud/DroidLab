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
from unittest import mock
import zipfile

from droidlab.apk_runner import (
    execute_apk_journey,
    load_approved_synthetic_apk_provenance,
    validate_apk_for_execution,
    validate_apk_transfer,
    verify_apk_signature,
)
from droidlab.backends import validate_execution_request
from droidlab.errors import LabError
from droidlab.evidence import BoundedLogTransport, export_evidence_zip, manifest_from_decoded_files
from droidlab.github_backend import GitHubActionsBackend
from droidlab.gradle import build_gradle_plan, discover_built_apks, run_gradle_build, validate_gradle_wrapper
from droidlab.proc import run_bounded_command
from droidlab import store
from droidlab.ui import (
    AmbiguousElementError,
    Selector,
    parse_hierarchy,
    require_foreground_package,
    select_node,
)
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

    def test_run7_duplicate_text_resource_id_and_strict_ambiguity(self):
        # Verify gradle-hello defines hello_message resource ID and assigns it in MainActivity
        ids_xml = (ROOT / "fixtures" / "native" / "gradle-hello" / "app" / "src" / "main" / "res" / "values" / "ids.xml").read_text(encoding="utf-8")
        self.assertIn('name="hello_message"', ids_xml)
        main_java = (ROOT / "fixtures" / "native" / "gradle-hello" / "app" / "src" / "main" / "java" / "org" / "droidlab" / "gradlehello" / "MainActivity.java").read_text(encoding="utf-8")
        self.assertIn("R.id.hello_message", main_java)

        # Simulate Android ActionBar title + MainActivity TextView both displaying "Gradle Hello"
        dup_xml = (
            b"<?xml version='1.0' encoding='UTF-8'?>"
            b"<hierarchy>"
            b"<node text='Gradle Hello' resource-id='org.droidlab.gradlehello:id/hello_message' class='android.widget.TextView' enabled='true' clickable='false' bounds='[0,0][320,640]'/>"
            b"<node text='Gradle Hello' resource-id='' class='android.widget.TextView' enabled='true' clickable='false' bounds='[16,38][126,66]'/>"
            b"</hierarchy>"
        )
        nodes = parse_hierarchy(dup_xml)
        # Strict ambiguity still rejects text-only selector
        with self.assertRaises(AmbiguousElementError):
            select_node(nodes, Selector(text="Gradle Hello", enabled=True))
        # Resource ID + expected text resolves uniquely
        matched = select_node(nodes, Selector(resource_id="org.droidlab.gradlehello:id/hello_message", text="Gradle Hello", enabled=True))
        self.assertEqual(matched.resource_id, "org.droidlab.gradlehello:id/hello_message")
        self.assertEqual(matched.bounds, (0, 0, 320, 640))

    def test_run7_failure_evidence_order_partial_results_and_cleanup_preservation(self):
        apk_meta = {"package": "org.droidlab.gradlehello", "sha256": "a" * 64, "apk_path": "/tmp/app.apk"}
        before_png = make_fake_png(8, 8)
        fail_png = make_fake_png(12, 12)
        call_log: list[tuple[str, ...]] = []
        dup_xml = (
            b"<?xml version='1.0' encoding='UTF-8'?>"
            b"<hierarchy>"
            b"<node text='First OK' resource-id='org.droidlab.gradlehello:id/ok' class='android.widget.TextView' enabled='true' clickable='false' bounds='[0,0][100,40]'/>"
            b"<node text='Gradle Hello' resource-id='' class='android.widget.TextView' enabled='true' clickable='false' bounds='[0,40][100,80]'/>"
            b"<node text='Gradle Hello' resource-id='' class='android.widget.TextView' enabled='true' clickable='false' bounds='[10,80][100,120]'/>"
            b"</hierarchy>"
        )

        def fail_ui_adb(*args):
            call_log.append(args)
            if args[:2] == ("install", "-r"):
                return b"Success\n"
            if args[:3] == ("shell", "cmd", "package"):
                return b"org.droidlab.gradlehello/.MainActivity\n"
            if args[:3] == ("shell", "am", "start"):
                return b"Status: ok\n"
            if args[:2] == ("shell", "pidof"):
                return b"3333\n"
            if args[:2] == ("shell", "dumpsys"):
                return b"mCurrentFocus=Window{1 u0 org.droidlab.gradlehello/.MainActivity}\n"
            if args == ("exec-out", "cat", "/sdcard/window.xml"):
                return dup_xml
            if args == ("exec-out", "screencap", "-p"):
                # Return distinct failure PNG on second screencap call
                return before_png if sum(1 for c in call_log if c == ("exec-out", "screencap", "-p")) == 1 else fail_png
            if args[:1] == ("logcat",):
                self.assertIn("-v", args)
                self.assertIn("time", args)
                return b"12-03 09:00:00.000 I/ActivityTaskManager: Displayed org.droidlab.gradlehello\n"
            return b""

        partial: dict = {}
        out_dir = self.root / "fail_ev"
        steps = [
            {"action": "assert", "label": "First OK", "selector": {"text": "First OK"}},
            {"action": "assert", "label": "Ambiguous Check", "selector": {"text": "Gradle Hello"}},
        ]
        with self.assertRaises(LabError) as err_ctx:
            execute_apk_journey(
                apk_meta,
                "emulator-5554",
                fail_ui_adb,
                out_dir=out_dir,
                steps=steps,
                foreground_attempts=2,
                foreground_retry_delay_seconds=0.0,
                result_out=partial,
            )

        self.assertEqual(err_ctx.exception.code, "ui_assertion_failed")
        self.assertIsNotNone(err_ctx.exception.details)
        # Verify evidence (logcat, failure.xml, failure.png) collected BEFORE am force-stop
        force_stop_idx = call_log.index(("shell", "am", "force-stop", "org.droidlab.gradlehello"))
        logcat_idx = next(i for i, c in enumerate(call_log) if c[:1] == ("logcat",))
        self.assertLess(logcat_idx, force_stop_idx)
        self.assertTrue((out_dir / "logcat.txt").is_file())
        self.assertTrue((out_dir / "failure.xml").is_file())
        self.assertTrue((out_dir / "failure.png").is_file())
        self.assertEqual([s["name"] for s in partial["screenshots"]], ["before.png", "failure.png"])
        self.assertEqual(len(partial["assertions"]), 1)
        self.assertEqual(partial["assertions"][0]["assertion"], "First OK")
        self.assertEqual(partial["install"]["status"], "succeeded")
        self.assertEqual(partial["foreground_activity"], "org.droidlab.gradlehello/.MainActivity")
        self.assertTrue(partial["foreground"]["verified"])
        self.assertEqual(partial["failure"]["category"], "ui_assertion_failed")
        self.assertTrue(partial["cleanup"]["succeeded"])

        # Diagnostic collector failures & cleanup failures must NOT overwrite original failure
        def diag_and_cleanup_fail_adb(*args):
            if args[:1] == ("logcat",):
                raise OSError("logcat broken")
            if args[:2] == ("shell", "uiautomator") and sum(1 for c in call_log2 if c[:1] == ("logcat",)) >= 1:
                raise OSError("uiautomator broken")
            if args[:3] == ("shell", "am", "force-stop"):
                raise OSError("force-stop failed")
            res = fail_ui_adb(*args)
            if args == ("exec-out", "screencap", "-p") and sum(1 for c in call_log2 if c == ("exec-out", "screencap", "-p")) >= 2:
                raise OSError("screencap broken")
            return res

        call_log2: list[tuple[str, ...]] = []

        def tracked_diag_fail_adb(*args):
            call_log2.append(args)
            return diag_and_cleanup_fail_adb(*args)

        partial2: dict = {}
        with self.assertRaises(LabError) as err2_ctx:
            execute_apk_journey(
                apk_meta,
                "emulator-5554",
                tracked_diag_fail_adb,
                out_dir=self.root / "diag_fail",
                steps=steps,
                foreground_attempts=2,
                foreground_retry_delay_seconds=0.0,
                result_out=partial2,
            )
        self.assertEqual(err2_ctx.exception.code, "ui_assertion_failed")
        self.assertEqual(partial2["failure"]["category"], "ui_assertion_failed")
        self.assertIn("Ambiguous UI match", partial2["failure"]["message"])
        self.assertIn("logcat", partial2["diagnostic_errors"])
        self.assertIn("failure_hierarchy", partial2["diagnostic_errors"])
        self.assertIn("failure_screenshot", partial2["diagnostic_errors"])
        self.assertFalse(partial2["cleanup"]["succeeded"])
        self.assertIn("force-stop", partial2["cleanup"]["errors"][0])

    def test_run7_unknown_and_retried_foreground_verification(self):
        # Transient unknown foreground resolves cleanly on bounded retry
        responses = [b"", b"", b"mCurrentFocus=Window{1 u0 org.droidlab.gradlehello/.MainActivity}\n"]
        sleeps: list[float] = []

        def flaky_fg(*args):
            if args == ("shell", "dumpsys", "window", "displays"):
                return responses.pop(0) if responses else b""
            return b""

        fg_ok = require_foreground_package(
            flaky_fg,
            "org.droidlab.gradlehello",
            attempts=3,
            retry_delay_seconds=0.5,
            sleep_fn=sleeps.append,
        )
        self.assertTrue(fg_ok["verified"])
        self.assertEqual(fg_ok["attempts"], 3)
        self.assertEqual(sleeps, [0.5, 0.5])

        # Persistent unknown foreground raises actionable foreground_unknown (never succeeds)
        sleeps_unk: list[float] = []
        with self.assertRaises(LabError) as unk_ctx:
            require_foreground_package(
                lambda *_a: b"unrelated dumpsys\n",
                "org.droidlab.gradlehello",
                attempts=3,
                retry_delay_seconds=0.25,
                sleep_fn=sleeps_unk.append,
            )
        self.assertEqual(unk_ctx.exception.code, "foreground_unknown")
        self.assertEqual(sleeps_unk, [0.25, 0.25])

        # execute_apk_journey fails with foreground_unknown and still collects logcat/failure screenshot/cleanup
        apk_meta = {"package": "org.droidlab.gradlehello", "sha256": "b" * 64, "apk_path": "/tmp/app.apk"}
        png = make_fake_png(8, 8)
        partial: dict = {}

        def unknown_fg_adb(*args):
            if args[:2] == ("install", "-r"):
                return b"Success\n"
            if args[:3] == ("shell", "cmd", "package"):
                return b"org.droidlab.gradlehello/.MainActivity\n"
            if args[:3] == ("shell", "am", "start"):
                return b"Status: ok\n"
            if args[:2] == ("shell", "pidof"):
                return b"4444\n"
            if args[:2] == ("shell", "dumpsys"):
                return b""
            if args == ("exec-out", "cat", "/sdcard/window.xml"):
                return b"<hierarchy><node text='x' enabled='true' bounds='[0,0][10,10]'/></hierarchy>"
            if args == ("exec-out", "screencap", "-p"):
                return png
            if args[:1] == ("logcat",):
                return b"12-03 09:00:00.000 I/ActivityManager: started\n"
            return b""

        out_dir = self.root / "unk_fg"
        with self.assertRaises(LabError) as run_unk_ctx:
            execute_apk_journey(
                apk_meta,
                "emulator-5554",
                unknown_fg_adb,
                out_dir=out_dir,
                foreground_attempts=2,
                foreground_retry_delay_seconds=0.0,
                sleep_fn=lambda _s: None,
                result_out=partial,
            )
        self.assertEqual(run_unk_ctx.exception.code, "foreground_unknown")
        self.assertFalse(partial["foreground"]["verified"])
        self.assertTrue((out_dir / "logcat.txt").is_file())
        self.assertTrue((out_dir / "failure.png").is_file())
        self.assertTrue(partial["cleanup"]["succeeded"])

        # Synthetic-fixture transport permits failure.png only when authorized and within size limits
        decoded = BoundedLogTransport().retrieve(
            {
                "log_text": _encode_log_block("failure.png", png),
                "project_id": "gradle-hello",
                "project_source": "gradle-hello",
                "allow_fixture_screenshots": True,
            },
            self.root / "fail_ss_ok",
        )
        self.assertIn("failure.png", decoded["files"])
        blocked = BoundedLogTransport().retrieve(
            {
                "log_text": _encode_log_block("failure.png", png),
                "project_id": "private-app",
                "project_source": "private-app",
                "allow_fixture_screenshots": True,
            },
            self.root / "fail_ss_blocked",
        )
        self.assertNotIn("failure.png", blocked["files"])

    def test_run8_synthetic_apk_preflight_signature_no_build_and_zip_bundle(self):
        prov = load_approved_synthetic_apk_provenance()
        self.assertIsNotNone(prov)
        apk_path = ROOT / prov["apk_path"]
        meta = validate_apk_for_execution(
            apk_path,
            expected_sha256=prov["sha256"],
            target_api=35,
            target_abi="x86_64",
        )
        self.assertEqual(meta["size_bytes"], 8611)
        self.assertEqual(meta["package"], "org.droidlab.syntheticapk")
        self.assertEqual(meta["launch_activity"], "org.droidlab.syntheticapk.MainActivity")
        self.assertTrue(meta["abi_compatible"])

        # Signature verification helper parsing and failure rejection
        sig_ok = verify_apk_signature(
            apk_path,
            run_cmd=lambda _c: (
                0,
                "Verifies\n"
                "Verified using v1 scheme (JAR signing): true\n"
                "Verified using v2 scheme (APK Signature Scheme v2): true\n"
                "Verified using v3 scheme (APK Signature Scheme v3): true\n"
                "Signer #1 certificate DN: CN=DroidLabSynthetic\n"
                f"Signer #1 certificate SHA-256 digest: {'a' * 64}\n",
            ),
        )
        self.assertTrue(sig_ok["verified"])
        self.assertTrue(sig_ok["schemes"]["v2"])
        self.assertEqual(sig_ok["signer_dn"], "CN=DroidLabSynthetic")

        with self.assertRaises(LabError) as sig_err:
            verify_apk_signature(apk_path, run_cmd=lambda _c: (1, "DOES NOT VERIFY"))
        self.assertEqual(sig_err.exception.code, "invalid_apk_signature")

        with self.assertRaises(LabError) as missing_tool_err:
            verify_apk_signature(apk_path, sdk_root=self.root / "no_sdk", require=True)
        self.assertEqual(missing_tool_err.exception.code, "missing_sdk_tool")

        # UI selector uniquely matches "Synthetic APK ready" when ActionBar "DroidLab Synthetic APK" is present
        syn_xml = (
            b"<?xml version='1.0' encoding='UTF-8'?>"
            b"<hierarchy>"
            b"<node text='DroidLab Synthetic APK' resource-id='' class='android.widget.TextView' enabled='true' bounds='[16,38][200,66]'/>"
            b"<node text='Synthetic APK ready' resource-id='' class='android.widget.TextView' enabled='true' bounds='[0,0][320,640]'/>"
            b"</hierarchy>"
        )
        matched = select_node(parse_hierarchy(syn_xml), Selector(text="Synthetic APK ready", class_name="android.widget.TextView", enabled=True))
        self.assertEqual(matched.text, "Synthetic APK ready")

        # Pre-install checksum check rejects modified APK before adb install is ever invoked
        bad_apk = self.root / "tampered.apk"
        bad_apk.write_bytes(b"not the original apk")
        adb_calls: list[tuple[str, ...]] = []
        with self.assertRaises(LabError) as csum_ctx:
            execute_apk_journey(
                {"package": "org.droidlab.syntheticapk", "sha256": prov["sha256"], "apk_path": str(bad_apk)},
                "emulator-5554",
                lambda *a: adb_calls.append(a) or b"",
                out_dir=self.root / "tampered_out",
            )
        self.assertEqual(csum_ctx.exception.code, "checksum_mismatch")
        self.assertFalse(any(c[:1] == ("install",) for c in adb_calls))

        # synthetic-apk cloud_execute path verifies APK + signature and records build.status=not_run without Gradle
        fake_sdk = self.root / "syn_sdk"
        (fake_sdk / "platforms" / "android-35").mkdir(parents=True)
        (fake_sdk / "platforms" / "android-35" / "android.jar").write_text("jar", encoding="utf-8")
        (fake_sdk / "build-tools" / "35.0.0").mkdir(parents=True)
        for tool_name in ("aapt2", "d8", "apksigner"):
            (fake_sdk / "build-tools" / "35.0.0" / tool_name).write_text("bin", encoding="utf-8")

        req = ce.ExecuteRequest(
            execution_id="exec-syn-no-build",
            operation="run",
            project_source="synthetic-apk",
            expected_source_revision=self.rev,
            workflow_revision=self.rev,
            expected_workflow_revision=self.rev,
            out_dir=self.root / "syn_out",
        )
        with (
            mock.patch.dict("os.environ", {"ANDROID_HOME": str(fake_sdk)}),
            mock.patch.object(ce, "validate_apk_for_execution", return_value=meta),
            mock.patch.object(ce, "run_gradle_build", side_effect=AssertionError("Gradle must not run")),
            mock.patch.object(ce, "verify_apk_signature", return_value={"verified": True, "schemes": {"v2": True}}),
            mock.patch.object(ce, "_prepare_hosted_emulator", side_effect=LabError("stop_before_boot", "verified pre-emulator")),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            rc, rep = ce.execute_request(req, work_dir=self.root / "syn_work", verify_revision_fn=lambda _r, _e: self.rev)
        self.assertEqual(rc, 1)
        self.assertEqual(rep["failure"]["category"], "stop_before_boot")
        self.assertEqual(rep["build"]["status"], "not_run")
        self.assertIsNone(rep["build"]["variant"])
        self.assertEqual(rep["apk"]["sha256"], prov["sha256"])
        self.assertTrue(rep["signature"]["verified"])

        # Local ZIP evidence bundle packaging and integrity validation
        ev_dir = self.root / "bundle_src"
        ev_dir.mkdir()
        png = make_fake_png(8, 8)
        for fname, content in (
            ("report.json", b'{"status":"passed"}'),
            ("host_diagnostics.json", b'{"kvm":{"exists":true}}'),
            ("preflight.json", b'{"passed":true}'),
            ("logcat.txt", b"12-03 09:30:00.000 I/Test: ok\n"),
            ("before.xml", syn_xml),
            ("after.xml", syn_xml),
            ("before.png", png),
            ("after.png", png),
        ):
            (ev_dir / fname).write_bytes(content)
        zip_out = self.root / "out" / "evidence.zip"
        bundle = export_evidence_zip(ev_dir, {"schema_version": 1, "execution_id": "e1", "status": "succeeded"}, zip_out)
        self.assertTrue(bundle["valid_zip"])
        self.assertTrue(zip_out.is_file())
        with zipfile.ZipFile(zip_out, "r") as zf:
            names = set(zf.namelist())
            for expected in ("manifest.json", "checksums.json", "SHA256SUMS.txt", "before.png", "after.png", "before.xml", "after.xml", "logcat.txt", "host_diagnostics.json", "preflight.json", "report.json"):
                self.assertIn(expected, names)

    def test_phase2_closure_capability_reporting(self):
        caps = GitHubActionsBackend().capabilities()
        self.assertEqual(caps["scope"]["runner"], "ubuntu-24.04")
        self.assertEqual(caps["scope"]["device"], {"api": 35, "abi": "x86_64", "profile": "default"})
        self.assertEqual(
            caps["validated_hosted"],
            [
                "standalone_android_journey",
                "native_gradle_fixture_build_and_execution",
                "independent_synthetic_apk_execution",
                "ui_automation",
                "screenshot_and_log_retrieval",
                "local_evidence_export",
            ],
        )
        self.assertEqual(
            caps["unsupported"],
            [
                "private_apk_cloud_transfer",
                "arbitrary_hosted_projects",
                "github_artifact_uploads",
                "live_interactive_streaming",
                "real_time_remote_input",
                "persistent_cloud_android_sessions",
            ],
        )
        self.assertTrue(caps["transports"]["bounded_log"])
        self.assertTrue(caps["transports"]["local_zip_bundle"])
        self.assertFalse(caps["transports"]["github_artifacts"])
