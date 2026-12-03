"""GitHub Actions batch execution backend with bounded logs and manual authorization."""
from dataclasses import dataclass, field
import json
from pathlib import Path
import re
import shutil
import subprocess
import time
import uuid

from .backends import MAX_CLOUD_TIMEOUT_MS, validate_execution_request
from .errors import LabError
from .evidence import (
    BoundedLogTransport,
    DisabledArtifactTransport,
    manifest_from_decoded_files,
    utc_now_iso,
)

DEFAULT_WORKFLOW = "android-proof.yml"
MAX_LOG_BYTES = 2 * 1024 * 1024
_TOKEN_RE = re.compile(r"(gh[pousr]_[A-Za-z0-9_]{10,}|github_pat_[A-Za-z0-9_]{10,}|Bearer\s+[A-Za-z0-9._-]+)")
_ALLOWED_REPO_RE = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+?)(?:\.git)?/?$", re.ASCII)
_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")


def redact_secrets(text: str) -> str:
    """Redact common GitHub tokens and bearer credentials from diagnostics."""
    return _TOKEN_RE.sub("[REDACTED]", text)


def _default_cmd_runner(cmd: list[str], timeout: float = 30.0) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return proc.returncode, proc.stdout[:MAX_LOG_BYTES], proc.stderr[:MAX_LOG_BYTES]
    except subprocess.TimeoutExpired as exc:
        raise LabError("timed_out", f"Command timed out after {timeout}s: {cmd[0]}") from exc
    except OSError as exc:
        raise LabError("unavailable_backend", f"Failed to execute {cmd[0]}: {exc}") from exc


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
    cmd_runner: object = field(default=_default_cmd_runner, repr=False)
    which_fn: object = field(default=shutil.which, repr=False)
    monotonic_fn: object = field(default=time.monotonic, repr=False)

    def _run_gh(self, args: list[str], timeout: float = 30.0) -> str:
        rc, out, err = self.cmd_runner(["gh", *args], timeout=timeout)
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
        return out

    def capabilities(self) -> dict:
        """Report explicitly verified vs local-only vs unsupported operations."""
        return {
            "schema_version": 1,
            "backend_id": self.backend_id,
            "kind": self.kind,
            "supported_operations": ["build", "run"],
            "validated_hosted": ["standalone_fixture_proof"],
            "implemented_local_mock_only": [
                "gradle_build_planning",
                "independent_apk_compatibility_plan",
                "workflow_dispatch_and_polling",
                "bounded_log_evidence_decoding",
            ],
            "unsupported": [
                "artifact_uploads",
                "private_apk_upload",
                "interactive_streaming",
                "persistent_runners",
            ],
            "transports": {
                "bounded_log": True,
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
        rc, out, err = self.cmd_runner(["gh", "auth", "status"], timeout=15.0)
        if rc != 0:
            return {
                "available": False,
                "authenticated": False,
                "reason": redact_secrets((err or out or "gh auth status failed").strip()),
            }
        return {"available": True, "authenticated": True, "reason": "gh CLI authenticated."}

    def validate_request(self, request: dict) -> dict:
        """Validate GitHub repository, commit SHA pinning, and workflow target."""
        repo_url = request.get("repository")
        if not isinstance(repo_url, str) or not repo_url.strip():
            raise LabError(
                "invalid_request",
                "GitHub Actions execution requires an HTTPS GitHub repository URL.",
            )
        repo_slug = parse_github_repo(repo_url)
        revision = request.get("revision")
        if not isinstance(revision, str) or not _SHA_RE.fullmatch(revision):
            raise LabError("invalid_revision", "GitHub Actions execution requires a full 40-character commit SHA.")
        workflow = request.get("workflow") or DEFAULT_WORKFLOW
        if not isinstance(workflow, str) or not re.fullmatch(r"[\w.-]+\.ya?ml", Path(workflow).name):
            raise LabError("invalid_request", "Workflow must be a .yml/.yaml workflow filename.")
        return {
            "repository": repo_url,
            "repo_slug": repo_slug,
            "revision": revision.lower(),
            "workflow": Path(workflow).name,
        }

    def verify_repository_and_workflow(self, repo_slug: str, workflow: str) -> dict:
        """Verify repository access and workflow dispatch availability via gh."""
        repo_raw = self._run_gh(
            ["repo", "view", repo_slug, "--json", "nameWithOwner,isPrivate,viewerPermission"]
        )
        repo_info = json.loads(repo_raw)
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

    def submit(self, request: dict) -> dict:
        """Plan (dry-run) or dispatch an authorized GitHub Actions workflow execution."""
        validated = validate_execution_request(request)
        gh_params = self.validate_request(validated)
        exec_id = str(uuid.uuid4())
        now = utc_now_iso()

        base_record = {
            "schema_version": 1,
            "execution_id": exec_id,
            "project_id": validated["project_id"],
            "backend_id": self.backend_id,
            "operation": validated["operation"],
            "repository": gh_params["repository"],
            "repo_slug": gh_params["repo_slug"],
            "revision": gh_params["revision"],
            "workflow": gh_params["workflow"],
            "device": validated.get("device"),
            "variant": validated.get("variant"),
            "module": validated.get("module"),
            "timeout_ms": validated["timeout_ms"],
            "dry_run": validated["dry_run"],
            "authorized": validated["authorized"],
            "created_at": now,
            "updated_at": now,
            "submitted_monotonic": self.monotonic_fn(),
            "workflow_run_id": None,
            "workflow_url": None,
            "artifact_transport": DisabledArtifactTransport().reason,
        }

        if validated["dry_run"]:
            return {
                **base_record,
                "status": "dry_run",
                "dispatched": False,
                "plan": {
                    "dispatch_command": [
                        "gh", "workflow", "run", gh_params["workflow"],
                        "--repo", gh_params["repo_slug"], "--ref", "main",
                    ],
                    "expected_revision": gh_params["revision"],
                    "artifact_uploads": False,
                    "runner": "ubuntu-24.04",
                    "max_timeout_ms": min(validated["timeout_ms"], MAX_CLOUD_TIMEOUT_MS),
                },
            }

        verified = self.verify_repository_and_workflow(gh_params["repo_slug"], gh_params["workflow"])
        if verified["repo"].get("isPrivate"):
            raise LabError(
                "billing_unverified",
                "Private repository cloud runs require verified account minutes; only public runs are enabled.",
            )

        self._run_gh(["workflow", "run", gh_params["workflow"], "--repo", gh_params["repo_slug"], "--ref", "main"])
        runs_raw = self._run_gh([
            "run", "list",
            "--repo", gh_params["repo_slug"],
            "--workflow", gh_params["workflow"],
            "-L", "5",
            "--json", "databaseId,headSha,status,conclusion,url,createdAt",
        ])
        runs = json.loads(runs_raw)
        matched_run = next(
            (r for r in runs if (r.get("headSha") or "").lower() == gh_params["revision"]),
            runs[0] if runs else None,
        )
        if not matched_run:
            raise LabError("backend_error", "Workflow dispatched but run ID could not be identified.")
        run_id = str(matched_run["databaseId"])
        return {
            **base_record,
            "status": _map_gh_status(matched_run.get("status"), matched_run.get("conclusion")),
            "dispatched": True,
            "workflow_run_id": run_id,
            "workflow_url": matched_run.get("url"),
        }

    def status(self, execution: dict) -> dict:
        """Poll GitHub Actions run status and enforce execution timeout."""
        if execution.get("dry_run"):
            return execution
        run_id = execution.get("workflow_run_id")
        repo_slug = execution.get("repo_slug")
        if not run_id or not repo_slug:
            raise LabError("invalid_request", "Execution record has no workflow_run_id.")

        raw = self._run_gh([
            "run", "view", str(run_id), "--repo", repo_slug,
            "--json", "databaseId,status,conclusion,url,headSha,createdAt,updatedAt",
        ])
        info = json.loads(raw)
        mapped = _map_gh_status(info.get("status"), info.get("conclusion"))
        elapsed_ms = (self.monotonic_fn() - float(execution.get("submitted_monotonic") or self.monotonic_fn())) * 1000.0
        timeout_ms = int(execution.get("timeout_ms") or MAX_CLOUD_TIMEOUT_MS)
        if mapped in {"queued", "running"} and elapsed_ms > timeout_ms:
            self.cancel(execution)
            mapped = "timed_out"
        return {
            **execution,
            "status": mapped,
            "workflow_url": info.get("url") or execution.get("workflow_url"),
            "conclusion": info.get("conclusion"),
            "updated_at": utc_now_iso(),
        }

    def logs(self, execution: dict) -> dict:
        """Retrieve bounded workflow logs (max 2 MiB)."""
        if execution.get("dry_run"):
            return {"execution_id": execution["execution_id"], "log_text": "", "truncated": False, "dry_run": True}
        run_id = execution.get("workflow_run_id")
        repo_slug = execution.get("repo_slug")
        if not run_id or not repo_slug:
            raise LabError("invalid_request", "Execution record has no workflow_run_id.")
        text = self._run_gh(["run", "view", str(run_id), "--repo", repo_slug, "--log"], timeout=60.0)
        bounded = text[:MAX_LOG_BYTES]
        return {
            "execution_id": execution["execution_id"],
            "workflow_run_id": str(run_id),
            "byte_length": len(bounded.encode("utf-8", errors="replace")),
            "truncated": len(text) > MAX_LOG_BYTES,
            "log_text": redact_secrets(bounded),
        }

    def evidence(self, execution: dict, dest_dir: Path | None = None) -> dict:
        """Decode bounded log evidence into a versioned manifest."""
        if execution.get("dry_run"):
            raise LabError("no_evidence", "Dry-run execution has no hosted evidence to retrieve.")
        log_data = self.logs(execution)
        target_dir = dest_dir or Path("/tmp/droidlab-evidence") / execution["execution_id"]
        transport = BoundedLogTransport()
        decoded = transport.retrieve(
            {
                "log_text": log_data["log_text"],
                "project_id": execution.get("project_id"),
                "allow_fixture_screenshots": execution.get("project_id") == "standalone-journey-fixture",
            },
            target_dir,
        )
        wf_exit = 0 if execution.get("status") == "succeeded" else (1 if execution.get("status") == "failed" else None)
        manifest = manifest_from_decoded_files(
            execution_id=execution["execution_id"],
            project_id=execution["project_id"],
            backend_id=self.backend_id,
            workflow_run_id=execution.get("workflow_run_id"),
            decoded=decoded,
            source_revision=execution.get("revision"),
            workflow_exit=wf_exit,
        )
        return {"manifest": manifest, "decoded": decoded}

    def cancel(self, execution: dict) -> dict:
        """Request cancellation of a queued or running GitHub Actions workflow run."""
        if execution.get("dry_run"):
            return {**execution, "status": "cancelled", "updated_at": utc_now_iso()}
        run_id = execution.get("workflow_run_id")
        repo_slug = execution.get("repo_slug")
        if not run_id or not repo_slug:
            raise LabError("invalid_request", "Execution record has no workflow_run_id.")
        self._run_gh(["run", "cancel", str(run_id), "--repo", repo_slug])
        return {**execution, "status": "cancelled", "updated_at": utc_now_iso()}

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
