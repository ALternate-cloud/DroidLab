"""Reusable execution backend abstraction, capability negotiation, and registry."""
from typing import Protocol

from .errors import LabError

MAX_CLOUD_TIMEOUT_MS = 30 * 60 * 1000
SUPPORTED_OPERATIONS = ("build", "run")


class ExecutionBackend(Protocol):
    """Contract for batch build and device-execution backends."""

    backend_id: str
    kind: str

    def describe(self) -> dict: ...
    def check_availability(self) -> dict: ...
    def capabilities(self) -> dict: ...
    def validate_request(self, request: dict) -> dict: ...
    def submit(self, request: dict) -> dict: ...
    def status(self, execution: dict) -> dict: ...
    def logs(self, execution: dict) -> dict: ...
    def evidence(self, execution: dict, dest_dir=None) -> dict: ...
    def cancel(self, execution: dict) -> dict: ...
    def cleanup(self, execution: dict) -> dict: ...


_BACKENDS: dict[str, ExecutionBackend] = {}


def register_backend(backend: ExecutionBackend) -> None:
    """Register an execution backend by its stable backend_id."""
    _BACKENDS[backend.backend_id] = backend


def _ensure_defaults_registered() -> None:
    if "github-actions" not in _BACKENDS:
        from .github_backend import GitHubActionsBackend
        register_backend(GitHubActionsBackend())


def list_backends() -> list[dict]:
    """Return non-sensitive metadata and capabilities for all registered backends."""
    _ensure_defaults_registered()
    return [backend.describe() for backend in _BACKENDS.values()]


def get_backend(backend_id: str) -> ExecutionBackend:
    """Resolve an explicitly selected backend or raise typed LabError."""
    if not backend_id or not isinstance(backend_id, str):
        raise LabError("invalid_request", "Select an explicit backend_id.")
    _ensure_defaults_registered()
    backend = _BACKENDS.get(backend_id)
    if backend is None:
        raise LabError("unknown_backend", f"Unknown execution backend '{backend_id}'.")
    return backend


def _require_strict_bool(request: dict, key: str, default: bool = False) -> bool:
    if key not in request:
        return default
    val = request[key]
    if type(val) is not bool:
        raise LabError("invalid_request", f"Field '{key}' must be a strict boolean (true or false).")
    return val


def validate_execution_request(request: dict) -> dict:
    """Validate explicit project, backend, device target, budget, and strict boolean authorization."""
    if not isinstance(request, dict):
        raise LabError("invalid_request", "Execution request must be an object.")
    for field in ("project_id", "backend_id", "operation"):
        val = request.get(field)
        if not isinstance(val, str) or not val.strip():
            raise LabError("invalid_request", f"Missing required field '{field}'.")
    operation = request["operation"]
    if operation not in SUPPORTED_OPERATIONS:
        raise LabError("unsupported_operation", f"Unsupported operation '{operation}'.")

    timeout_ms = request.get("timeout_ms", MAX_CLOUD_TIMEOUT_MS)
    if type(timeout_ms) is not int or timeout_ms < 1 or timeout_ms > MAX_CLOUD_TIMEOUT_MS:
        raise LabError(
            "invalid_request",
            f"timeout_ms must be an integer between 1 and {MAX_CLOUD_TIMEOUT_MS}.",
        )

    dry_run = _require_strict_bool(request, "dry_run", default=False)
    authorized = _require_strict_bool(request, "authorized", default=False)
    if dry_run and authorized:
        raise LabError("invalid_request", "Cannot specify both dry_run=true and authorized=true.")
    if not dry_run and not authorized:
        raise LabError(
            "authorization_required",
            "Hosted cloud execution requires explicit authorization (--authorize) or --dry-run.",
        )

    if operation == "run":
        device = request.get("device")
        if not isinstance(device, dict):
            raise LabError("invalid_request", "Run request requires a device object.")
        api = device.get("api")
        abi = device.get("abi")
        profile = device.get("profile", "default")
        if type(api) is not int or api < 21 or api > 36:
            raise LabError("invalid_request", "Run request requires integer device.api between 21 and 36.")
        if not isinstance(abi, str) or not abi.strip():
            raise LabError("invalid_request", "Run request requires nonempty device.abi.")
        if not isinstance(profile, str) or not profile.strip():
            raise LabError("invalid_request", "Run request requires nonempty device.profile.")

    return {**request, "timeout_ms": timeout_ms, "dry_run": dry_run, "authorized": authorized}


def negotiate_backend(backend_id: str, request: dict) -> ExecutionBackend:
    """Select backend, validate request, check capability support, and verify availability."""
    validated = validate_execution_request(request)
    backend = get_backend(backend_id)
    caps = backend.capabilities()
    op = validated["operation"]
    if op not in caps.get("supported_operations", ()):
        raise LabError("unsupported_operation", f"Backend '{backend_id}' does not support '{op}'.")
    backend.validate_request(validated)
    if not validated["dry_run"]:
        availability = backend.check_availability()
        if not availability.get("available"):
            raise LabError(
                "unavailable_backend",
                availability.get("reason") or f"Backend '{backend_id}' is currently unavailable.",
            )
    return backend
