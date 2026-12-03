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

Retrieved Run 4 evidence is preserved at `docs/evidence/phase2-fourth-report.json`, `docs/evidence/phase2-fourth-host-diagnostics.json`, `docs/evidence/phase2-fourth-preflight.json`, `docs/evidence/phase2-fourth-emulator.txt`, `docs/evidence/phase2-fourth-before.xml`, `docs/evidence/phase2-fourth-logcat.txt`, and `docs/evidence/phase2-fourth-run.txt`.

## Fifth authorized run

[Run 47064358050](https://github.com/ALternate-cloud/DroidLab/actions/runs/47064358050) executed commit `b3bfab0c62d56a48c62b4e0949d5ce2ff176bf18` on 3 December 2026 on `ubuntu-24.04` (4 vCPU `Intel(R) Xeon(R) 6973P-C`, ~15.3 GiB RAM) and **succeeded**. Before dispatch, all **58** local regression tests passed (`0` failed, `0` skipped) in `/tmp/droidlab-tests` (including `tests/test_ui.py` and `tests/test_cloud_proof.py`). The hosted job lasted 2 minutes 40 seconds (`08:11:49Z`–`08:14:51Z`; proof runner duration `55.38s`). Exactly one manual dispatch was issued, with no GitHub Actions artifact uploads and no paid services.

| Step | Actual result |
|---|---|
| Preflight & host dependencies | Passed (`libpulse0`, `qemu-system-x86_64` `missing_libraries: []`, `emulator -version` `37.3.10.0`, `ANDROID_AVD_HOME=/tmp/proof/avd`, KVM `0o666` + `-accel-check` exit 0, ADB server ready) |
| Android 35 boot | Passed (`emulator-5554`, `sys.boot_completed=1`, `dev.bootcomplete=1`, `init.svc.bootanim=stopped`) |
| APK build, install & launch | Passed (`Performing Incremental Install`, `Success` in `2325 ms`; `org.droidlab.journey/.Main`, `LaunchState: COLD`, `TotalTime: 1375`, PID `1869`) |
| UI assertion 1 (`DroidLab welcome`) | Passed (`before.xml` retrieved) |
| Input & safe IME handling | Passed (tapped `Name` `EditText`, entered `Ada`; detected `mInputShown=true`, dismissed IME with one `keyevent 4`, verified `mInputShown=false` and `org.droidlab.journey` still in foreground) |
| Navigation (`Continue`) & UI assertion 2 (`Hello Ada`) | Passed (universal `Selector(text="Continue", class_name="android.widget.Button", enabled=True, clickable=True, ignore_case=True)` matched `"CONTINUE"`) |
| Navigation (`Confirm`) & UI assertion 3 (`Journey complete`) | Passed (`after.xml` retrieved) |
| Screenshot capture & bounded log retrieval | Passed (`before.png` and `after.png` decoded, SHA-256 verified, and PNG CRC/IHDR/zlib validated locally) |
| Structured report & log emission | Passed (`report.json` emitted first, followed by `host_diagnostics.json`, `preflight.json`, `emulator.txt`, `logcat.txt`, `before.xml`, `after.xml`, `before.png`, `after.png`) |

### Screenshot verification

- **Before screenshot**: `docs/evidence/phase2-fifth-before.png` — `6590` bytes, valid RGBA `320x640` PNG (`819840` decoded bytes, 5 chunks), SHA-256 `07e9d9719118722c5f0188ca3c040abdf994807c344624c0731eb8de0183229b`.
- **After screenshot**: `docs/evidence/phase2-fifth-after.png` — `6670` bytes, valid RGBA `320x640` PNG (`819840` decoded bytes, 5 chunks), SHA-256 `962f2ab8ab48bef9846366ea578b127c707e6997308e856c8999398788dadb23`.
- **Comparison**: `hashes_differ: true`, `dimensions_match: true`.

### Limitations and Phase 2 acceptance criteria assessment

- **Standalone emulator proof milestone**: **Passed.** Demonstrated bounded (`2m 40s`, well within 30 min) GitHub Actions Android 35 boot, compile/sign/install/launch, foreground verification, universal selector UI interaction, safe keyboard handling, logcat capture, viewable PNG retrieval, and clean teardown.
- **Temporary transport boundary**: Bounded Base64 screenshot log transport (`max 204800` bytes, allowlisted `before.png` / `after.png` only) is a temporary proof-of-concept for this synthetic fixture, not the permanent screenshot architecture.
- **Why full Phase 2 remains incomplete against `ROADMAP.md`**:
  1. Downloadable workflow artifact uploads were not enabled (billing/token allowance remains unverified), so standard GitHub Actions artifact retrieval is not yet validated.
  2. `/tmp/proof/app.apk` SHA-256 checksum was not recorded inside `report.json`.
  3. A representative real native Gradle project build, reusable CI backend integration in the `droidlab` CLI (`capabilities()` remains `inspection_only`), and independent APK execution paths remain to be built.
  4. Interactive cloud streaming, real-time input forwarding, and the visual UI/UX Studio are not implemented.

Retrieved Run 5 evidence is preserved at `docs/evidence/phase2-fifth-report.json`, `docs/evidence/phase2-fifth-host-diagnostics.json`, `docs/evidence/phase2-fifth-preflight.json`, `docs/evidence/phase2-fifth-emulator.txt`, `docs/evidence/phase2-fifth-before.xml`, `docs/evidence/phase2-fifth-after.xml`, `docs/evidence/phase2-fifth-logcat.txt`, `docs/evidence/phase2-fifth-before.png`, `docs/evidence/phase2-fifth-after.png`, and `docs/evidence/phase2-fifth-run.txt`. No sixth run was dispatched.

## Phase 2B: Universal cloud execution engine (local implementation)

Following Run 5, Phase 2B transformed the standalone execution harness into a reusable CLI and backend architecture without dispatching any hosted workflow:

- **Implemented modules**: `droidlab/backends.py` (backend contract, discovery, negotiation, `--authorize`/`--dry-run` gates), `droidlab/github_backend.py` (`github-actions` batch backend with token redaction, repo/workflow checks, polling, timeout cancellation, 2 MiB bounded logs, cleanup), `droidlab/gradle.py` (read-only Gradle discovery, build plan, APK output discovery, bounded build runner), `droidlab/apk_runner.py` (ABI/SDK/checksum verification, private-APK public-transfer guard, ADB journey runner), `droidlab/evidence.py` + `schemas/evidence-v1.json` (versioned evidence manifest + `BoundedLogTransport`, `LocalDirectoryTransport`, `DisabledArtifactTransport`), `droidlab/store.py` (SQLite `user_version=2` migration adding `executions`), and `droidlab/__main__.py` (`build`, `run`, `status`, `logs`, `evidence`, `cancel`, `capabilities --backend`, `--format json|text`).
- **Representative Gradle fixture**: `fixtures/native/gradle-hello/` (`:app`, `org.droidlab.gradlehello`, `compileSdk=35`, `minSdk=23`, `gradlew` + `gradle-wrapper.properties`, `MainActivity.java`) added independently of `fixtures/journey/`.
- **Local validation & resource measurement**:
  - `/tmp/droidlab-tests/bin/python -m unittest discover -v`: **68 tests passed, 0 failed, 0 skipped** (all Phase 1 regression tests, Run 3–5 proof harness tests, `droidlab.ui` tests, and `tests/test_phase2b.py` mocked/local tests).
  - Local CLI dry-run smoke check (`import`, `build --dry-run`, `run --dry-run`, `status --format text`, `capabilities --backend github-actions`): completed in ~0.23–0.33s per command with measured child peak RSS `29756 KiB` (~29.1 MiB) and zero background daemons.
  - Mocked backend/workflow tests and local dry-runs validate local logic only and are **not** hosted execution evidence.

### Remaining Phase 2 acceptance blockers

1. **Hosted representative Gradle build**: `fixtures/native/gradle-hello/` has been validated statically and with mocked build outputs locally, not yet compiled on a hosted GitHub Actions runner.
2. **Downloadable workflow artifact uploads**: Disabled (`DisabledArtifactTransport`) until account-specific GitHub Actions storage allowance is verified.
3. **Private/arbitrary APK cloud transfer**: Intentionally blocked on public `github-actions` (`unsafe_transfer`) because no free private binary staging mechanism exists without private storage or an operator-controlled host.
4. **Hosted independent APK run**: Only the standalone `fixtures/journey/` sample has completed a real hosted Android 35 run (Run 5).
5. **Interactive streaming, dashboard, and MCP**: Intentionally deferred out of Phase 2B scope.

### Proposed minimal hosted validation plan (pending authorization)

1. **One authorized Gradle + APK hosted validation run** on `ubuntu-24.04` (`workflow_dispatch`, 30-minute timeout, no artifact uploads unless allowance is verified): build `fixtures/native/gradle-hello/` (`:app:assembleDebug`), record APK SHA-256 and build log, boot Android 35 (`emulator-5554`), install and launch `org.droidlab.gradlehello/.MainActivity`, verify `"Gradle Hello"` UI hierarchy + foreground activity + `logcat`, and retrieve bounded diagnostics.
2. **If downloadable artifact uploads are later authorized**: enable short-retention (`retention-days: 1`) `actions/upload-artifact` and switch `GitHubActionsBackend.evidence()` transport from `BoundedLogTransport` to an artifact transport, verifying end-to-end `droidlab evidence` download.

No sixth run was dispatched. Phase 2 remains open pending hosted Gradle validation and artifact retrieval resolution.

## Phase 2B integration corrections and Run 6 preparation

An independent review of `46ae6174d278a72d2a8f5978a35af5f7962aea14` identified integration gaps that have now been resolved locally:

1. **Genuine Gradle 8.9 wrapper (`fixtures/native/gradle-hello/`)**: Replaced the stub `gradlew` with the official Gradle 8.9 wrapper script, official `gradle/wrapper/gradle-wrapper.jar`, `distributionSha256Sum=d725d707bfabd4dfdc958c624003b3c80accc03f7037b5122c4b1d0ef15cecab`, AGP `8.7.2` / JDK 17 / `compileSdk=35` settings (`pluginManagement` + `dependencyResolutionManagement`), and `gradle.properties`. Verified locally with `gradlew --no-daemon --version` against the SHA-256-verified Gradle 8.9 distribution on JDK 17.0.20.1 (`Gradle 8.9`); full AGP 8.7.2 Android compilation remains unverified offline until hosted Run 6.
2. **Source revision pinning & correlation (`droidlab/github_backend.py`, `.github/workflows/droidlab-execute.yml`, `tools/cloud_execute.py`)**: Removed the `runs[0]` fallback; `submit()` passes a unique `execution_id` embedded in workflow `run-name` and correlates strictly on `displayTitle` (persisting `pending_correlation` when delayed without re-dispatching or touching unrelated runs). `droidlab-execute.yml` checks out `inputs.expected_source_revision`, and `tools/cloud_execute.py` verifies `git rev-parse HEAD` before any build/execution while recording both `workflow_revision` and `actual_source_revision`.
3. **CLI-to-workflow routing & independent synthetic APK**: Added `.github/workflows/droidlab-execute.yml` and `tools/cloud_execute.py` supporting `gradle-hello`, `journey-fixture`, and `synthetic-apk` (`fixtures/apk/synthetic-hello.apk`, SHA-256 `fa3901ec56d64544b85790afab8413a847bf0351338242951ffc0c4507146074`, `fixtures/apk/PROVENANCE.json`), preserving `android-proof.yml` unchanged. Arbitrary/private local APKs remain blocked from public `github-actions` transfer (`unsafe_transfer`).
4. **Guardrails, streaming bounds & Gradle checks**: Enforced strict boolean `authorized`/`dry_run` checks, repository/workflow allowlists, unsupported device rejection (hosted supports `api=35`, `abi=x86_64`, `profile=default` only), streaming bounded subprocess reads (`droidlab/proc.py`), wall-clock timeout across CLI invocations, confirmed cancellation status, project-isolated evidence paths, placeholder/incomplete wrapper rejection, explicit multi-module requirement, and stale APK rejection.

- **Regression validation**: `/tmp/droidlab-tests/bin/python -m unittest discover -v` passed **77 tests, 0 failed, 0 skipped**.
- **No Run 6 was dispatched.** Hosted Gradle build+run and hosted independent `synthetic-apk` execution await explicit authorization.

## Run 6: Hosted CLI-dispatched `gradle-hello` execution (2026-12-03)

- **Workflow**: `droidlab-execute.yml` (`DroidLab execution backend`)
- **Workflow run URL**: `https://github.com/ALternate-cloud/DroidLab/actions/runs/47072648452` (`workflow_run_id`: `47072648452`)
- **Dispatch method**: DroidLab CLI (`python3 -m droidlab ... run ... --backend github-actions --project-source gradle-hello --repository https://github.com/ALternate-cloud/DroidLab --revision 680971a3351c87946e8ce332f7674cd767d6d1cb --module :app --variant debug --device-api 35 --device-abi x86_64 --device-profile default --evidence-transport synthetic_fixture_log --authorize`)
- **Execution ID**: `4f5ce400-1991-4da4-9a2a-f11c4fa82a98`
- **Source & workflow commit SHA**: `680971a3351c87946e8ce332f7674cd767d6d1cb`
- **Runner / duration / conclusion**: `ubuntu-24.04` (`4` logical CPUs, `~15.6 GiB` RAM, KVM usable), `173.96s` (`2m 59s` job wall clock), **`failure`** (exit code `1`)

### Stage-by-stage observed results

| Stage | Result |
|---|---|
| Local preflight regression suite | **78 passed, 0 failed, 0 skipped** |
| Pre-dispatch branch & workflow checks | Passed (`ALternate-cloud/DroidLab` public, `droidlab-execute.yml` active, remote `main` verified at `680971a3351c87946e8ce332f7674cd767d6d1cb`, exact run-title correlation succeeded) |
| Workflow & checkout revision checks | Passed (`workflow_revision` and `actual_source_revision` verified as `680971a3351c87946e8ce332f7674cd767d6d1cb`) |
| Android SDK & genuine Gradle 8.9 build (`:app:assembleDebug`) | **Passed** (`Gradle 8.9` downloaded, `BUILD SUCCESSFUL in 59s`, `31 actionable tasks: 31 executed`) |
| Built APK metadata | `org.droidlab.gradlehello` / `org.droidlab.gradlehello.MainActivity`, `8740` bytes, SHA-256 `a73548e70b632e185fe1b1268ea7e404bc139a782d59296ed24fe2f55d08a137` |
| Emulator readiness preflight | Passed all 8 checks (`sdk_paths`, `executables`, `native_libraries` via `libpulse0` + `ldd`, `avd_visibility`, `system_image`, `kvm`, `resources`, `adb_server`) |
| Android 35 `x86_64` boot | **Passed** (`emulator` `37.3.10.0`, `sys.boot_completed=1`, ADB state `device`) |
| APK install, launch & foreground verification | **Passed** (screen and `before.xml` show `org.droidlab.gradlehello` foreground with ActionBar + content `TextView`) |
| Screenshot & UI hierarchy capture | **Passed** (`before.png` and `before.xml` retrieved via `droidlab evidence`) |
| UI assertion (`Selector(text='Gradle Hello', enabled=True)`) | **Failed (`ui_assertion_failed`)**: `Ambiguous UI match (2 nodes) for Selector(text='Gradle Hello', enabled=True)` |
| `logcat.txt` capture on UI failure | **Not captured** (`apk_runner.py` currently captures `logcat.txt` after the `steps` loop in `try:` rather than inside `finally:` prior to `force-stop`, so `logcat` remained `null` in the manifest) |
| Emulator & app teardown | **Succeeded cleanly** (`emulator_process` pid `3279` terminated with `exit_code: 0`, `teardown.succeeded: true`) |
| Workflow log transport | Bounded log (`113,361` bytes, `truncated: false`); emitted `report.json`, `host_diagnostics.json`, `preflight.json`, `emulator.txt`, `before.xml`, `build.txt`, `before.png`; **zero artifact uploads**; no credentials exposed |

### Root cause of Run 6 UI assertion failure & evidence retrieval gaps

1. **Two matching `TextView` nodes in `before.xml`**: `fixtures/native/gradle-hello/app/src/main/AndroidManifest.xml` sets `android:label="Gradle Hello"` (rendering an ActionBar title `TextView` in `android:id/action_bar` at `[16,38][126,66]`) and `MainActivity.java` sets `TextView.setText("Gradle Hello")` (rendering a body `TextView` in `android:id/content` at `[0,0][320,640]`). Passing `{"text": "Gradle Hello"}` in `tools/cloud_execute.py` triggered DroidLab's strict ambiguity check (`2` matching nodes).
2. **`logcat.txt` ordering bug in `droidlab/apk_runner.py`**: `adb logcat -d -t 150` ran after `steps` succeeded instead of inside `finally` before cleanup, omitting `logcat.txt` when UI assertions failed. (Neither code defect was patched after Run 6 because Run 6 was the final authorized workflow execution in this authorization.)

### Screenshot verification

- **`docs/evidence/phase2-sixth-before.png`**: `5786` bytes, valid 8-bit RGBA `320x640` PNG (`5` chunks, `819840` decoded bytes), SHA-256 `fd6bd13b3c05337ad236d1580ed646adacc158566b9ac07c0790d0acb74433e0`. Visually inspected: dark top ActionBar reading `Gradle Hello` and white content area reading `Gradle Hello` (top-left).

Preserved Run 6 evidence: `docs/evidence/phase2-sixth-report.json`, `docs/evidence/phase2-sixth-host-diagnostics.json`, `docs/evidence/phase2-sixth-preflight.json`, `docs/evidence/phase2-sixth-emulator.txt`, `docs/evidence/phase2-sixth-before.xml`, `docs/evidence/phase2-sixth-build.txt`, `docs/evidence/phase2-sixth-before.png`. No seventh run was dispatched. Phase 2 remains open pending fixes for the `gradle-hello` assertion disambiguation + `logcat` capture on failure, hosted `synthetic-apk` validation, and downloadable artifact retrieval.

## Run 7: Corrective hosted CLI-dispatched `gradle-hello` execution (2026-12-03)

- **Workflow**: `droidlab-execute.yml` (`DroidLab execution backend`)
- **Workflow run URL**: `https://github.com/ALternate-cloud/DroidLab/actions/runs/47074830202` (`workflow_run_id`: `47074830202`)
- **Dispatch method**: DroidLab CLI (`python3 -m droidlab ... run ... --backend github-actions --project-source gradle-hello --repository https://github.com/ALternate-cloud/DroidLab --revision 1f7d8d1cc026cff0936109dbcdb770316f48ca82 --module :app --variant debug --device-api 35 --device-abi x86_64 --device-profile default --evidence-transport synthetic_fixture_log --authorize`)
- **Execution ID**: `c524f212-b2a5-4ed6-a462-232df1e916be`
- **Source & workflow commit SHA**: `1f7d8d1cc026cff0936109dbcdb770316f48ca82`
- **Runner / duration / conclusion**: `ubuntu-24.04`, `171.37s` (`2m 58s` job wall clock), **`success`** (exit code `0`)

### Corrective changes verified locally & hosted

1. **Resource ID disambiguation (`fixtures/native/gradle-hello/`)**: Defined `hello_message` in `app/src/main/res/values/ids.xml`, assigned `R.id.hello_message` in `MainActivity.java`, and updated `tools/cloud_execute.py` to assert `Selector(resource_id="org.droidlab.gradlehello:id/hello_message", text="Gradle Hello", enabled=True)` while preserving strict ambiguity rejection.
2. **Failure-time evidence & cleanup ordering (`droidlab/apk_runner.py`, `droidlab/evidence.py`, `tools/proof_journey.py`, `tools/cloud_execute.py`)**: Refactored `execute_apk_journey()` to collect bounded timestamped `logcat -v time -d -t 150`, `failure.xml`, and `failure.png` before `am force-stop`, preserve earlier screenshots/assertions/events/install/foreground results via `result_out` + `LabError.details`, and isolate diagnostic/cleanup errors from overwriting the original failure.
3. **Affirmative foreground verification (`droidlab/ui.py`)**: Added `require_foreground_package()` with bounded retries (`attempts=4`), failing with typed `LabError("foreground_unknown")` or `LabError("foreground_mismatch")` rather than accepting unknown state.

### Stage-by-stage observed results

| Stage | Result |
|---|---|
| Local preflight regression suite | **81 passed, 0 failed, 0 skipped** (`20.069s`) |
| CLI dispatch & correlation | Passed (`execution_id=c524f212-b2a5-4ed6-a462-232df1e916be`, correlated to run `47074830202`) |
| Workflow & checkout revision checks | Passed (`workflow_revision` and `actual_source_revision` verified as `1f7d8d1cc026cff0936109dbcdb770316f48ca82`) |
| Native Gradle 8.9 build (`:app:assembleDebug`) | **Passed** (`BUILD SUCCESSFUL`, `log_ref: build.txt`) |
| Built APK metadata | `org.droidlab.gradlehello` / `org.droidlab.gradlehello.MainActivity`, `9549` bytes, SHA-256 `3baa39c8730aa6e4a9ac99c5c6db88e1c4a9aabd2fa423a3bcb77fd848a1ebd4` |
| Emulator readiness & Android 35 boot | Passed (`emulator 37.3.10.0`, `sys.boot_completed=1`, ADB state `device`) |
| APK install, launch & foreground verification | **Passed** (`Performing Streamed Install` / `Success`; `org.droidlab.gradlehello/.MainActivity` PID `2358`; affirmative foreground check succeeded on attempt `1`: `mCurrentFocus`, `mFocusedApp`, `topResumedActivity`, `ResumedActivity`) |
| Unambiguous `Gradle Hello` assertion | **Passed** (`org.droidlab.gradlehello:id/hello_message` + `"Gradle Hello"` uniquely matched in `before.xml`/`after.xml`) |
| Screenshot capture & validation | **Passed** (`before.png` `6939` bytes SHA-256 `20098772a85b5b682ed39712c53264eee8fb9443ba044be8e3559719796e2d14`; `after.png` `6245` bytes SHA-256 `e6a195740fa50d91eb1249984af5147c4899bed32cb9dd0c1f0edd04f01fcde1`; both valid `320x640` RGBA PNGs) |
| Timestamped `logcat` & UI hierarchy | **Passed** (`logcat.txt` `25,821` bytes timestamped `12-03 09:22:04...`; `before.xml` & `after.xml` `2565` bytes each) |
| Evidence manifest & SQLite persistence | **Passed** (`schemas/evidence-v1.json` Draft 2020-12 validation passed; SQLite execution record persisted as `succeeded` / run `47074830202`) |
| Application cleanup & emulator teardown | **Succeeded cleanly** (`app_cleanup.succeeded: true`, `emulator_process` pid `3325` terminated with `exit_code: 0`, `teardown.succeeded: true`) |
| Restrictions verified | `ubuntu-24.04` runner, `0` artifact uploads, bounded log transport, no paid services, no credentials exposed |

Preserved Run 7 evidence: `docs/evidence/phase2-seventh-report.json`, `docs/evidence/phase2-seventh-host-diagnostics.json`, `docs/evidence/phase2-seventh-preflight.json`, `docs/evidence/phase2-seventh-emulator.txt`, `docs/evidence/phase2-seventh-logcat.txt`, `docs/evidence/phase2-seventh-before.xml`, `docs/evidence/phase2-seventh-after.xml`, `docs/evidence/phase2-seventh-build.txt`, `docs/evidence/phase2-seventh-before.png`, `docs/evidence/phase2-seventh-after.png`, `docs/evidence/phase2-seventh-manifest.json`. No eighth run was dispatched under that authorization.

## Run 8: Independent prebuilt APK hosted validation (2026-12-03)

- **Workflow**: `droidlab-execute.yml` (`DroidLab execution backend`)
- **Workflow run URL**: `https://github.com/ALternate-cloud/DroidLab/actions/runs/47077592082` (`workflow_run_id`: `47077592082`)
- **Dispatch method**: DroidLab CLI (`import fixtures/apk/synthetic-hello.apk` -> project `f7c07760-dd70-43ef-a902-d8fcde7d9ff4`; `run ... --backend github-actions --workflow droidlab-execute.yml --project-source synthetic-apk --repository https://github.com/ALternate-cloud/DroidLab --revision c1301e4849aa7b5fd03b9648177936eb026bef49 --device-api 35 --device-abi x86_64 --device-profile default --evidence-transport synthetic_fixture_log --authorize`)
- **Execution ID**: `0b2b68b4-f204-422b-a3da-76baa8af11b7`
- **Source & workflow commit SHA**: `c1301e4849aa7b5fd03b9648177936eb026bef49`
- **Runner / duration / conclusion**: `ubuntu-24.04`, `127.84s` (`2m 17s` job wall clock), **`success`** (exit code `0`)

### Preflight, no-build enforcement & bundle implementation verified

1. **Prebuilt APK preflight (`fixtures/apk/synthetic-hello.apk`)**: `8611` bytes, SHA-256 `fa3901ec56d64544b85790afab8413a847bf0351338242951ffc0c4507146074`, `org.droidlab.syntheticapk` / `org.droidlab.syntheticapk.MainActivity`, `minSdkVersion=23`, `targetSdkVersion=35`, ABI mode `universal` (`abi_compatible=true`). `apksigner verify` passed (`v1=true`, `v2=true`, `v3=true`; local signer check `CN=DroidLabSynthetic`, cert SHA-256 `a25fc0f147be39a609b68e05b7c575ef82d901bff3e2dc6b1b2ea92dfeed3d11`).
2. **No-build enforcement (`droidlab/apk_runner.py`, `tools/cloud_execute.py`)**: Verified `build.status: "not_run"` (`variant: null`, `module: null`, `log_ref: null`, `logs.build: null`), pre-install SHA-256 verification before `adb install`, and refined UI selector `Selector(text="Synthetic APK ready", class_name="android.widget.TextView", enabled=True)`.
3. **Local evidence ZIP bundle (`droidlab/evidence.py`, `droidlab/__main__.py`)**: Added `export_evidence_zip()` and `droidlab evidence --bundle-zip` packaging `manifest.json`, screenshots, UI hierarchies, `logcat.txt`, `host_diagnostics.json`, `preflight.json`, `report.json`, `emulator.txt`, `checksums.json`, and `SHA256SUMS.txt` with ZIP + SHA-256 verification.

### Stage-by-stage observed results

| Stage | Result |
|---|---|
| Local regression suite | **82 passed, 0 failed, 0 skipped** |
| CLI import & authorized dispatch | Passed (project `f7c07760-dd70-43ef-a902-d8fcde7d9ff4`, execution `0b2b68b4-f204-422b-a3da-76baa8af11b7`, correlated run `47077592082`) |
| Workflow & checkout revision checks | Passed (`workflow_revision` and `actual_source_revision` verified as `c1301e4849aa7b5fd03b9648177936eb026bef49`) |
| Build stage | **`not_run`** (no Gradle, javac, or replacement APK) |
| APK checksum, metadata & signature | **Passed** (`8611` bytes, SHA-256 `fa3901ec56d64544b85790afab8413a847bf0351338242951ffc0c4507146074`, `apksigner` `v1`/`v2`/`v3` valid) |
| Emulator readiness & Android 35 boot | Passed (`emulator 37.3.10.0`, `sys.boot_completed=1`, ADB state `device`) |
| APK install, launch & foreground verification | **Passed** (`Performing Incremental Install` / `Success`; `org.droidlab.syntheticapk/.MainActivity` PID `2610`; affirmative foreground check succeeded on attempt `1`) |
| UI assertion (`Synthetic APK ready`) | **Passed** (unambiguous `TextView` `"Synthetic APK ready"` in `before.xml`/`after.xml`; ActionBar title `"DroidLab Synthetic APK"`) |
| Screenshot capture & validation | **Passed** (`before.png` & `after.png`: `9280` bytes each, valid 8-bit RGBA `320x640` PNGs, `6` chunks, `819840` decoded bytes, SHA-256 `44e2662d3dff385550c94e4ed6bfd57014c129e4491d217e6b5cce722e6be766`) |
| Timestamped `logcat` & UI hierarchy | **Passed** (`logcat.txt` `23,724` bytes; `before.xml` & `after.xml` `2548` bytes each) |
| Evidence manifest & SQLite persistence | **Passed** (`schemas/evidence-v1.json` Draft 2020-12 validation passed; SQLite execution `0b2b68b4-f204-422b-a3da-76baa8af11b7` persisted as `succeeded` / run `47077592082`) |
| Local ZIP evidence bundle | **Passed** (`phase2-eighth-bundle.zip`: `31,330` bytes, `12` verified files, ZIP SHA-256 `c000eeac5dfeb25ad05f3b56d18a00658a8041bf36bae92edb8fb287c0c02c25`, proposed local alternative only) |
| Application cleanup & emulator teardown | **Succeeded cleanly** (`app_cleanup.succeeded: true`, `emulator_process` pid `2944` terminated with `exit_code: 0`, `teardown.succeeded: true`) |
| Restrictions verified | `ubuntu-24.04` runner, `0` GitHub Actions artifact uploads, no paid services, no private APK transfers, no public ADB, no credentials exposed |

### Phase 2 final acceptance summary (2026-12-03)

- **Project milestones**:
  - **Phase 1**: **Completed.**
  - **Phase 2**: **Accepted within the documented synthetic-fixture batch execution scope** (`ALternate-cloud/DroidLab`, `ubuntu-24.04`, API `35` `x86_64`, `default` profile, approved fixtures `journey-fixture`, `gradle-hello`, `synthetic-apk`).
  - **Evidence transport amendment**: **Approved.** Replaces mandatory GitHub Actions workflow artifact uploads for the current synthetic-fixture scope with transport-independent retrieval: bounded synthetic-fixture log transport, SHA-256 integrity checks, actual PNG decoding and validation, versioned v1 manifests (`schemas/evidence-v1.json`), and local downloadable ZIP export (`export_evidence_zip`, `droidlab evidence --bundle-zip`) with verified internal checksums. GitHub Actions artifact storage remains optional and disabled (`DisabledArtifactTransport`) pending billing and security verification. Public transport of private screenshots, arbitrary APKs, or sensitive application data remains disallowed.
  - **Phase 0 live feasibility qualification (`FEASIBILITY.md`)**: **Still open.**
  - **Phase 3 (interactive streaming)**: **Pending authorization and feasibility testing.**
- **Accepted hosted runs**:
  - **Run 5 (Standalone Android Journey — `journey-fixture`)**: [`47064358050`](https://github.com/ALternate-cloud/DroidLab/actions/runs/47064358050), commit `b3bfab0c62d56a48c62b4e0949d5ce2ff176bf18`, duration `2m 40s`.
  - **Run 7 (Native Gradle Build + Execution — `gradle-hello`)**: [`47074830202`](https://github.com/ALternate-cloud/DroidLab/actions/runs/47074830202), execution `c524f212-b2a5-4ed6-a462-232df1e916be`, commit `1f7d8d1cc026cff0936109dbcdb770316f48ca82`, duration `2m 58s`.
  - **Run 8 (Independent Prebuilt APK Execution — `synthetic-apk`)**: [`47077592082`](https://github.com/ALternate-cloud/DroidLab/actions/runs/47077592082), execution `0b2b68b4-f204-422b-a3da-76baa8af11b7`, commit `c1301e4849aa7b5fd03b9648177936eb026bef49`, duration `2m 17s`.
- **Capability boundary**: Validated hosted capabilities cover `standalone_android_journey`, `native_gradle_fixture_build_and_execution`, `independent_synthetic_apk_execution`, `ui_automation`, `screenshot_and_log_retrieval`, and `local_evidence_export`. Remaining unsupported capabilities are `private_apk_cloud_transfer`, `arbitrary_hosted_projects`, `github_artifact_uploads`, `live_interactive_streaming`, `real_time_remote_input`, and `persistent_cloud_android_sessions`.

Preserved Run 8 evidence: `docs/evidence/phase2-eighth-report.json`, `docs/evidence/phase2-eighth-host-diagnostics.json`, `docs/evidence/phase2-eighth-preflight.json`, `docs/evidence/phase2-eighth-emulator.txt`, `docs/evidence/phase2-eighth-logcat.txt`, `docs/evidence/phase2-eighth-before.xml`, `docs/evidence/phase2-eighth-after.xml`, `docs/evidence/phase2-eighth-before.png`, `docs/evidence/phase2-eighth-after.png`, `docs/evidence/phase2-eighth-manifest.json`, and `docs/evidence/phase2-eighth-bundle.zip`. No ninth run was dispatched.
