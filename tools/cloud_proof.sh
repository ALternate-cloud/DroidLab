#!/bin/bash
set -euo pipefail
export ANDROID_AVD_HOME="/tmp/proof/avd"
mkdir -p /tmp/proof/classes /tmp/proof/dex "$ANDROID_AVD_HOME" evidence
rm -f /tmp/proof/emulator.pid /tmp/proof/emulator.exit /tmp/proof/emulator.log \
  /tmp/proof/emulator-args.txt /tmp/proof/accel-check.txt /tmp/proof/accel-check.rc \
  /tmp/proof/emulator-version.txt /tmp/proof/emulator-version.rc /tmp/proof/qemu-path.txt \
  /tmp/proof/qemu-ldd.txt /tmp/proof/list-avds.txt /tmp/proof/preflight.json

SDK="${ANDROID_HOME:?}"
export PATH="$SDK/cmdline-tools/latest/bin:$SDK/platform-tools:$SDK/emulator:$PATH"
BT="$SDK/build-tools/35.0.0"
JAR="$SDK/platforms/android-35/android.jar"
IMAGE="system-images;android-35;google_apis;x86_64"
EMU_BIN="$SDK/emulator/emulator"

sdkmanager 'platforms;android-35' 'build-tools;35.0.0' 'emulator' "$IMAGE" >/dev/null
test -e /dev/kvm
sudo chmod 666 /dev/kvm

# Install missing PulseAudio runtime required by Android Emulator QEMU on ubuntu-24.04.
sudo apt-get update -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends libpulse0

QEMU_BIN="$(find "$SDK/emulator" -name qemu-system-x86_64 -type f | head -n 1 || true)"
printf '%s\n' "$QEMU_BIN" > /tmp/proof/qemu-path.txt

EMU_LIB_PATH=""
for libdir in "$SDK/emulator/lib64" "$SDK/emulator/lib64/qt/lib" "$SDK/emulator/lib64/gles_swiftshader" "$SDK/emulator/lib64/vulkan"; do
  if [ -d "$libdir" ]; then
    EMU_LIB_PATH="${EMU_LIB_PATH:+$EMU_LIB_PATH:}$libdir"
  fi
done

run_qemu_ldd() {
  if [ -n "$QEMU_BIN" ] && [ -x "$QEMU_BIN" ]; then
    LD_LIBRARY_PATH="$EMU_LIB_PATH${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" ldd "$QEMU_BIN" > /tmp/proof/qemu-ldd.txt 2>&1 || true
  else
    printf 'qemu-system-x86_64 not found under %s/emulator\n' "$SDK" > /tmp/proof/qemu-ldd.txt
  fi
}

run_qemu_ldd

# Check ldd output for any additional missing shared libraries and install minimal Ubuntu packages if mapped.
missing_pkgs=()
while IFS= read -r line; do
  case "$line" in
    *"=> not found"*)
      soname="${line%% =>*}"
      soname="${soname#"${soname%%[![:space:]]*}"}"
      case "$soname" in
        libpulse.so.0) missing_pkgs+=(libpulse0) ;;
        libasound.so.2) missing_pkgs+=(libasound2t64) ;;
        libnss3.so) missing_pkgs+=(libnss3) ;;
        libnspr4.so) missing_pkgs+=(libnspr4) ;;
        libX11.so.6) missing_pkgs+=(libx11-6) ;;
        libXext.so.6) missing_pkgs+=(libxext6) ;;
        libXi.so.6) missing_pkgs+=(libxi6) ;;
        libXtst.so.6) missing_pkgs+=(libxtst6) ;;
        libXcomposite.so.1) missing_pkgs+=(libxcomposite1) ;;
        libXcursor.so.1) missing_pkgs+=(libxcursor1) ;;
        libXdamage.so.1) missing_pkgs+=(libxdamage1) ;;
        libXfixes.so.3) missing_pkgs+=(libxfixes3) ;;
        libXrender.so.1) missing_pkgs+=(libxrender1) ;;
        libxcb.so.1) missing_pkgs+=(libxcb1) ;;
        libxkbcommon.so.0) missing_pkgs+=(libxkbcommon0) ;;
        libGL.so.1) missing_pkgs+=(libgl1) ;;
        libEGL.so.1) missing_pkgs+=(libegl1) ;;
        libgbm.so.1) missing_pkgs+=(libgbm1) ;;
        libdrm.so.2) missing_pkgs+=(libdrm2) ;;
        libfontconfig.so.1) missing_pkgs+=(libfontconfig1) ;;
        libdbus-1.so.3) missing_pkgs+=(libdbus-1-3) ;;
        libbsd.so.0) missing_pkgs+=(libbsd0) ;;
      esac
      ;;
  esac
done < /tmp/proof/qemu-ldd.txt

if [ "${#missing_pkgs[@]}" -gt 0 ]; then
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "${missing_pkgs[@]}"
  run_qemu_ldd
fi

emu_ver_rc=0
"$EMU_BIN" -version > /tmp/proof/emulator-version.txt 2>&1 || emu_ver_rc=$?
printf '%s\n' "$emu_ver_rc" > /tmp/proof/emulator-version.rc
cat /tmp/proof/emulator-version.txt

accel_rc=0
"$EMU_BIN" -accel-check > /tmp/proof/accel-check.txt 2>&1 || accel_rc=$?
printf '%s\n' "$accel_rc" > /tmp/proof/accel-check.rc
cat /tmp/proof/accel-check.txt

"$BT/aapt2" link -I "$JAR" --manifest fixtures/journey/AndroidManifest.xml -o /tmp/proof/base.apk
javac --release 8 -cp "$JAR" -d /tmp/proof/classes fixtures/journey/Main.java
"$BT/d8" --lib "$JAR" --min-api 23 --output /tmp/proof/dex /tmp/proof/classes/org/droidlab/journey/Main.class
(cd /tmp/proof/dex && zip -q /tmp/proof/base.apk classes.dex)
"$BT/zipalign" 4 /tmp/proof/base.apk /tmp/proof/aligned.apk
keytool -genkeypair -keystore /tmp/proof/key.jks -storepass android -keypass android -alias test -keyalg RSA -dname CN=Test -validity 1 >/dev/null 2>&1
"$BT/apksigner" sign --ks /tmp/proof/key.jks --ks-pass pass:android --out /tmp/proof/app.apk /tmp/proof/aligned.apk

echo no | avdmanager create avd -n proof -k "$IMAGE" --force
test -f "$ANDROID_AVD_HOME/proof.ini"
test -d "$ANDROID_AVD_HOME/proof.avd"
"$EMU_BIN" -list-avds > /tmp/proof/list-avds.txt 2>&1 || true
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

export DROIDLAB_SYSTEM_IMAGE="$IMAGE"
export DROIDLAB_BOOT_TIMEOUT_SECONDS=600
python3 tools/proof_journey.py --preflight-only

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
export DROIDLAB_ALLOW_FIXTURE_SCREENSHOT_LOG=1
python3 tools/proof_journey.py
