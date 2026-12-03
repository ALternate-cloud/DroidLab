import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from droidlab.android import doctor, inspect_apk
from droidlab.errors import LabError


class AndroidTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_missing_tools(self):
        with patch.dict(os.environ, {"ANDROID_HOME": str(self.root), "PATH": ""}, clear=True):
            report = doctor()
            self.assertFalse(report["capabilities"]["inspect_apk"])
            self.assertIn("aapt2", report["missing"])
            path = self.root / "sample.apk"
            path.touch()
            with self.assertRaises(LabError) as error:
                inspect_apk(path)
            self.assertEqual(error.exception.code, "missing_sdk_tool")

    def test_missing_input(self):
        with self.assertRaises(LabError) as error:
            inspect_apk(self.root / "absent.apk")
        self.assertEqual(error.exception.code, "missing_source")

    def test_real_sdk(self):
        report = doctor()
        if not report["capabilities"]["generate_fixture"]:
            self.skipTest("Requires aapt2 and a platform android.jar")
        apk = self.root / "generated fixture.apk"
        manifest = Path(__file__).parent / "fixtures/apk/AndroidManifest.xml"
        subprocess.run([report["tools"]["aapt2"], "link", "-I", report["android_jar"],
                        "--manifest", str(manifest), "-o", str(apk)], check=True, timeout=30)
        result = inspect_apk(apk)
        self.assertEqual(result["package"], "org.droidlab.fixture")
        self.assertEqual(result["launch_activity"], "org.droidlab.fixture.MainActivity")
        self.assertEqual((result["min_sdk"], result["target_sdk"]), ("23", "35"))
        self.assertEqual((result["version_code"], result["version_name"]), ("7", "1.2"))
        self.assertIn("android.permission.INTERNET", result["permissions"])
        self.assertEqual(result["sha256"], hashlib.sha256(apk.read_bytes()).hexdigest())
        apk.write_bytes(b"broken")
        with self.assertRaises(LabError) as error:
            inspect_apk(apk)
        self.assertEqual(error.exception.code, "invalid_apk")
