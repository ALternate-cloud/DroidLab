"""Contract tests. All example identifiers are placeholders."""
import json
import unittest
from pathlib import Path

from droidlab.execution import capabilities


SCHEMA = Path(__file__).resolve().parents[1] / "schemas" / "execution-v1.json"


class ExecutionTests(unittest.TestCase):
    def test_only_inspection_is_available(self):
        report = capabilities()
        self.assertEqual(report["schema_version"], 1)
        self.assertEqual(report["supported"], ["capabilities"])
        self.assertEqual(report["mode"], "inspection_only")
        self.assertEqual(json.loads(json.dumps(report)), report)
        self.assertTrue(report["unsupported"]["device"])

    def test_independent_snapshots(self):
        capabilities()["unsupported"]["device"].clear()
        self.assertIn("tap", capabilities()["unsupported"]["device"])

    def test_every_contract_operation_has_a_disposition(self):
        defs = json.loads(SCHEMA.read_text())["definitions"]
        for target, operations in capabilities()["unsupported"].items():
            self.assertEqual(set(operations), set(defs[target + "Operation"]["enum"]))
            self.assertEqual(len(operations), len(set(operations)))

    def test_ui_scope_remains_visible_to_clients(self):
        device = capabilities()["unsupported"]["device"]
        for operation in (
            "live_display", "pointer", "keyboard", "tap", "swipe", "scroll",
            "long_press", "rotate", "set_profile", "set_theme", "set_font_scale",
            "accessibility_tree", "layout_bounds", "touch_size", "contrast",
            "overflow", "screenshot_diff", "inspect_animation", "inspect_transition",
            "run_journey", "set_ui_state", "start_recording", "stop_recording",
        ):
            with self.subTest(operation=operation):
                self.assertIn(operation, device)


try:
    from jsonschema import Draft7Validator
except ImportError:
    Draft7Validator = None


@unittest.skipUnless(Draft7Validator, "python jsonschema required for wire validation")
class WireContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema = json.loads(SCHEMA.read_text())
        Draft7Validator.check_schema(cls.schema)
        cls.validator = Draft7Validator(cls.schema)

    def test_examples_and_discovery(self):
        for message in [capabilities(), *self.schema["examples"]]:
            self.validator.validate(message)

    def test_device_request_requires_target_budget_and_gesture_parameters(self):
        tap = self.schema["examples"][0]
        for field in ("device_id", "project_id", "session_id", "timeout_ms"):
            with self.subTest(field=field):
                self.assertFalse(self.validator.is_valid(
                    {key: value for key, value in tap.items() if key != field}))
        for change in ({"timeout_ms": 0}, {"parameters": {"x": 1}}, {"operation": "unknown"}):
            self.assertFalse(self.validator.is_valid({**tap, **change}))

    def test_unsupported_result_requires_error_and_empty_evidence(self):
        result = self.schema["examples"][1]
        for change in ({"error": {}}, {"artifact_ids": ["example"]}, {"status": "succeeded"}):
            self.assertFalse(self.validator.is_valid({**result, **change}))
