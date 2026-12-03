# Generate the APK inspection fixture

From the repository root, run the following in Bash with Python 3 and an existing Linux Android SDK. Set `ANDROID_HOME` to the SDK directory if it is outside `~/Android/Sdk`. The recipe selects the same build tools and platform JAR as DroidLab.

```bash
set -e
work=$(mktemp -d)
aapt2=$(python3 -c 'from droidlab.android import doctor; print(doctor()["tools"]["aapt2"])')
jar=$(python3 -c 'from droidlab.android import doctor; print(doctor()["android_jar"])')
"$aapt2" version
"$aapt2" link -I "$jar" --manifest tests/fixtures/apk/AndroidManifest.xml -o "$work/fixture.apk"
"$aapt2" dump badging "$work/fixture.apk"
sha256sum "$work/fixture.apk"
python3 -c 'import json, sys; from pathlib import Path; from droidlab.android import inspect_apk; print(json.dumps(inspect_apk(Path(sys.argv[1])), indent=2))' "$work/fixture.apk"
python3 -m unittest -v tests.test_android
```

The checked-in manifest is the complete fixture source. The unsigned APK contains a compiled manifest and declares a launcher activity for metadata inspection. It contains no activity implementation. SDK versions can change the binary digest. The capture in `proof.txt` records one local build and inspection.
