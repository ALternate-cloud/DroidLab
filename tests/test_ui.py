"""Unit tests for droidlab.ui selectors, keyboard/foreground checks, and PNG decoding."""
import struct
import unittest
import zlib

from droidlab.ui import (
    AmbiguousElementError,
    ElementNotFoundError,
    PNG_SIGNATURE,
    Selector,
    decode_and_validate_png,
    dismiss_keyboard_if_visible,
    parse_foreground_package,
    parse_hierarchy,
    parse_ime_visibility_from_dumpsys,
    resolve_selector,
    select_node,
    wait_for_node,
)


def build_valid_png(width: int = 4, height: int = 4, fill: int = 0x7F) -> bytes:
    """Create a valid RGB PNG image using stdlib zlib."""
    def chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    row = b"\x00" + (bytes([fill, fill, fill]) * width)
    idat = zlib.compress(row * height)
    return PNG_SIGNATURE + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


SAMPLE_XML = b"""<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy rotation="0">
  <node text="DroidLab welcome" class="android.widget.TextView" resource-id="" content-desc="" enabled="true" clickable="false" bounds="[0,0][320,20]" />
  <node text="" class="android.widget.EditText" resource-id="org.droidlab.journey:id/name" content-desc="Name" enabled="true" clickable="true" bounds="[0,20][320,60]" />
  <node text="CONTINUE" class="android.widget.Button" resource-id="" content-desc="" enabled="true" clickable="true" bounds="[0,60][320,110]" />
  <node text="Disabled" class="android.widget.Button" resource-id="org.droidlab.journey:id/disabled_btn" content-desc="" enabled="false" clickable="true" bounds="[0,110][320,150]" />
  <node text="Duplicate" class="android.widget.Button" resource-id="" content-desc="" enabled="true" clickable="true" bounds="[0,150][160,190]" />
  <node text="Duplicate" class="android.widget.Button" resource-id="" content-desc="" enabled="true" clickable="true" bounds="[160,150][320,190]" />
</hierarchy>"""


class UISelectorTests(unittest.TestCase):
    def setUp(self):
        self.nodes = parse_hierarchy(SAMPLE_XML)

    def test_exact_and_case_insensitive_text_matching(self):
        self.assertEqual(
            select_node(self.nodes, Selector(text="DroidLab welcome")).text,
            "DroidLab welcome",
        )
        with self.assertRaises(ElementNotFoundError):
            select_node(self.nodes, Selector(text="Continue", ignore_case=False))
        btn = select_node(
            self.nodes,
            Selector(text="Continue", class_name="android.widget.Button", enabled=True, clickable=True, ignore_case=True),
        )
        self.assertEqual(btn.text, "CONTINUE")
        self.assertEqual(btn.center(), (160, 85))

    def test_resource_id_priority_and_accessibility_selectors(self):
        node = resolve_selector(
            self.nodes,
            (
                Selector(resource_id="org.droidlab.journey:id/name", class_name="android.widget.EditText"),
                Selector(content_desc="Name", class_name="android.widget.EditText"),
            ),
        )
        self.assertEqual(node.resource_id, "org.droidlab.journey:id/name")
        short_id_node = select_node(self.nodes, Selector(resource_id="name"))
        self.assertEqual(short_id_node.content_desc, "Name")
        desc_node = select_node(self.nodes, Selector(content_desc="name", ignore_case=True))
        self.assertEqual(desc_node.center(), (160, 40))

    def test_ambiguous_disabled_and_missing_elements(self):
        with self.assertRaises(AmbiguousElementError):
            select_node(self.nodes, Selector(text="Duplicate"))
        with self.assertRaises(ElementNotFoundError) as disabled_ctx:
            select_node(self.nodes, Selector(text="Disabled", enabled=True))
        self.assertIn("disabled", str(disabled_ctx.exception).lower())
        self.assertEqual(select_node(self.nodes, Selector(text="Disabled", enabled=False)).text, "Disabled")
        with self.assertRaises(ElementNotFoundError):
            select_node(self.nodes, Selector(text="Absent"))

    def test_delayed_ui_availability_and_fresh_hierarchy_polling(self):
        dumps = [
            b"<hierarchy><node text='Loading' enabled='true' clickable='false' bounds='[0,0][10,10]'/></hierarchy>",
            b"<hierarchy><node text='Loading' enabled='true' clickable='false' bounds='[0,0][10,10]'/></hierarchy>",
            b"<hierarchy><node text='Hello Ada' enabled='true' clickable='false' bounds='[0,0][100,20]'/></hierarchy>",
        ]
        clock = {"t": 0.0}

        def hierarchy():
            return dumps.pop(0)

        node, xml = wait_for_node(
            hierarchy,
            Selector(text="Hello Ada"),
            timeout_seconds=10.0,
            poll_interval_seconds=1.0,
            sleep_fn=lambda s: clock.__setitem__("t", clock["t"] + s),
            monotonic_fn=lambda: clock["t"],
        )
        self.assertEqual(node.text, "Hello Ada")
        self.assertIn(b"Hello Ada", xml)
        self.assertEqual(clock["t"], 2.0)

    def test_ime_visibility_visible_hidden_unknown_and_foreground_checks(self):
        # Visible via mInputShown=true
        vis, _ = parse_ime_visibility_from_dumpsys("mInputShown=true mShowRequested=true")
        self.assertIs(vis, True)
        # Visible via API 35 isInputViewShown=true
        vis_35, _ = parse_ime_visibility_from_dumpsys("isInputViewShown=true")
        self.assertIs(vis_35, True)
        # Hidden via window InputMethod fallback
        hid, _ = parse_ime_visibility_from_dumpsys("", "Window{123 u0 InputMethod}\n  mHasSurface=false")
        self.assertIs(hid, False)
        # Unknown when neither dumpsys exposes visibility
        unk, _ = parse_ime_visibility_from_dumpsys("unrecognized fields", "")
        self.assertIsNone(unk)

        # Foreground parsing
        fg_ok, _ = parse_foreground_package(
            "mCurrentFocus=Window{123 u0 org.droidlab.journey/org.droidlab.journey.Main}",
            "",
            "org.droidlab.journey",
        )
        self.assertIs(fg_ok, True)
        fg_other, _ = parse_foreground_package(
            "mCurrentFocus=Window{999 u0 com.android.launcher3/.Launcher}",
            "",
            "org.droidlab.journey",
        )
        self.assertIs(fg_other, False)

    def test_dismiss_keyboard_never_sends_back_when_hidden_or_unknown(self):
        for im_dump, expected_action in (
            (b"mInputShown=false\n", "skipped_not_visible"),
            (b"no visibility field\n", "skipped_unknown"),
        ):
            calls: list[tuple[str, ...]] = []

            def adb_fn(*args, dump=im_dump):
                calls.append(args)
                if args == ("shell", "dumpsys", "input_method"):
                    return dump
                if args[:2] == ("shell", "dumpsys"):
                    return b"mCurrentFocus=Window{1 u0 org.droidlab.journey/org.droidlab.journey.Main}\n"
                return b""

            res = dismiss_keyboard_if_visible(adb_fn, "org.droidlab.journey")
            self.assertEqual(res["action"], expected_action)
            self.assertIs(res["foreground_ok"], True)
            self.assertNotIn(("shell", "input", "keyevent", "4"), calls)

        # When visible=True, sends BACK once and verifies foreground
        vis_calls: list[tuple[str, ...]] = []
        state = {"shown": True}

        def adb_vis(*args):
            vis_calls.append(args)
            if args == ("shell", "input", "keyevent", "4"):
                state["shown"] = False
                return b""
            if args == ("shell", "dumpsys", "input_method"):
                return b"mInputShown=true\n" if state["shown"] else b"mInputShown=false\n"
            if args[:2] == ("shell", "dumpsys"):
                return b"mCurrentFocus=Window{1 u0 org.droidlab.journey/org.droidlab.journey.Main}\n"
            return b""

        res_vis = dismiss_keyboard_if_visible(adb_vis, "org.droidlab.journey")
        self.assertEqual(res_vis["action"], "dismissed_with_back")
        self.assertIs(res_vis["ime_visible_after"], False)
        self.assertIs(res_vis["foreground_ok"], True)
        self.assertEqual(vis_calls.count(("shell", "input", "keyevent", "4")), 1)

    def test_png_decode_and_integrity_validation(self):
        raw = build_valid_png(12, 8, fill=0xAA)
        info = decode_and_validate_png(raw)
        self.assertTrue(info["valid_png"])
        self.assertEqual((info["width"], info["height"]), (12, 8))
        self.assertEqual(info["decoded_bytes"], 8 * (1 + 12 * 3))

        # Corrupt a byte inside IDAT/CRC
        corrupted = bytearray(raw)
        corrupted[-15] ^= 0xFF
        with self.assertRaises(ValueError):
            decode_and_validate_png(bytes(corrupted))
        with self.assertRaises(ValueError):
            decode_and_validate_png(b"not a png")
