"""Reusable Android UI selector, keyboard/foreground check, and PNG validation helpers."""
from collections.abc import Sequence
from dataclasses import dataclass
import hashlib
import re
import struct
import time
import xml.etree.ElementTree as ET
import zlib

from .errors import LabError

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_COLOR_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}


class UISelectorError(RuntimeError):
    """Base error for UI node discovery failures."""


class ElementNotFoundError(UISelectorError):
    """Raised when no UI node satisfies the selector."""


class AmbiguousElementError(UISelectorError):
    """Raised when multiple UI nodes match a selector expecting a unique target."""


@dataclass(frozen=True)
class UINode:
    """Normalized representation of one Android UI hierarchy node."""

    text: str
    content_desc: str
    resource_id: str
    class_name: str
    package: str
    enabled: bool
    clickable: bool
    focusable: bool
    focused: bool
    bounds: tuple[int, int, int, int] | None

    @classmethod
    def from_element(cls, elem: ET.Element) -> "UINode":
        """Build a UINode from a uiautomator XML <node> element."""
        coords = re.findall(r"\d+", elem.get("bounds") or "")
        bounds = tuple(map(int, coords)) if len(coords) == 4 else None
        return cls(
            text=elem.get("text") or "",
            content_desc=elem.get("content-desc") or "",
            resource_id=elem.get("resource-id") or "",
            class_name=elem.get("class") or "",
            package=elem.get("package") or "",
            enabled=(elem.get("enabled") or "true").lower() == "true",
            clickable=(elem.get("clickable") or "false").lower() == "true",
            focusable=(elem.get("focusable") or "false").lower() == "true",
            focused=(elem.get("focused") or "false").lower() == "true",
            bounds=bounds,  # type: ignore[arg-type]
        )

    def center(self) -> tuple[int, int]:
        """Return the integer tap center (x, y) from node bounds."""
        if self.bounds is None:
            raise UISelectorError(f"Node has invalid or missing bounds: {self}")
        x1, y1, x2, y2 = self.bounds
        return (x1 + x2) // 2, (y1 + y2) // 2


@dataclass(frozen=True)
class Selector:
    """Composable Android UI element selector."""

    resource_id: str | None = None
    text: str | None = None
    content_desc: str | None = None
    label: str | None = None
    class_name: str | None = None
    enabled: bool | None = True
    clickable: bool | None = None
    ignore_case: bool = False

    def describe(self) -> str:
        """Return a concise human-readable description of active criteria."""
        parts = []
        for field_name in ("resource_id", "text", "content_desc", "label", "class_name", "enabled", "clickable"):
            val = getattr(self, field_name)
            if val is not None:
                parts.append(f"{field_name}={val!r}")
        if self.ignore_case:
            parts.append("ignore_case=True")
        return f"Selector({', '.join(parts)})"


def _str_matches(actual: str, expected: str, ignore_case: bool) -> bool:
    if ignore_case:
        return actual.casefold() == expected.casefold()
    return actual == expected


def _resource_id_matches(actual: str, expected: str) -> bool:
    if not actual:
        return False
    if ":" in expected or "/" in expected:
        return actual == expected
    return actual == expected or actual.endswith(f":id/{expected}")


def _matches_attributes(node: UINode, selector: Selector) -> bool:
    if selector.resource_id is not None and not _resource_id_matches(node.resource_id, selector.resource_id):
        return False
    if selector.text is not None and not _str_matches(node.text, selector.text, selector.ignore_case):
        return False
    if selector.content_desc is not None and not _str_matches(node.content_desc, selector.content_desc, selector.ignore_case):
        return False
    if selector.label is not None and not (
        _str_matches(node.text, selector.label, selector.ignore_case)
        or _str_matches(node.content_desc, selector.label, selector.ignore_case)
    ):
        return False
    if selector.class_name is not None and node.class_name != selector.class_name:
        return False
    if selector.clickable is not None and node.clickable != selector.clickable:
        return False
    return True


def parse_hierarchy(xml_bytes: bytes) -> list[UINode]:
    """Parse a uiautomator XML dump into a flat list of UINode objects."""
    root = ET.fromstring(xml_bytes)
    return [UINode.from_element(elem) for elem in root.iter("node")]


def find_nodes(nodes: Sequence[UINode], selector: Selector) -> list[UINode]:
    """Return all UINodes matching selector criteria."""
    matches = []
    for node in nodes:
        if not _matches_attributes(node, selector):
            continue
        if selector.enabled is not None and node.enabled != selector.enabled:
            continue
        matches.append(node)
    return matches


def select_node(nodes: Sequence[UINode], selector: Selector) -> UINode:
    """Select a unique UINode matching selector, failing clearly on 0 or >1 matches."""
    matches = find_nodes(nodes, selector)
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise AmbiguousElementError(
            f"Ambiguous UI match ({len(matches)} nodes) for {selector.describe()}"
        )
    if selector.enabled is True:
        disabled = [n for n in nodes if _matches_attributes(n, selector) and not n.enabled]
        if disabled:
            raise ElementNotFoundError(
                f"UI node disabled ({len(disabled)} disabled match) for {selector.describe()}"
            )
    raise ElementNotFoundError(f"UI node not found for {selector.describe()}")


def resolve_selector(nodes: Sequence[UINode], selectors: Selector | Sequence[Selector]) -> UINode:
    """Resolve the first matching selector in priority order (e.g. resource_id before label)."""
    candidates = (selectors,) if isinstance(selectors, Selector) else tuple(selectors)
    if not candidates:
        raise ValueError("At least one Selector is required")
    last_error: ElementNotFoundError | None = None
    for selector in candidates:
        try:
            return select_node(nodes, selector)
        except AmbiguousElementError:
            raise
        except ElementNotFoundError as exc:
            last_error = exc
    assert last_error is not None
    raise last_error


def wait_for_node(
    hierarchy_fn,
    selectors: Selector | Sequence[Selector],
    timeout_seconds: float = 20.0,
    poll_interval_seconds: float = 1.0,
    sleep_fn=time.sleep,
    monotonic_fn=time.monotonic,
) -> tuple[UINode, bytes]:
    """Poll fresh UI hierarchy dumps until a unique target node appears or timeout expires."""
    deadline = monotonic_fn() + max(0.0, timeout_seconds)
    last_error: Exception | None = None
    while True:
        xml_bytes = hierarchy_fn()
        nodes = parse_hierarchy(xml_bytes)
        try:
            node = resolve_selector(nodes, selectors)
            return node, xml_bytes
        except AmbiguousElementError:
            raise
        except ElementNotFoundError as exc:
            last_error = exc
        if monotonic_fn() >= deadline:
            assert last_error is not None
            raise last_error
        sleep_fn(poll_interval_seconds)


def parse_ime_visibility_from_dumpsys(input_method_dump: str, window_dump: str = "") -> tuple[bool | None, dict]:
    """Infer IME visibility safely across Android versions without assuming fixed fields."""
    diag: dict = {"input_method_signal": None, "window_signal": None}

    for pattern in (
        r"\bmInputShown=(true|false)\b",
        r"\bmIsInputViewShown=(true|false)\b",
        r"\bisInputViewShown=(true|false)\b",
    ):
        match = re.search(pattern, input_method_dump)
        if match:
            diag["input_method_signal"] = match.group(1) == "true"
            diag["input_method_field"] = match.group(0)
            break

    if window_dump:
        in_ime_block = False
        ime_lines: list[str] = []
        for line in window_dump.splitlines():
            if "Window{" in line:
                in_ime_block = "InputMethod" in line
            if in_ime_block:
                ime_lines.append(line)
        block = "\n".join(ime_lines)
        if block:
            has_surface = re.search(r"\bmHasSurface=(true|false)\b", block)
            is_visible = re.search(r"\bisVisible=(true|false)\b", block)
            view_vis = re.search(r"\bmViewVisibility=0x([0-9a-fA-F]+)\b", block)
            if has_surface and has_surface.group(1) == "false":
                diag["window_signal"] = False
            elif is_visible:
                diag["window_signal"] = is_visible.group(1) == "true"
            elif view_vis:
                diag["window_signal"] = int(view_vis.group(1), 16) == 0
            elif has_surface and has_surface.group(1) == "true":
                diag["window_signal"] = True

    if diag["input_method_signal"] is not None:
        return diag["input_method_signal"], diag
    return diag["window_signal"], diag


def detect_ime_visibility(adb_device_fn) -> tuple[bool | None, dict]:
    """Query Android input_method and window diagnostics to determine IME visibility."""
    im_text = ""
    win_text = ""
    errors: dict[str, str] = {}
    try:
        im_text = adb_device_fn("shell", "dumpsys", "input_method").decode(errors="replace")
    except Exception as exc:
        errors["dumpsys_input_method"] = f"{type(exc).__name__}: {exc}"
    try:
        win_text = adb_device_fn("shell", "dumpsys", "window", "InputMethod").decode(errors="replace")
    except Exception as exc:
        errors["dumpsys_window_inputmethod"] = f"{type(exc).__name__}: {exc}"
    visible, diag = parse_ime_visibility_from_dumpsys(im_text, win_text)
    if errors:
        diag["errors"] = errors
    return visible, diag


def parse_foreground_package(window_dump: str, activities_dump: str, package: str) -> tuple[bool | None, dict]:
    """Check whether package holds foreground focus across Android dumpsys outputs."""
    patterns = (
        ("mCurrentFocus", r"mCurrentFocus=Window\{[^\}]*\s([A-Za-z0-9_.$]+)/"),
        ("mFocusedApp", r"mFocusedApp=ActivityRecord\{[^\}]*\s([A-Za-z0-9_.$]+)/"),
        ("topResumedActivity", r"topResumedActivity=ActivityRecord\{[^\}]*\s([A-Za-z0-9_.$]+)/"),
        ("mResumedActivity", r"mResumedActivity:\s*ActivityRecord\{[^\}]*\s([A-Za-z0-9_.$]+)/"),
        ("ResumedActivity", r"ResumedActivity:\s*ActivityRecord\{[^\}]*\s([A-Za-z0-9_.$]+)/"),
    )
    observed: dict[str, str] = {}
    combined = f"{window_dump}\n{activities_dump}"
    for key, regex in patterns:
        match = re.search(regex, combined)
        if match:
            observed[key] = match.group(1)

    if not observed:
        return None, {"observed": observed}
    if any(pkg == package for pkg in observed.values()):
        return True, {"observed": observed}
    return False, {"observed": observed}


def verify_foreground_package(adb_device_fn, package: str) -> tuple[bool | None, dict]:
    """Query Android window and activity dumps to verify package is in the foreground."""
    win_text = ""
    act_text = ""
    errors: dict[str, str] = {}
    try:
        win_text = adb_device_fn("shell", "dumpsys", "window", "displays").decode(errors="replace")
    except Exception as exc:
        errors["dumpsys_window_displays"] = f"{type(exc).__name__}: {exc}"
    try:
        act_text = adb_device_fn("shell", "dumpsys", "activity", "activities").decode(errors="replace")
    except Exception as exc:
        errors["dumpsys_activity_activities"] = f"{type(exc).__name__}: {exc}"
    fg_ok, diag = parse_foreground_package(win_text, act_text, package)
    if errors:
        diag["errors"] = errors
    return fg_ok, diag


def require_foreground_package(
    adb_device_fn,
    package: str,
    *,
    attempts: int = 4,
    retry_delay_seconds: float = 0.5,
    sleep_fn=time.sleep,
) -> dict:
    """Affirmatively verify package holds foreground focus using bounded retries."""
    total_attempts = max(1, attempts)
    last_ok: bool | None = None
    last_diag: dict = {}
    for attempt in range(1, total_attempts + 1):
        fg_ok, fg_diag = verify_foreground_package(adb_device_fn, package)
        if fg_ok is True:
            return {
                "verified": True,
                "foreground_ok": True,
                "attempts": attempt,
                "package": package,
                **fg_diag,
            }
        last_ok = fg_ok
        last_diag = fg_diag
        if attempt < total_attempts and retry_delay_seconds > 0:
            sleep_fn(retry_delay_seconds)

    diag_payload = {
        "verified": False,
        "foreground_ok": last_ok,
        "attempts": total_attempts,
        "package": package,
        **last_diag,
    }
    if last_ok is False:
        raise LabError(
            "foreground_mismatch",
            f"Unexpected foreground app instead of '{package}': {last_diag}",
            details={"foreground": diag_payload},
        )
    raise LabError(
        "foreground_unknown",
        f"Unable to affirmatively verify foreground package '{package}' after {total_attempts} attempts: {last_diag}",
        details={"foreground": diag_payload},
    )


def dismiss_keyboard_if_visible(
    adb_device_fn,
    package: str,
    *,
    sleep_fn=time.sleep,
    foreground_attempts: int = 3,
    foreground_retry_delay_seconds: float = 0.25,
) -> dict:
    """Dismiss the soft keyboard only if explicitly visible, then verify foreground app."""
    def check_fg_bounded() -> tuple[bool | None, dict]:
        fg_ok: bool | None = None
        fg_diag: dict = {}
        total = max(1, foreground_attempts)
        for attempt in range(1, total + 1):
            fg_ok, fg_diag = verify_foreground_package(adb_device_fn, package)
            if fg_ok is True:
                return True, {**fg_diag, "attempts": attempt}
            if attempt < total and foreground_retry_delay_seconds > 0:
                sleep_fn(foreground_retry_delay_seconds)
        return fg_ok, {**fg_diag, "attempts": total}

    visible, ime_diag = detect_ime_visibility(adb_device_fn)
    if visible is True:
        adb_device_fn("shell", "input", "keyevent", "4")
        after_visible, after_diag = detect_ime_visibility(adb_device_fn)
        fg_ok, fg_diag = check_fg_bounded()
        return {
            "action": "dismissed_with_back",
            "ime_visible_before": True,
            "ime_visible_after": after_visible,
            "foreground_ok": fg_ok,
            "before_diag": ime_diag,
            "after_diag": after_diag,
            "foreground_diag": fg_diag,
        }
    fg_ok, fg_diag = check_fg_bounded()
    return {
        "action": "skipped_not_visible" if visible is False else "skipped_unknown",
        "ime_visible_before": visible,
        "foreground_ok": fg_ok,
        "before_diag": ime_diag,
        "foreground_diag": fg_diag,
    }


def decode_and_validate_png(raw: bytes) -> dict:
    """Decode and validate PNG signature, chunk CRCs, IHDR dimensions, and zlib IDAT stream."""
    if not raw.startswith(PNG_SIGNATURE):
        raise ValueError("Invalid PNG signature")
    pos = len(PNG_SIGNATURE)
    ihdr_info: dict | None = None
    idat_parts: list[bytes] = []
    saw_iend = False
    chunk_count = 0

    while pos < len(raw):
        if pos + 12 > len(raw):
            raise ValueError("Truncated PNG chunk header")
        length = struct.unpack(">I", raw[pos:pos + 4])[0]
        chunk_type = raw[pos + 4:pos + 8]
        data_end = pos + 8 + length
        if data_end + 4 > len(raw):
            raise ValueError(f"Truncated PNG chunk payload for {chunk_type!r}")
        data = raw[pos + 8:data_end]
        expected_crc = struct.unpack(">I", raw[data_end:data_end + 4])[0]
        actual_crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
        if actual_crc != expected_crc:
            raise ValueError(f"PNG CRC mismatch in {chunk_type!r}")
        chunk_count += 1

        if chunk_type == b"IHDR":
            if len(data) != 13:
                raise ValueError("Invalid IHDR length")
            width, height, bit_depth, color_type, comp, flt, interlace = struct.unpack(">IIBBBBB", data)
            if width <= 0 or height <= 0:
                raise ValueError(f"Invalid PNG dimensions: {width}x{height}")
            if comp != 0 or flt != 0 or color_type not in _COLOR_CHANNELS:
                raise ValueError("Unsupported PNG header parameters")
            ihdr_info = {
                "width": width,
                "height": height,
                "bit_depth": bit_depth,
                "color_type": color_type,
                "interlace": interlace,
            }
        elif chunk_type == b"IDAT":
            idat_parts.append(data)
        elif chunk_type == b"IEND":
            saw_iend = True
            pos = data_end + 4
            break
        pos = data_end + 4

    if ihdr_info is None:
        raise ValueError("Missing PNG IHDR chunk")
    if not saw_iend:
        raise ValueError("Missing PNG IEND chunk")
    if not idat_parts:
        raise ValueError("Missing PNG IDAT image data")

    decompressed = zlib.decompress(b"".join(idat_parts))
    if ihdr_info["interlace"] == 0:
        channels = _COLOR_CHANNELS[ihdr_info["color_type"]]
        row_bits = ihdr_info["width"] * channels * ihdr_info["bit_depth"]
        row_bytes = (row_bits + 7) // 8
        expected_len = ihdr_info["height"] * (1 + row_bytes)
        if len(decompressed) != expected_len:
            raise ValueError(
                f"Decoded PNG byte count mismatch: got {len(decompressed)}, expected {expected_len}"
            )

    return {
        "valid_png": True,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "size_bytes": len(raw),
        "chunks": chunk_count,
        "decoded_bytes": len(decompressed),
        **ihdr_info,
    }
