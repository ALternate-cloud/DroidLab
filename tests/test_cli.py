import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class Commands(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.state = self.base / "state"

    def cli(self, *args, success=True):
        proc = subprocess.run(
            [sys.executable, "-m", "droidlab", "--state", str(self.state), *map(str, args)],
            cwd=ROOT, capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode == 0, success, proc.stdout + proc.stderr)
        return json.loads(proc.stdout)

    def test_config_error(self):
        (self.base / "droidlab.json").write_text('{"schema_version":false}')
        result = self.cli("import", self.base, success=False)
        self.assertEqual(result["error"]["code"], "invalid_config")

    def test_missing(self):
        result = self.cli("import", self.base / "absent", success=False)
        self.assertEqual(result["error"]["code"], "missing_source")

    def test_state(self):
        self.assertEqual(self.cli("list")["data"], [])
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o700)

    def test_unknown(self):
        self.assertEqual(self.cli("inspect", "absent", success=False)["error"]["code"], "unknown_project")

    def test_github_requires_commit(self):
        result = self.cli("import", "https://github.com/example/project", success=False)
        self.assertEqual(result["error"]["code"], "invalid_revision")

    def test_isolation_duplicate_and_persistence(self):
        import shutil
        projects = []
        for prefix in ("first", "second"):
            path = self.base / prefix / "sample"
            shutil.copytree(ROOT / "fixtures/native/root-groovy", path)
            data = self.cli("import", path)["data"]
            projects.append(data)
            self.assertEqual(self.cli("inspect", data["id"])["data"], data)
        self.assertNotEqual(projects[0]["id"], projects[1]["id"])
        self.assertEqual(self.cli("import", path, success=False)["error"]["code"], "duplicate_import")
        self.assertEqual(self.cli("list")["data"], projects)

    def test_unsafe_store(self):
        self.state.symlink_to(self.base)
        self.assertEqual(self.cli("list", success=False)["error"]["code"], "unsafe_state")

    def test_invalid_arguments(self):
        self.assertEqual(self.cli("unknown", success=False)["error"]["code"], "invalid_arguments")

    def test_apk_cli(self):
        from droidlab.android import doctor
        import shutil
        sdk = doctor()
        if not sdk["capabilities"]["generate_fixture"]:
            self.skipTest("aapt2 and android.jar required")
        path = self.base / "first.apk"
        path.write_bytes(b"bad input")
        self.assertEqual(self.cli("import", path, success=False)["error"]["code"], "invalid_apk")
        path.unlink()
        subprocess.run([sdk["tools"]["aapt2"], "link", "-I", sdk["android_jar"],
                        "--manifest", str(ROOT / "tests/fixtures/apk/AndroidManifest.xml"),
                        "-o", str(path)], check=True)
        record = self.cli("import", path)["data"]
        self.assertEqual(record["metadata"]["sha256"], record["source"]["sha256"])
        copy = self.base / "alias.apk"
        shutil.copyfile(path, copy)
        self.assertEqual(self.cli("import", copy, success=False)["error"]["code"], "duplicate_import")

    def test_unsupported_framework(self):
        (self.base / "package.json").write_text('{"dependencies":{"expo":"*"}}')
        result = self.cli("import", self.base, success=False)
        self.assertEqual(result["error"]["code"], "unsupported_framework")
