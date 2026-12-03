#!/bin/bash
set -euo pipefail
mkdir -p /tmp/proof/classes /tmp/proof/dex evidence
rm -f /tmp/proof/emulator.pid /tmp/proof/emulator.exit /tmp/proof/emulator.log \
  /tmp/proof/emulator-args.txt /tmp/proof/accel-check.txt /tmp/proof/accel-check.rc

SDK="${ANDROID_HOME:?}"
export PATH="$SDK/cmdline-tools/latest/bin:$SDK/platform-tools:$SDK/emulator:$PATH"
BT="$SDK/build-tools/35.0.0"
JAR="$SDK/platforms/android-35/android.jar"
IMAGE="system-images;android-35;google_apis;x86_64"
EMU_BIN="$SDK/emulator/emulator"

sdkmanager 'platforms;android-35' 'build-tools;35.0.0' 'emulator' "$IMAGE" >/dev/null
test -e /dev/kvm
sudo chmod 666 /dev/kvm

accel_rc=0
"$EMU_BIN" -accel-check > /tmp/proof/accel-check.txt 2>&1 || accel_rc=$?
printf '%s\n' "$accel_rc" > /tmp/proof/accel-check.rc
cat /tmp/proof/accel-check.txt
if [ "$accel_rc" -ne 0 ]; then
  echo "Hardware acceleration check failed with exit code $accel_rc" >&2
  exit "$accel_rc"
fi

"$BT/aapt2" link -I "$JAR" --manifest fixtures/journey/AndroidManifest.xml -o /tmp/proof/base.apk
javac --release 8 -cp "$JAR" -d /tmp/proof/classes fixtures/journey/Main.java
"$BT/d8" --lib "$JAR" --min-api 23 --output /tmp/proof/dex /tmp/proof/classes/org/droidlab/journey/Main.class
(cd /tmp/proof/dex && zip -q /tmp/proof/base.apk classes.dex)
"$BT/zipalign" 4 /tmp/proof/base.apk /tmp/proof/aligned.apk
keytool -genkeypair -keystore /tmp/proof/key.jks -storepass android -keypass android -alias test -keyalg RSA -dname CN=Test -validity 1 >/dev/null 2>&1
"$BT/apksigner" sign --ks /tmp/proof/key.jks --ks-pass pass:android --out /tmp/proof/app.apk /tmp/proof/aligned.apk

echo no | avdmanager create avd -n proof -k "$IMAGE" --force
adb start-server >/dev/null 2>&1 || true

EMU_ARGS=(
  -avd proof
  -port 5554
  -no-window
  -no-audio
  -no-boot-anim
  -no-snapshot
  -gpu swiftshader_indirect
  -memory 2048
  -verbose
)
printf '%s\n' "$EMU_BIN" "${EMU_ARGS[@]}" > /tmp/proof/emulator-args.txt

(
  set +e
  "$EMU_BIN" "${EMU_ARGS[@]}" > /tmp/proof/emulator.log 2>&1 &
  real_pid=$!
  echo "$real_pid" > /tmp/proof/emulator.pid
  wait "$real_pid"
  echo "$?" > /tmp/proof/emulator.exit
) &
supervisor_pid=$!

cleanup() {
  if [ -f /tmp/proof/emulator.pid ]; then
    kill "$(cat /tmp/proof/emulator.pid)" 2>/dev/null || true
  fi
  kill "$supervisor_pid" 2>/dev/null || true
}
trap cleanup EXIT

for _ in $(seq 1 40); do
  [ -s /tmp/proof/emulator.pid ] && break
  sleep 0.05
done

export DROIDLAB_EMULATOR_PID="$(cat /tmp/proof/emulator.pid 2>/dev/null || true)"
export DROIDLAB_SYSTEM_IMAGE="$IMAGE"
export DROIDLAB_BOOT_TIMEOUT_SECONDS=600
python3 tools/proof_journey.py
