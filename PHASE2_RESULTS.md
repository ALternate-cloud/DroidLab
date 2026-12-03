# Phase 2 execution status · 3 December 2026

The repository is public and authenticated access has admin and push permissions. Source and the first manual workflow were published at commit 8d235e0.

Exactly one manual workflow was dispatched. [Run 47050583863](https://github.com/ALternate-cloud/DroidLab/actions/runs/47050583863) failed with exit 127 because sdkmanager was absent from PATH. Checkout and JDK selection succeeded. APK compilation, emulator boot and Android interaction were not reached. Real execution acceptance remains incomplete.

The workflow uses standard ubuntu-24.04, workflow_dispatch only, a 30-minute timeout, serialized concurrency and read-only contents permissions. It performs no artifact uploads or cache writes. The billing API could not establish account-specific allowance because the current token lacks user scope. The initial proof therefore uses bounded base64 evidence in workflow logs. GitHub documents public standard-runner compute as free and logs as excluded from artifact storage. One-day artifact retention is deferred until artifact uploads are authorized against verified allowance. No paid service was enabled.

The standalone fixture provides a text field, navigation to a greeting screen and a confirmation state. The proof script resolves its launcher and verifies process and UI state, with before/after screenshot and hierarchy collection. These steps remain unvalidated on Android.

The sdkmanager failure has been addressed by adding SDK command-line tools, platform-tools and emulator directories to PATH. This correction is unverified on the hosted runner. No retry was dispatched. Another manual run requires authorization under the user's one-test restriction.

Phase 2 remains incomplete. Reusable backend, complete CLI integration, validated artifact retrieval and remaining execution tests follow the successful real execution milestone. Phase 3 remains gated on review.

GitHub billing conditions were checked at [Actions billing](https://docs.github.com/en/billing/concepts/product-billing/github-actions). Actual account charges were not readable. The selected compute and log-only storage path falls under the documented free conditions.

## Second authorized run

[Run 47051231363](https://github.com/ALternate-cloud/DroidLab/actions/runs/47051231363) executed commit 585ff58aaec27fbf12878d7dee47c8643c52b735 on 3 December 2026. The job lasted 6 minutes 29 seconds, from 06:35:45 to 06:42:14 UTC. Exactly one additional manual dispatch was issued.

Runner setup, checkout and JDK selection succeeded. The Android step failed. Checkout cleanup and job cleanup succeeded.

| Milestone | Actual result |
|---|---|
| SDK PATH correction | Validated, sdkmanager completed |
| KVM | Version 12 installed and usable |
| APK build | Compilation, packaging, alignment and signing completed, established by reaching the later boot check under set -e |
| Emulator readiness | Failed after 300 seconds, emulator-5554 absent |
| Install and launch | Not reached |
| Automated interaction | Not reached |
| Screenshots and hierarchy | Not captured |
| Logcat | Unavailable without the device |
| Artifact uploads | None |

The retrieved report's SHA-256 was validated against its log marker. It is retained unchanged at docs/evidence/phase2-second-report.json. Its status incorrectly remained "running" after failure. The workflow failure and traceback are authoritative. Concise diagnostics are retained at docs/evidence/phase2-second-run.txt.

The emulator's redirected log was lost when the hosted runner ended. Its absence prevents establishing the underlying startup cause.

## Pre-Run-3 diagnostic corrections and review

Before authorizing a third run, the proof harness (`tools/cloud_proof.sh` and `tools/proof_journey.py`) was hardened and tested locally with mocked subprocesses and fixtures (`tests/test_cloud_proof.py`):

- **Process and exit-code tracking**: `tools/cloud_proof.sh` now launches the emulator via a supervisor subshell that records the emulator PID and exit status (`/tmp/proof/emulator.pid` and `/tmp/proof/emulator.exit`) and cleans up only on shell `EXIT` after Python diagnostic collection finishes. `tools/proof_journey.py` inspects `/proc/<pid>/stat` to distinguish `running`, `zombie` (`Z`), and `missing` processes instead of relying on `os.kill(pid, 0)`.
- **Startup and host diagnostics**: Captures `emulator -version`, `emulator -accel-check` output and exit code, configured system image (`source.properties` and `avdmanager list avd`), emulator startup arguments (`/tmp/proof/emulator-args.txt`), CPU/virt flags, memory, disk usage, and `/dev/kvm` permissions. Preserves both the startup head and failure tail of `emulator.log` within a bounded 32 KiB buffer.
- **ADB and failure classification**: Runs `adb start-server` before emulator launch, polls `sys.boot_completed` up to a bounded 600-second timeout (within the 30-minute workflow limit), captures `adb devices -l` and boot properties (`sys.boot_completed`, `dev.bootcomplete`, `init.svc.bootanim`) on failure, and classifies failures into `emulator_process_crashed`, `adb_failure`, `boot_timeout`, `application_failure`, or `unexpected_error`. Each diagnostic collector runs independently so individual failures do not suppress `report.json` or sibling evidence.
- **Log transport ordering and screenshot policy**: `emit_log_evidence` omits `.png` screenshots from public workflow logs (recording size, SHA-256, and PNG dimensions in `report.json` instead), emits `report.json`, `host_diagnostics.json`, `emulator.txt`, and `logcat.txt` before UI XML dumps, and skips oversized non-image files cleanly without aborting remaining emissions.
- **Runner comparison (`ReactiveCircus/android-emulator-runner` vs custom script)**: Retained the custom bash/Python runner to avoid adding a third-party GitHub Action dependency and to preserve structured failure classification, zombie/exit-code capture, and priority-ordered log diagnostics. Adopted `ReactiveCircus`'s 600-second boot-timeout default and explicit `adb start-server`; noted that if API 35 cold boot still hits resource limits, increasing `-memory` (e.g., 4096 MB) and setting an explicit `--device`/CPU core count are the next tuning options.

Local mocked unit tests (`tests/test_cloud_proof.py`), Bash syntax (`bash -n`), Python compilation, and the existing DroidLab regression suite passed locally (`45` tests passed, `0` failed, `0` skipped using `/tmp/droidlab-tests` with `jsonschema` installed). Mocked unit tests validate harness logic only and are **not** real Android execution evidence.

## Third authorized run

[Run 47061162514](https://github.com/ALternate-cloud/DroidLab/actions/runs/47061162514) executed commit `a795d538299c47815f2951c6932f9e23c8e3a70d` on 3 December 2026 on `ubuntu-24.04` (worker image `20261122.23.1`, 4 vCPU `Intel(R) Xeon(R) 6973P-C`, ~15.6 GiB RAM). The job lasted 1 minute 50 seconds (`07:49:46Z`–`07:51:39Z`), with `proof_journey.py` completing in `30.59s` (failing fast on emulator exit and finishing after the 30s `logcat` timeout). Exactly one manual dispatch was issued, with no artifact uploads and no paid services.

| Milestone | Actual result |
|---|---|
| SDK PATH & tools | Passed (`sdkmanager` completed) |
| Hardware acceleration & KVM | Passed (`/dev/kvm` mode `0o666`, `emulator -accel-check` exit 0: `KVM (version 12) is installed and usable`) |
| APK build & signing | Passed (reached AVD creation and emulator launch under `set -euo pipefail`) |
| Emulator startup | Failed immediately with `exit_code=1` (`emulator_process_crashed`, state `missing`) |
| Android boot, install, launch, UI, screenshots | Not reached (`adb devices -l` empty; `logcat` timed out at 30s) |
| Structured diagnostics emitted | Passed (`report.json`, `host_diagnostics.json`, `emulator.txt` decoded and SHA-256 verified) |

### Root causes identified

1. **AVD directory mismatch (primary cause of `exit_code=1`)**: `avdmanager create avd` placed `proof.avd` at `/home/runner/.config/.android/avd/proof.avd` (XDG config), whereas `emulator` (`37.3.10.0`) searched `$ANDROID_AVD_HOME`, `$ANDROID_SDK_HOME/avd`, and `$HOME/.android/avd` and exited immediately with `ERROR | Unknown AVD name [proof]` (`HOME is defined but there is no file proof.ini in $HOME/.android/avd`). This also explains why Run 2 waited 300s without `emulator-5554` ever appearing.
2. **Missing shared library in `qemu-system-x86_64` (`libpulse.so.0`, exit 127)**: `host_diagnostics.json` recorded `emulator -version` failing with `/usr/local/lib/android/sdk/emulator/qemu/linux-x86_64/qemu-system-x86_64: error while loading shared libraries: libpulse.so.0: cannot open shared object file: No such file or directory`. Once the AVD path is resolved and `emulator` invokes `qemu-system-x86_64`, missing `libpulse.so.0` on `ubuntu-24.04` will block QEMU startup unless `libpulse0` (or the required runtime libraries) is installed or bundled in `LD_LIBRARY_PATH`.

### Limitations and recommended next actions

- **Limitations**: Phase 2 remains incomplete. No Android boot, APK install, UI interaction, or screenshot capture occurred. Screenshot retrieval is not implemented (only metadata/SHA-256 policy is implemented and tested locally). Interactive cloud testing is not implemented.
- **Recommended next actions (before requesting Run 4 authorization)**:
  1. Export `ANDROID_AVD_HOME=/tmp/proof/avd` (or `$HOME/.android/avd`) consistently before both `avdmanager create avd` and `emulator` so both tools use the same AVD directory.
  2. Install `libpulse0` (or verify `ldd` on `qemu-system-x86_64` on `ubuntu-24.04`, e.g., `sudo apt-get update && sudo apt-get install -y libpulse0`) or locate bundled emulator libs if present under `$ANDROID_HOME/emulator/lib64` before launching the emulator.
  3. Commit, test locally, and request explicit authorization for a fourth manual run.

Retrieved Run 3 evidence is preserved at `docs/evidence/phase2-third-report.json`, `docs/evidence/phase2-third-host-diagnostics.json`, `docs/evidence/phase2-third-emulator.txt`, and `docs/evidence/phase2-third-run.txt`.

## Fourth authorized run

[Run 47062726100](https://github.com/ALternate-cloud/DroidLab/actions/runs/47062726100) executed commit `4e0f28790af337b27382d05baaadf4d36cf43748` on 3 December 2026 on `ubuntu-24.04` (4 vCPU `Intel(R) Xeon(R) 6973P-C`, ~15.3 GiB RAM). Before dispatch, all 48 tests passed (`0` failed, `0` skipped) in `/tmp/droidlab-tests`. The job lasted 1 minute 58 seconds (`08:00:47Z`–`08:02:55Z` / proof script duration `44.93s`). Exactly one manual dispatch was issued, with no artifact uploads and no paid services.

| Milestone | Actual result |
|---|---|
| `libpulse0` & `ldd` dependency check | Passed (`libpulse0` installed; `missing_libraries: []`; `emulator -version` exit 0: `37.3.10.0`) |
| `ANDROID_AVD_HOME` & `emulator -list-avds` | Passed (`/tmp/proof/avd/proof.ini` and `proof.avd` present; `proof` listed) |
| Preflight readiness checks | Passed (all 8 checks passed: SDK paths, executables, native libraries, AVD visibility, system image, KVM `0o666` + `-accel-check`, resources, ADB server) |
| Android 35 boot completion | Passed (`sys.boot_completed=1`, `dev.bootcomplete=1`, `init.svc.bootanim=stopped`, `emulator-5554` `device`) |
| APK compile, sign & install | Passed (`Performing Incremental Install`, `Success` in `2107 ms`) |
| App launch & process verification | Passed (`org.droidlab.journey/.Main`, `LaunchState: COLD`, `TotalTime: 1200`, PID `1788`) |
| Initial UI hierarchy & assertion | Passed (`before.xml` retrieved; `"DroidLab welcome"` assertion passed) |
| Before screenshot metadata | Captured on device (`before.png`: `54313` bytes, `320x640`, valid PNG header, SHA-256 `922e861331054fa1a970dcd703c622b326b806017843bdc48ddd8740d69ac628`; omitted from public workflow logs) |
| Automated input & navigation | **Failed** at `tap("Continue")` (`ProofError [application_failure]: UI node not found: Continue`) |
| `Hello Ada` / `Journey complete` / `after.png` | Not reached |
| Structured diagnostics & logcat | Passed (`report.json`, `host_diagnostics.json`, `preflight.json`, `emulator.txt`, `logcat.txt`, `before.xml` decoded and SHA-256 verified) |

### Root cause of Run 4 failure

1. **Case-sensitive button label mismatch (`UI node not found: Continue`)**: `fixtures/journey/AndroidManifest.xml` uses `Theme.Material.Light.NoActionBar`, whose `android.widget.Button` sets `textAllCaps=true` by default. Real `before.xml` (`docs/evidence/phase2-fourth-before.xml`) shows the button node as `text="CONTINUE"` (`bounds="[0,65][320,113]"`), while `tap()` in `tools/proof_journey.py` used an exact case-sensitive match (`text in (n.get("text"), n.get("content-desc"))`). The same will affect `Confirm` (`"CONFIRM"`).
2. **IME back-key risk (observed while reviewing `proof_journey.py`)**: After `input text Ada`, `proof_journey.py` unconditionally sends `keyevent 4` (BACK). If the soft keyboard is not shown on the emulator, `keyevent 4` could exit `Main` instead of dismissing an IME; checking `dumpsys input_method` for `mInputShown=true` before sending `keyevent 4` (or tapping `Continue` directly when visible) prevents that hazard.

### Remaining limitations and next actions

- **Limitations**: Phase 2 remains **incomplete**. The end-to-end UI journey (`Hello Ada`, `Confirm`, `Journey complete`) and `after.png` capture did not complete. Only `before.png` metadata (size, SHA-256, `320x640` dimensions) is available in logs; viewable PNG image retrieval is not implemented under the log-only transport constraint. Interactive cloud testing is not implemented.
- **Recommended next actions (awaiting Run 5 authorization)**:
  1. Update `tap()` in `tools/proof_journey.py` to match `text` and `content-desc` case-insensitively (e.g., `.casefold()`), and guard `keyevent 4` so it only runs when `mInputShown=true` (with unit tests covering uppercase Material buttons `"CONTINUE"` / `"CONFIRM"`).
  2. Decide whether viewable PNG retrieval (required by `ROADMAP.md` Phase 2 acceptance) will use an authorized short-retention workflow artifact upload or another approved channel.
  3. Request explicit authorization before dispatching Run 5.

Retrieved Run 4 evidence is preserved at `docs/evidence/phase2-fourth-report.json`, `docs/evidence/phase2-fourth-host-diagnostics.json`, `docs/evidence/phase2-fourth-preflight.json`, `docs/evidence/phase2-fourth-emulator.txt`, `docs/evidence/phase2-fourth-before.xml`, `docs/evidence/phase2-fourth-logcat.txt`, and `docs/evidence/phase2-fourth-run.txt`. No fifth run was dispatched.
