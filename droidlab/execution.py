"""Execution v1 contracts for future backends. Only capabilities() is implemented.

The JSON Schema describes messages on the wire. Its examples are hypothetical
contract examples. Discovery is static and does not enumerate devices or hosts.
"""
from collections.abc import Iterator
from typing import Protocol, TypedDict


class Request(TypedDict):
    schema_version: int
    kind: str
    request_id: str
    project_id: str
    backend_id: str
    operation: str
    timeout_ms: int
    parameters: dict


class BatchRequest(Request):
    run_id: str


class DeviceRequest(Request):
    device_id: str
    session_id: str


class Backend(Protocol):
    """Batch and lease operations. Every call has an explicit target and budget."""

    def capabilities(self) -> dict: ...
    def execute(self, request: BatchRequest | DeviceRequest) -> dict: ...
    def events(self, request: BatchRequest | DeviceRequest) -> Iterator[dict]: ...


class Device(Protocol):
    """Operations on a single leased device, using its explicit serial."""

    def capabilities(self) -> dict: ...
    def execute(self, request: DeviceRequest) -> dict: ...


_BATCH = (
    "build", "accept_apk", "boot", "install", "launch", "test", "status",
    "cancel", "events", "collect_artifacts", "teardown",
)
_SESSION = (
    "open", "status", "events", "disconnect", "reconnect", "cancel", "expire", "close",
)
_DEVICE = (
    "live_display", "pointer", "keyboard", "tap", "swipe", "scroll", "long_press",
    "rotate", "install", "launch", "relaunch", "set_profile", "set_theme",
    "set_font_scale", "set_locale", "accessibility_tree", "layout_bounds",
    "touch_size", "contrast", "overflow", "screenshot", "screenshot_diff",
    "start_recording", "stop_recording", "inspect_animation", "inspect_transition",
    "run_journey", "set_ui_state", "logcat", "crash", "anr", "startup", "cpu",
    "memory", "frames", "network", "input_latency", "client_resources",
)


def capabilities() -> dict:
    """Return a fresh JSON-serializable description of this implementation."""
    return {
        "schema_version": 1,
        "kind": "capabilities",
        "mode": "inspection_only",
        "supported": ["capabilities"],
        "unsupported": {
            "batch": list(_BATCH),
            "session": list(_SESSION),
            "device": list(_DEVICE),
        },
        "reason": "No execution backend is implemented.",
    }
