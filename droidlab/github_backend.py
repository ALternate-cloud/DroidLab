"""GitHub Actions batch execution backend with correlation, revision pinning, and guardrails."""
from dataclasses import dataclass, field
from datetime import datetime
import json
from pathlib import Path
import re
import shutil
import time
import uuid

from .backends import MAX_CLOUD_TIMEOUT_MS, validate_execution_request
from .errors import LabError
from .evidence import (
    APPROVED_SCREENSHOT_FIXTURE_SOURCES,
    BoundedLogTransport,
    DisabledArtifactTransport,
    manifest_from_decoded_files,
    utc_now,
    utc_now_iso,
)
from .proc import run_bounded_command

DEFAULT_WORKFLOW = "droidlab-execute.yml"
ALLOWED_WORKFLOWS = ("droidlab-execute.yml",)
DEFAULT_ALLOWED_REPOS = ("ALternate-cloud/DroidLab",)
ALLOWED_PROJECT_SOURCES = ("gradle-hello", "journey-fixture", "synthetic-apk")
SUPPORTED_HOSTED_DEVICE = {"api": 35, "abi": "x86_64", "profile": "default"}
MAX_LOG_BYTES = 2 * 1024 * 1024
_TOKEN_RE = re.compile(r"(gh[pousr]_[A-Za-z0-9_]{10,}|github_pat_[A-Za-z0-9_]{10,}|Bearer\s+[A-Za-z0-9._-]+)")
_ALLOWED_REPO_RE = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+?)(?:\.git)?/?$", re.ASCII)
_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")
_SAFE_MODULE_RE = re.compile(r"^:[A-Za-z0-9_:-]{1,64}$")


def redact_secrets(text: str) -> str:
    """Redact common GitHub tokens and bearer credentials from diagnostics."""
    return _TOKEN_RE.sub("[REDACTED]", text)


def _default_cmd_runner(cmd: list[str], timeout: float = 30.0, max_bytes: int = MAX_LOG_BYTES) -> tuple[int, str, str, bool]:
    return run_bounded_command(cmd, timeout=timeout, max_bytes=max_bytes)


def parse_github_repo(url: str) -> str:
    """Extract canonical owner/repo from an HTTPS GitHub repository URL."""
    match = _ALLOWED_REPO_RE.fullmatch(url.strip())
    if not match or any(part in {".", ".."} for part in match.group(1).split("/")):
        raise LabError("invalid_source", "Use a valid HTTPS https://github.com/OWNER/REPOSITORY URL.")
    return match.group(1)


@dataclass
class GitHubActionsBackend:
    """Disposable GitHub Actions batch execution backend."""

    backend_id: str = "github-actions"
    kind: str = "batch"
    allowed_repositories: tuple[str, ...] = DEFAULT_ALLOWED_REPOS
    allowed_workflows: tuple[str, ...] = ALLOWED_WORKFLOWS
    correlation_attempts: int = 3
    correlation_delay_seconds: float = 2.0
    cmd_runner: object = field(default=_default_cmd_runner, repr=False)
    which_fn: object = field(default=shutil.which, repr=False)
    now_fn: object = field(default=utc_now, repr=False)
    sleep_fn: object = field(default=time.sleep, repr=False)

    def _invoke(self, cmd: list[str], timeout: float = 30.0) -> tuple[int, str, str, bool]:
        try:
            res = self.cmd_runner(cmd, timeout=timeout)
        except TypeError:
            res = self.cmd_runner(cmd)
        if len(res) == 4:
            return res[0], res[1], res[2], bool(res[3])
        rc, out, err = res
        return rc, out, err, False

    def _run_gh_raw(self, args: list[str], timeout: float = 30.0) -> tuple[str, bool]:
        rc, out, err, truncated = self._invoke(["gh", *args], timeout=timeout)
        if rc != 0:
            clean_err = redact_secrets((err or out or "gh command failed").strip())
            lowered = clean_err.lower()
            if "authentication" in lowered or "not logged in" in lowered or "401" in lowered:
                raise LabError("auth_failed", f"GitHub authentication failed: {clean_err}")
            if "403" in lowered or "permission" in lowered or "resource not accessible" in lowered:
                raise LabError("permission_denied", f"GitHub permission restricted: {clean_err}")
            if "could not resolve" in lowered or "network" in lowered or "connection" in lowered or "timed out" in lowered:
                raise LabError("network_error", f"GitHub network failure: {clean_err}")
            raise LabError("backend_error", f"GitHub CLI error: {clean_err}")
        return out, truncated

    def _run_gh(self, args: list[str], timeout: float = 30.0) -> str:
        out, _ = self._run_gh_raw(args, timeout=timeout)
        return out

    def capabilities(self) -> dict:
        """Report backend-scoped validated hosted capabilities, local export, and unsupported items."""
        return {
            "schema_version": 1,
            "backend_id": self.backend_id,
            "kind": self.kind,
            "scope": {
                "runner": "ubuntu-24.04",
                "repository": DEFAULT_ALLOWED_REPOS[0],
                "workflow": DEFAULT_WORKFLOW,
                "device": dict(SUPPORTED_HOSTED_DEVICE),
                "approved_project_sources": list(ALLOWED_PROJECT_SOURCES),
                "phase": "phase2_accepted_synthetic_fixture_batch",
            },
            "supported_operations": ["build", "run"],
            "supported_device": dict(SUPPORTED_HOSTED_DEVICE),
            "approved_workflows": list(self.allowed_workflows),
            "approved_project_sources": list(ALLOWED_PROJECT_SOURCES),
            "validated_hosted": [
                "standalone_android_journey",
                "native_gradle_fixture_build_and_execution",
                "independent_synthetic_apk_execution",
                "ui_automation",
                "screenshot_and_log_retrieval",
                "local_evidence_export",
            ],
            "validated_runs": {
                "standalone_android_journey": "47064358050",
                "native_gradle_fixture": "47074830202",
                "independent_synthetic_apk": "47077592082",
            },
            "unsupported": [
                "private_apk_cloud_transfer",
                "arbitrary_hosted_projects",
                "github_artifact_uploads",
                "live_interactive_streaming",
                "real_time_remote_input",
                "persistent_cloud_android_sessions",
            ],
            "transports": {
                "bounded_log": True,
                "local_zip_bundle": True,
                "github_artifacts": False,
            },
        }

    def describe(self) -> dict:
        return {
            "backend_id": self.backend_id,
            "kind": self.kind,
            "description": "Disposable GitHub Actions ubuntu-24.04 emulator and build backend.",
            "capabilities": self.capabilities(),
            "availability": self.check_availability(),
        }

    def check_availability(self) -> dict:
        """Check gh CLI availability and authentication status without reading or printing tokens."""
        if not self.which_fn("gh"):
            return {"available": False, "authenticated": False, "reason": "GitHub CLI (gh) is not installed."}
        rc, out, err, _ = self._invoke(["gh", "auth", "status"], timeout=15.0)
        if rc != 0:
            return {
                "available": False,
                "authenticated": False,
                "reason": redact_secrets((err or out or "gh auth status failed").strip()),
            }
        return {"available": True, "authenticated": True, "reason": "gh CLI authenticated."}

    def validate_request(self, request: dict) -> dict:
        """Validate repository allowlist, commit SHA, reviewed workflow, device config, and project_source."""
        repo_url = request.get("repository")
        if not isinstance(repo_url, str) or not repo_url.strip():
            raise LabError("invalid_request", "GitHub Actions execution requires an HTTPS GitHub repository URL.")
        repo_slug = parse_github_repo(repo_url)
        if self.allowed_repositories and repo_slug.lower() not in {r.lower() for r in self.allowed_repositories}:
            raise LabError(
                "unapproved_repository",
                f"Repository '{repo_slug}' is outside approved public repositories {list(self.allowed_repositories)}.",
            )

        revision = request.get("revision")
        if not isinstance(revision, str) or not _SHA_RE.fullmatch(revision):
            raise LabError("invalid_revision", "GitHub Actions execution requires a full 40-character commit SHA.")

        expected_wf_rev = request.get("expected_workflow_revision") or revision
        if not isinstance(expected_wf_rev, str) or not _SHA_RE.fullmatch(expected_wf_rev):
            raise LabError("invalid_revision", "expected_workflow_revision must be a full 40-character commit SHA.")

        workflow = request.get("workflow") or DEFAULT_WORKFLOW
        if not isinstance(workflow, str):
            raise LabError("invalid_request", "Workflow must be a string filename.")
        wf_name = Path(workflow).name
        if wf_name not in self.allowed_workflows:
            raise LabError(
                "unapproved_workflow",
                f"Workflow '{wf_name}' is not in reviewed reusable workflows {list(self.allowed_workflows)}.",
            )

        project_source = request.get("project_source") or "gradle-hello"
        if project_source not in ALLOWED_PROJECT_SOURCES:
            raise LabError(
                "unsupported_project_source",
                f"Hosted project_source '{project_source}' must be one of {list(ALLOWED_PROJECT_SOURCES)}.",
            )
        if project_source == "synthetic-apk" and request.get("operation") == "build":
            raise LabError("unsupported_operation", "Prebuilt synthetic-apk does not support build; use run.")

        variant = request.get("variant") or "debug"
        if variant not in {"debug", "release"}:
            raise LabError("invalid_variant", f"Unsupported build variant '{variant}'.")

        module = request.get("module") or ":app"
        if not isinstance(module, str) or not _SAFE_MODULE_RE.fullmatch(module):
            raise LabError("invalid_request", f"Invalid Gradle module identifier '{module}'.")

        if request.get("operation") == "run":
            device = request.get("device") or {}
            if (
                device.get("api") != SUPPORTED_HOSTED_DEVICE["api"]
                or device.get("abi") != SUPPORTED_HOSTED_DEVICE["abi"]
                or device.get("profile", "default") != SUPPORTED_HOSTED_DEVICE["profile"]
            ):
                raise LabError(
                    "unsupported_device",
                    f"Hosted runner supports only {SUPPORTED_HOSTED_DEVICE}; requested {device}.",
                )

        ev_transport = request.get("evidence_transport") or (
            "synthetic_fixture_log" if project_source in APPROVED_SCREENSHOT_FIXTURE_SOURCES else "bounded_log"
        )
        if ev_transport not in {"bounded_log", "synthetic_fixture_log"}:
            raise LabError("invalid_request", f"Unsupported evidence_transport '{ev_transport}'.")
        if ev_transport == "synthetic_fixture_log" and project_source not in APPROVED_SCREENSHOT_FIXTURE_SOURCES:
            raise LabError("invalid_request", "synthetic_fixture_log is restricted to approved synthetic fixtures.")

        return {
            "repository": repo_url,
            "repo_slug": repo_slug,
            "revision": revision.lower(),
            "expected_workflow_revision": expected_wf_rev.lower(),
            "workflow": wf_name,
            "workflow_ref": request.get("workflow_ref") or "main",
            "project_source": project_source,
            "module": module,
            "variant": variant,
            "evidence_transport": ev_transport,
        }

    def verify_repository_and_workflow(self, repo_slug: str, workflow: str) -> dict:
        """Verify repository visibility, permissions, and active workflow."""
        repo_raw = self._run_gh(
            ["repo", "view", repo_slug, "--json", "nameWithOwner,isPrivate,viewerPermission"]
        )
        repo_info = json.loads(repo_raw)
        if repo_info.get("isPrivate"):
            raise LabError(
                "billing_unverified",
                "Private repository cloud runs require verified account minutes; only public runs are enabled.",
            )
        perm = (repo_info.get("viewerPermission") or "").upper()
        if perm not in {"ADMIN", "MAINTAIN", "WRITE"}:
            raise LabError(
                "permission_denied",
                f"Insufficient permission '{perm or 'NONE'}' to dispatch workflows on {repo_slug}.",
            )
        wf_raw = self._run_gh(["workflow", "list", "--repo", repo_slug, "--json", "name,path,state"])
        workflows = json.loads(wf_raw)
        matched = next(
            (w for w in workflows if Path(w.get("path") or "").name == workflow or w.get("name") == workflow),
            None,
        )
        if not matched:
            raise LabError("missing_workflow", f"Workflow '{workflow}' not found on {repo_slug}.")
        if matched.get("state") != "active":
            raise LabError("unavailable_backend", f"Workflow '{workflow}' is not active.")
        return {"repo": repo_info, "workflow": matched}

    def verify_branch_revision(self, repo_slug: str, workflow_ref: str, expected_workflow_revision: str) -> str:
        """Verify that workflow_ref on GitHub resolves to the expected approved workflow revision."""
        raw = self._run_gh(["api", f"repos/{repo_slug}/git/ref/heads/{workflow_ref}"])
        ref_data = json.loads(raw)
        actual_ref_sha = ((ref_data.get("object") or {}).get("sha") or "").lower()
        if not actual_ref_sha:
            raise LabError("backend_error", f"Could not resolve branch SHA for '{workflow_ref}' on {repo_slug}.")
        if actual_ref_sha != expected_workflow_revision.lower():
            raise LabError(
                "branch_moved",
                f"Branch '{workflow_ref}' on {repo_slug} is at '{actual_ref_sha}', expected approved workflow revision '{expected_workflow_revision}'.",
            )
        return actual_ref_sha

    @staticmethod
    def expected_run_title(execution_id: str, operation: str, project_source: str) -> str:
        """Build the exact workflow run-name expected from droidlab-execute.yml."""
        return f"DroidLab {execution_id} · {operation} · {project_source}"

    def _build_dispatch_args(self, exec_id: str, validated: dict, gh_params: dict) -> list[str]:
        device = validated.get("device") or SUPPORTED_HOSTED_DEVICE
        timeout_seconds = max(60, min(600, int(validated["timeout_ms"] // 1000)))
        args = [
            "workflow", "run", gh_params["workflow"],
            "--repo", gh_params["repo_slug"],
            "--ref", gh_params["workflow_ref"],
        ]
        inputs = {
            "execution_id": exec_id,
            "operation": validated["operation"],
            "project_source": gh_params["project_source"],
            "expected_source_revision": gh_params["revision"],
            "expected_workflow_revision": gh_params["expected_workflow_revision"],
            "gradle_module": gh_params["module"],
            "build_variant": gh_params["variant"],
            "device_profile": device.get("profile", "default"),
            "device_api": str(device.get("api", 35)),
            "device_abi": str(device.get("abi", "x86_64")),
            "timeout_seconds": str(timeout_seconds),
            "evidence_transport": gh_params["evidence_transport"],
        }
        for k, v in inputs.items():
            args.extend(["-f", f"{k}={v}"])
        return args

    def _correlate_run(
        self,
        *,
        repo_slug: str,
        workflow: str,
        execution_id: str,
        expected_title: str,
        expected_workflow_revision: str,
        expected_workflow_name: str | None = None,
        attempts: int = 1,
    ) -> dict | None:
        """Strictly correlate a workflow run on title, execution ID, repo, workflow, and headSha."""
        for idx in range(max(1, attempts)):
            runs_raw = self._run_gh([
                "run", "list",
                "--repo", repo_slug,
                "--workflow", workflow,
                "-L", "20",
                "--json", "databaseId,displayTitle,workflowName,headSha,status,conclusion,url,createdAt",
            ])
            runs = json.loads(runs_raw)
            matches = []
            for r in runs:
                title = r.get("displayTitle") or ""
                if title != expected_title or execution_id not in title:
                    continue
                head_sha = (r.get("headSha") or "").lower()
                if head_sha and head_sha != expected_workflow_revision.lower():
                    continue
                url = (r.get("url") or "").lower()
                if url and f"/{repo_slug.lower()}/" not in url:
                    continue
                wf_name = r.get("workflowName")
                if expected_workflow_name and wf_name and wf_name != expected_workflow_name:
                    continue
                matches.append(r)

            if len(matches) > 1:
                raise LabError(
                    "ambiguous_run",
                    f"Multiple workflow runs matched execution_id '{execution_id}': {[m.get('databaseId') for m in matches]}",
                )
            if len(matches) == 1:
                return matches[0]
            if idx + 1 < attempts:
                self.sleep_fn(self.correlation_delay_seconds)
        return None

    def submit(self, request: dict, on_dispatched=None) -> dict:
        """Plan (dry-run) or dispatch an authorized GitHub Actions workflow execution."""
        validated = validate_execution_request(request)
        gh_params = self.validate_request(validated)
        exec_id = str(uuid.uuid4())
        now_dt = self.now_fn()
        now_iso = now_dt.isoformat().replace("+00:00", "Z")
        expected_title = self.expected_run_title(exec_id, validated["operation"], gh_params["project_source"])
        dispatch_args = self._build_dispatch_args(exec_id, validated, gh_params)

        base_record = {
            "schema_version": 1,
            "execution_id": exec_id,
            "project_id": validated["project_id"],
            "backend_id": self.backend_id,
            "operation": validated["operation"],
            "project_source": gh_params["project_source"],
            "evidence_transport": gh_params["evidence_transport"],
            "repository": gh_params["repository"],
            "repo_slug": gh_params["repo_slug"],
            "revision": gh_params["revision"],
            "expected_workflow_revision": gh_params["expected_workflow_revision"],
            "expected_run_title": expected_title,
            "workflow": gh_params["workflow"],
            "workflow_name": None,
            "workflow_ref": gh_params["workflow_ref"],
            "device": validated.get("device"),
            "variant": gh_params["variant"],
            "module": gh_params["module"],
            "timeout_ms": validated["timeout_ms"],
            "dry_run": validated["dry_run"],
            "authorized": validated["authorized"],
            "created_at": now_iso,
            "updated_at": now_iso,
            "workflow_run_id": None,
            "workflow_revision": None,
            "workflow_url": None,
            "artifact_transport": DisabledArtifactTransport().reason,
        }

        if validated["dry_run"]:
            return {
                **base_record,
                "status": "dry_run",
                "dispatched": False,
                "plan": {
                    "dispatch_command": ["gh", *dispatch_args],
                    "expected_source_revision": gh_params["revision"],
                    "expected_workflow_revision": gh_params["expected_workflow_revision"],
                    "expected_run_title": expected_title,
                    "artifact_uploads": False,
                    "runner": "ubuntu-24.04",
                    "max_timeout_ms": min(validated["timeout_ms"], MAX_CLOUD_TIMEOUT_MS),
                },
            }

        verified = self.verify_repository_and_workflow(gh_params["repo_slug"], gh_params["workflow"])
        self.verify_branch_revision(
            gh_params["repo_slug"], gh_params["workflow_ref"], gh_params["expected_workflow_revision"]
        )
        base_record["workflow_name"] = (verified.get("workflow") or {}).get("name")
        self._run_gh(dispatch_args)

        pending_record = {
            **base_record,
            "status": "pending_correlation",
            "dispatched": True,
        }
        if on_dispatched is not None:
            on_dispatched(pending_record)

        matched = self._correlate_run(
            repo_slug=gh_params["repo_slug"],
            workflow=gh_params["workflow"],
            execution_id=exec_id,
            expected_title=expected_title,
            expected_workflow_revision=gh_params["expected_workflow_revision"],
            expected_workflow_name=base_record["workflow_name"],
            attempts=self.correlation_attempts,
        )
        if matched is None:
            return pending_record

        return {
            **pending_record,
            "status": _map_gh_status(matched.get("status"), matched.get("conclusion")),
            "workflow_run_id": str(matched["databaseId"]),
            "workflow_revision": matched.get("headSha"),
            "workflow_url": matched.get("url"),
        }

    def _ensure_correlated(self, execution: dict) -> dict:
        if execution.get("workflow_run_id"):
            return execution
        expected_title = execution.get("expected_run_title") or self.expected_run_title(
            execution["execution_id"], execution["operation"], execution["project_source"]
        )
        expected_wf_rev = execution.get("expected_workflow_revision") or execution["revision"]
        matched = self._correlate_run(
            repo_slug=execution["repo_slug"],
            workflow=execution["workflow"],
            execution_id=execution["execution_id"],
            expected_title=expected_title,
            expected_workflow_revision=expected_wf_rev,
            expected_workflow_name=execution.get("workflow_name"),
            attempts=1,
        )
        if matched is None:
            raise LabError(
                "correlation_pending",
                f"Workflow run ID for execution '{execution['execution_id']}' is not yet visible.",
            )
        return {
            **execution,
            "workflow_run_id": str(matched["databaseId"]),
            "workflow_revision": matched.get("headSha"),
            "workflow_url": matched.get("url"),
        }

    def status(self, execution: dict) -> dict:
        """Poll GitHub Actions run status and enforce wall-clock timeout across CLI invocations."""
        if execution.get("dry_run"):
            return execution
        try:
            execution = self._ensure_correlated(execution)
        except LabError as exc:
            if exc.code == "correlation_pending":
                return {**execution, "status": "pending_correlation", "updated_at": self.now_fn().isoformat().replace("+00:00", "Z")}
            raise

        run_id = execution["workflow_run_id"]
        repo_slug = execution["repo_slug"]
        raw = self._run_gh([
            "run", "view", str(run_id), "--repo", repo_slug,
            "--json", "databaseId,displayTitle,workflowName,status,conclusion,url,headSha,createdAt,updatedAt",
        ])
        info = json.loads(raw)
        expected_title = execution.get("expected_run_title")
        title = info.get("displayTitle") or ""
        if expected_title and title and title != expected_title:
            raise LabError(
                "execution_mismatch",
                f"Run {run_id} displayTitle '{title}' does not match expected '{expected_title}'.",
            )
        if title and execution["execution_id"] not in title:
            raise LabError(
                "execution_mismatch",
                f"Run {run_id} displayTitle '{title}' does not contain execution_id '{execution['execution_id']}'.",
            )
        mapped = _map_gh_status(info.get("status"), info.get("conclusion"))

        created_at_raw = execution.get("created_at")
        if created_at_raw:
            started_dt = datetime.fromisoformat(created_at_raw.replace("Z", "+00:00"))
            elapsed_ms = (self.now_fn() - started_dt).total_seconds() * 1000.0
        else:
            elapsed_ms = 0.0
        timeout_ms = int(execution.get("timeout_ms") or MAX_CLOUD_TIMEOUT_MS)
        if mapped in {"queued", "running"} and elapsed_ms > timeout_ms:
            self._run_gh(["run", "cancel", str(run_id), "--repo", repo_slug])
            mapped = "timed_out"

        return {
            **execution,
            "status": mapped,
            "workflow_revision": info.get("headSha") or execution.get("workflow_revision"),
            "workflow_url": info.get("url") or execution.get("workflow_url"),
            "conclusion": info.get("conclusion"),
            "updated_at": self.now_fn().isoformat().replace("+00:00", "Z"),
        }

    def logs(self, execution: dict) -> dict:
        """Retrieve bounded workflow logs with accurate streaming truncation status."""
        if execution.get("dry_run"):
            return {"execution_id": execution["execution_id"], "log_text": "", "truncated": False, "dry_run": True}
        execution = self._ensure_correlated(execution)
        run_id = execution["workflow_run_id"]
        repo_slug = execution["repo_slug"]
        text, truncated = self._run_gh_raw(
            ["run", "view", str(run_id), "--repo", repo_slug, "--log"],
            timeout=60.0,
        )
        return {
            "execution_id": execution["execution_id"],
            "workflow_run_id": str(run_id),
            "byte_length": len(text.encode("utf-8", errors="replace")),
            "truncated": truncated,
            "log_text": redact_secrets(text),
        }

    def evidence(self, execution: dict, dest_dir: Path | None = None) -> dict:
        """Decode bounded log evidence and verify execution ID, workflow revision, and source revision."""
        if execution.get("dry_run"):
            raise LabError("no_evidence", "Dry-run execution has no hosted evidence to retrieve.")
        log_data = self.logs(execution)
        project_id = execution["project_id"]
        target_dir = dest_dir or Path("/tmp/droidlab-evidence") / project_id / execution["execution_id"]
        transport = BoundedLogTransport()
        decoded = transport.retrieve(
            {
                "log_text": log_data["log_text"],
                "project_id": project_id,
                "project_source": execution.get("project_source"),
                "allow_fixture_screenshots": execution.get("evidence_transport") == "synthetic_fixture_log",
            },
            target_dir,
        )
        files = decoded.get("files") or {}
        if "report.json" in files:
            report = json.loads(Path(files["report.json"]["path"]).read_text(encoding="utf-8"))
            expected_wf_rev = execution.get("expected_workflow_revision")
            actual_wf_rev = report.get("workflow_revision")
            if expected_wf_rev and actual_wf_rev and actual_wf_rev.lower() != expected_wf_rev.lower():
                raise LabError(
                    "revision_mismatch",
                    f"Evidence workflow_revision '{actual_wf_rev}' does not match approved '{expected_wf_rev}'.",
                )
        wf_exit = 0 if execution.get("status") == "succeeded" else (1 if execution.get("status") == "failed" else None)
        manifest = manifest_from_decoded_files(
            execution_id=execution["execution_id"],
            project_id=project_id,
            backend_id=self.backend_id,
            workflow_run_id=execution.get("workflow_run_id"),
            decoded=decoded,
            source_revision=execution.get("revision"),
            workflow_exit=wf_exit,
        )
        return {"manifest": manifest, "decoded": decoded}

    def cancel(self, execution: dict) -> dict:
        """Request cancellation for the strictly correlated run and confirm state."""
        if execution.get("dry_run"):
            return {**execution, "status": "cancelled", "updated_at": utc_now_iso()}
        execution = self._ensure_correlated(execution)
        run_id = execution["workflow_run_id"]
        repo_slug = execution["repo_slug"]
        self._run_gh(["run", "cancel", str(run_id), "--repo", repo_slug])
        raw = self._run_gh([
            "run", "view", str(run_id), "--repo", repo_slug,
            "--json", "status,conclusion,url",
        ])
        info = json.loads(raw)
        mapped = _map_gh_status(info.get("status"), info.get("conclusion"))
        final_status = "cancelled" if mapped == "cancelled" else "cancel_requested"
        return {
            **execution,
            "status": final_status,
            "conclusion": info.get("conclusion"),
            "updated_at": self.now_fn().isoformat().replace("+00:00", "Z"),
        }

    def cleanup(self, execution: dict) -> dict:
        """Clean up temporary local staging files and report any failures explicitly."""
        errors: list[str] = []
        cleaned: list[str] = []
        staging = execution.get("local_staging_dir")
        if staging:
            path = Path(staging)
            try:
                if path.exists():
                    shutil.rmtree(path)
                cleaned.append(str(path))
            except OSError as exc:
                errors.append(f"{path}: {exc}")
        return {"attempted": True, "succeeded": not errors, "cleaned": cleaned, "errors": errors}


def _map_gh_status(gh_status: str | None, conclusion: str | None) -> str:
    st = (gh_status or "").lower()
    conc = (conclusion or "").lower()
    if st == "queued":
        return "queued"
    if st in {"in_progress", "waiting", "requested", "pending"}:
        return "running"
    if st == "completed":
        if conc == "success":
            return "succeeded"
        if conc == "cancelled":
            return "cancelled"
        if conc == "timed_out":
            return "timed_out"
        return "failed"
    return "running"
