import json
from pathlib import Path
import tempfile
import unittest

from droidlab.projects import import_project
from droidlab.store import connect

try:
    from jsonschema import Draft202012Validator
    from referencing import Registry, Resource
except ImportError:
    Draft202012Validator = None


@unittest.skipUnless(Draft202012Validator, "install jsonschema for schema validation")
class SchemaTests(unittest.TestCase):
    def test_persisted_native_record(self):
        root = Path(__file__).resolve().parents[1]
        base = "https://droidlab.invalid/schemas/"
        resources = {}
        for path in (root / "schemas").glob("*.json"):
            schema = json.loads(path.read_text())
            resources[base + path.name] = Resource.from_contents(schema)
        validator = Draft202012Validator(
            {"$ref": base + "project-v1.json"},
            registry=Registry().with_resources(resources.items()),
        )
        with tempfile.TemporaryDirectory() as tmp:
            con = connect(Path(tmp))
            self.addCleanup(con.close)
            data = import_project(con, str(root / "fixtures/native/nested-kotlin"))
            validator.validate(data)
            del data["metadata"]["modules"]
            self.assertFalse(validator.is_valid(data))
