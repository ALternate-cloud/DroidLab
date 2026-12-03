import json
from pathlib import Path
import shutil
import tempfile
import unittest

from droidlab.errors import LabError
from droidlab.native import inspect_native

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures/native"


class NativeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "source"
        shutil.copytree(FIXTURES / "root-groovy", self.root)

    def test_samples(self):
        for name, module, namespace, activity in [
            ("root-groovy", ":", "org.droidlab.simple", "Main"),
            ("nested-kotlin", ":clients:mobile", "org.droidlab.nested", "Home"),
        ]:
            with self.subTest(name=name):
                result = inspect_native(FIXTURES / name)
                self.assertEqual(json.loads(json.dumps(result)), result)
                app, = result["modules"]
                self.assertEqual(app["module"], module)
                for key, value in dict(package=namespace + ".app", compile_sdk=35,
                                       min_sdk=23, target_sdk=35,
                                       launch_activity=namespace + "." + activity).items():
                    self.assertEqual(app[key]["value"], value)
                    self.assertTrue((FIXTURES / name / app[key]["evidence"]).is_file())

    def test_expression_stays_unknown(self):
        script = self.root / "build.gradle"
        script.write_text(script.read_text().replace("'org.droidlab.simple.app'",
                                                     "'org.droidlab.' + suffix"))
        self.assertIsNone(inspect_native(self.root)["modules"][0]["package"]["value"])

    def test_dynamic_variant(self):
        script = self.root / "build.gradle"
        script.write_text(script.read_text() + "\nandroid { buildTypes { debug { applicationIdSuffix '.dev' } } }")
        self.assertIsNone(inspect_native(self.root)["modules"][0]["package"]["value"])

    def test_imported_script_and_wrapper_stay_inert(self):
        marker = self.root / "ran"
        script = self.root / "build.gradle"
        script.write_text(script.read_text() + "\nfile('ran').text = 'executed'\n")
        wrapper = self.root / "gradlew"
        wrapper.write_text("#!/bin/sh\ntouch ran\n")
        wrapper.chmod(0o755)
        inspect_native(self.root)
        self.assertFalse(marker.exists())

    def test_conditional_override_is_unresolved(self):
        script = self.root / "build.gradle"
        script.write_text(script.read_text().replace("minSdk 23",
                          "minSdk 23\n        if (flag) { minSdk 26 }"))
        self.assertIsNone(inspect_native(self.root)["modules"][0]["min_sdk"]["value"])

    def test_multiline_computed_package(self):
        script = self.root / "build.gradle"
        script.write_text(script.read_text().replace("'org.droidlab.simple.app'",
                           "'org.droidlab.simple.app'\n            .plus(suffix)"))
        self.assertIsNone(inspect_native(self.root)["modules"][0]["package"]["value"])

    def test_disabled_root_plugin(self):
        script = self.root / "build.gradle"
        script.write_text(script.read_text().replace("version '9.0.1'", "version '9.0.1' apply(false)"))
        with self.assertRaises(LabError):
            inspect_native(self.root)

    def test_flutter_wrapper(self):
        (self.root / "pubspec.yaml").write_text("dependencies:\n  flutter:\n    sdk: flutter\n")
        with self.assertRaises(LabError) as error:
            inspect_native(self.root)
        self.assertEqual(error.exception.code, "unsupported_framework")

    def test_catalog_plugin_id_controls_detection(self):
        catalog = self.root / "gradle/libs.versions.toml"
        catalog.parent.mkdir()
        script = self.root / "build.gradle"
        script.write_text(script.read_text().replace("id 'com.android.application' version '9.0.1'",
                                                     "alias(libs.plugins.android.application)"))
        for plugin in ("com.android.application", "com.android.library"):
            catalog.write_text('[plugins]\nandroid-application = { id = "' + plugin + '", version.ref = "agp" }')
            if plugin == "com.android.application":
                self.assertEqual(inspect_native(self.root)["modules"][0]["module"], ":")
            else:
                with self.assertRaises(LabError):
                    inspect_native(self.root)

    def test_catalog_can_use_a_custom_alias(self):
        catalog = self.root / "gradle/libs.versions.toml"
        catalog.parent.mkdir()
        catalog.write_text('[plugins]\nmobile-app = "com.android.application:9.0.1"')
        script = self.root / "build.gradle"
        script.write_text(script.read_text().replace("id 'com.android.application' version '9.0.1'",
                                                     "alias(libs.plugins.mobile.app)").replace(
                                                         "compileSdk 35", "compileSdk libs.versions.sdk.get().toInt()"))
        module, = inspect_native(self.root)["modules"]
        self.assertEqual(module["compile_sdk"], {"value": None, "evidence": "build.gradle"})

    def test_invalid_catalog_is_typed(self):
        catalog = self.root / "gradle/libs.versions.toml"
        catalog.parent.mkdir()
        catalog.write_text("[plugins")
        with self.assertRaises(LabError) as error:
            inspect_native(self.root)
        self.assertEqual(error.exception.code, "invalid_source")

    def test_escape(self):
        (self.root / "src/main").rename(self.root.parent / "outside")
        (self.root / "src/main").symlink_to(self.root.parent / "outside")
        with self.assertRaises(LabError):
            inspect_native(self.root)

    def test_large_input(self):
        (self.root / "build.gradle").write_bytes(b" " * 1048577)
        with self.assertRaises(LabError):
            inspect_native(self.root)

    def test_intent_filter_pair(self):
        path = self.root / "src/main/AndroidManifest.xml"
        path.write_text(path.read_text().replace("<category", "</intent-filter><intent-filter><category"))
        self.assertIsNone(inspect_native(self.root)["modules"][0]["launch_activity"]["value"])
