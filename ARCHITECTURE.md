# Proposed architecture

A short-lived Python CLI orchestrates independent project records in SQLite. Store large artifacts on disk under project/run IDs, indexed by checksum and provenance. Use argparse initially to minimize installation cost. Reconsider Typer if command complexity justifies it.

An adapter inspects an immutable revision or APK digest and returns evidence, build requirements and a build plan. Dynamic Gradle values remain unknown until an authorized build resolves the selected variant. APK inspection uses Android build-tools and bypasses compilation. Persist per-project module, variant and profile overrides.

A batch backend accepts a bounded build/test plan and returns a run ID, status and artifacts. GitHub Actions runs disposable jobs against approved source with least-privilege tokens and pinned actions. Isolate untrusted builds from credentials. Collect Gradle output, install result, launch status, screenshots, logcat and exit codes even after test failure.

A session backend leases a designated device and advertises capabilities. ADB operations select its serial explicitly. A private SSH channel with host verification and loopback-only services connects to an operator-controlled host. Session expiry and cancellation release the device and transport. scrcpy is the candidate native viewer. Browser display needs a separate measured transport.

Studio consumes comparable artifacts keyed by app revision, device profile, locale, theme, font scale and UI state. Align baselines before pixel comparison. Accessibility nodes expose reported bounds and labels. Custom drawing may hide elements. Use Maestro for compatible journeys, Perfetto for supported traces, and opt-in Paparazzi or Roborazzi for instrumented project-specific rendering comparisons.

Defer FastAPI, WebSocket and React/TypeScript until a dashboard needs concurrent local operations and event delivery. Consider Tauri only after measuring packaging benefits. MCP will call validated engine operations with scoped project permissions and finite execution budgets.

## Phase 2B implementation modules

- **Execution backend abstraction (`droidlab/backends.py`)**: Defines `ExecutionBackend`, explicit request validation (`validate_execution_request`), backend discovery (`list_backends`, `get_backend`), capability negotiation (`negotiate_backend`), and mandatory cloud execution authorization (`--authorize` or `--dry-run`).
- **GitHub Actions batch backend (`droidlab/github_backend.py`)**: Wraps `gh` with token redaction, repository/workflow permission checks, revision-pinned dry-run and dispatch, run ID tracking, timeout-enforced status polling, cancellation, bounded log retrieval (2 MiB cap), and cleanup.
- **Native Gradle adapter (`droidlab/gradle.py`)**: Performs read-only wrapper/module/variant discovery (`discover_gradle_project`, `build_gradle_plan`) without executing imported build scripts during static detection, plus bounded APK output discovery (`discover_built_apks`) and build execution (`run_gradle_build`).
- **Independent APK execution (`droidlab/apk_runner.py`)**: Validates APK checksums, `minSdk`, launcher presence, and ZIP `lib/<abi>/*.so` compatibility (`validate_apk_for_execution`), blocks uploading private/local APKs to public GitHub repos or logs (`validate_apk_transfer`), and drives device install/launch/UI/cleanup (`execute_apk_journey`).
- **Reusable UI selector & IME foundation (`droidlab/ui.py`)**: Provides composable `Selector` predicates (resource ID priority, exact and `casefold()` text, `content-desc`, class, enabled/clickable filters), ambiguity detection, bounded fresh-dump polling (`wait_for_node`), API-agnostic IME visibility & foreground verification (`dismiss_keyboard_if_visible`, `verify_foreground_package`), and stdlib CRC/IHDR/zlib PNG decoding (`decode_and_validate_png`).
- **Evidence manifest & pluggable transport (`droidlab/evidence.py`, `schemas/evidence-v1.json`)**: Separates versioned manifest construction (`build_evidence_manifest`, `manifest_from_decoded_files`) from retrieval (`BoundedLogTransport`, `LocalDirectoryTransport`, and `DisabledArtifactTransport`).
- **State storage & CLI (`droidlab/store.py`, `droidlab/__main__.py`)**: Migrates SQLite `user_version` 1 → 2 adding an isolated `executions` table while preserving Phase 1 `projects`, and adds `build`, `run`, `status`, `logs`, `evidence`, `cancel`, `--format text|json`, and `capabilities --backend`.
- **Reusable workflow routing (`.github/workflows/droidlab-execute.yml`, `tools/cloud_execute.py`)**: Routes CLI requests through validated `workflow_dispatch` inputs (`execution_id`, `operation`, `project_source`, `expected_source_revision`, `expected_workflow_revision`, `gradle_module`, `build_variant`, `device_profile`, `device_api`, `device_abi`, `timeout_seconds`, `evidence_transport`) with unique `run-name` correlation, fail-closed branch/checkout/workflow SHA checks, `droidlab/proc.py` streaming bounded subprocess reads, and scoped support for `gradle-hello`, `journey-fixture`, and `synthetic-apk` (`fixtures/apk/synthetic-hello.apk`).

## Phase status and capability boundaries

- **Phase 1 (Completed)**: Read-only local/GitHub/APK inspection, SQLite project persistence, and CLI JSON contracts.
- **Phase 2 (Accepted for synthetic-fixture batch execution)**: Hosted `ubuntu-24.04` API 35 `x86_64` execution validated across Runs 5, 7, and 8 (`ALternate-cloud/DroidLab`) with transport-independent bounded evidence retrieval and local ZIP bundle export (`export_evidence_zip`, `--bundle-zip`).
- **Unsupported / deferred**: Arbitrary hosted projects, private/arbitrary APK uploads to public CI (`unsafe_transfer`), GitHub Actions workflow artifact uploads (`DisabledArtifactTransport`), Phase 0 live KVM latency qualification (open in `FEASIBILITY.md`), and Phase 3 interactive streaming / real-time input / persistent sessions (pending authorization and feasibility testing).
