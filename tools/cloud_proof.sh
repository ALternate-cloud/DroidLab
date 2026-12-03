#!/bin/bash
set -euo pipefail
mkdir -p /tmp/proof/classes /tmp/proof/dex evidence
SDK="${ANDROID_HOME:?}"
export PATH="$SDK/cmdline-tools/latest/bin:$SDK/platform-tools:$SDK/emulator:$PATH"
BT="$SDK/build-tools/35.0.0"
JAR="$SDK/platforms/android-35/android.jar"
sdkmanager 'platforms;android-35' 'build-tools;35.0.0' 'emulator' 'system-images;android-35;google_apis;x86_64' >/dev/null
test -e /dev/kvm
sudo chmod 666 /dev/kvm
"$SDK/emulator/emulator" -accel-check
"$BT/aapt2" link -I "$JAR" --manifest fixtures/journey/AndroidManifest.xml -o /tmp/proof/base.apk
javac --release 8 -cp "$JAR" -d /tmp/proof/classes fixtures/journey/Main.java
"$BT/d8" --lib "$JAR" --min-api 23 --output /tmp/proof/dex /tmp/proof/classes/org/droidlab/journey/Main.class
(cd /tmp/proof/dex && zip -q /tmp/proof/base.apk classes.dex)
"$BT/zipalign" 4 /tmp/proof/base.apk /tmp/proof/aligned.apk
keytool -genkeypair -keystore /tmp/proof/key.jks -storepass android -keypass android -alias test -keyalg RSA -dname CN=Test -validity 1 >/dev/null 2>&1
"$BT/apksigner" sign --ks /tmp/proof/key.jks --ks-pass pass:android --out /tmp/proof/app.apk /tmp/proof/aligned.apk
echo no | avdmanager create avd -n proof -k 'system-images;android-35;google_apis;x86_64' --force
"$SDK/emulator/emulator" -avd proof -no-window -no-audio -no-boot-anim -no-snapshot -gpu swiftshader_indirect -memory 2048 > /tmp/proof/emulator.log 2>&1 &
emulator_pid=$!
trap 'kill "$emulator_pid" 2>/dev/null || true' EXIT
python3 tools/proof_journey.py
