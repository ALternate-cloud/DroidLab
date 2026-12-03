# DroidLab

DroidLab is a Linux Python 3.11+ CLI for inspecting Android projects and running bounded batch Android executions. Runtime dependencies use the Python standard library; APK inspection needs Android SDK Build Tools (`aapt2` and `apksigner`), and schema validation in tests uses `jsonschema`.

```bash
python3 -m droidlab doctor
python3 -m droidlab import fixtures/native/gradle-hello
python3 -m droidlab import fixtures/apk/synthetic-hello.apk
python3 -m droidlab list
python3 -m droidlab inspect PROJECT_ID
python3 -m droidlab capabilities
python3 -m droidlab capabilities --backend github-actions
python3 -m droidlab run PROJECT_ID --backend github-actions --repository https://github.com/OWNER/REPOSITORY --revision FULL_COMMIT_SHA --dry-run
python3 -m droidlab evidence EXECUTION_ID --out-dir ./evidence --bundle-zip ./evidence.zip
```

Use the global option `--state /private/directory` before the command to isolate a workspace. The default is `$XDG_STATE_HOME/droidlab`, falling back to `~/.local/state/droidlab`. State directories must be owned by the current user with mode 0700. SQLite transactions protect metadata and duplicate imports. Source paths are referenced and metadata is captured at import time. Inspect reads that saved snapshot. Source edits require a new source location for another import in this phase.

Every command returns a version 1 JSON envelope. Success exits 0 with `ok: true` and `data`. Failure exits 1 with `ok: false` and `error.code` and `error.message`. Help uses normal CLI text. The schemas in `schemas/` cover response envelopes, configuration, projects, native/APK metadata and execution contracts.

Optional `droidlab.json` at a source root accepts `schema_version: 1` and nonempty `name` and `variant` strings. These are stored preferences. Variant resolution requires a future build adapter. Unknown keys and malformed configuration fail explicitly.

Native detection handles literal Groovy/Kotlin Android application plugins, conventional version-catalog plugin aliases, root modules and included nested modules. Metadata carries relative evidence paths. Dynamic SDK expressions, computed package names and ambiguous values remain null. Values describe source declarations. Gradle execution and manifest merging are future work. Symlinked inspected source files are rejected. Static reads have size and module limits.

APK inspection uses a bounded private copy, aapt2 badging, SHA-256 and a timeout. It reports manifest metadata without verifying installability, signatures or execution. Duplicate APK content is rejected regardless of filename. Native duplicates use canonical source paths. GitHub duplicates use canonical repository URL and exact commit. Public GitHub checkouts are temporary and run without user Git hooks or credential helpers. Private repositories and refresh/delete operations remain unsupported.

Doctor reports available executables and platform files in the current process environment. A tool's presence does not prove that it runs, that SDK licenses are accepted, or that an emulator can boot. KVM access inside a sandbox can differ from host access.

Phase 1 inspection (`capabilities`) remains backward-compatible and `inspection_only` for unrestricted arbitrary projects. Backend-scoped `capabilities --backend github-actions` reflects Phase 2 acceptance within the approved synthetic-fixture batch scope (`ubuntu-24.04`, Android API `35` `x86_64`, `default` profile, repository `ALternate-cloud/DroidLab`):

- **Validated hosted capabilities**: standalone Android journey (Run 5), native Gradle fixture build & execution (Run 7), independent synthetic APK execution without build (Run 8), UI automation & foreground checks, bounded screenshot & timestamped log retrieval, and local verified ZIP evidence export (`--bundle-zip`).
- **Unsupported capabilities**: private APK cloud transfer (`unsafe_transfer`), arbitrary hosted projects/repositories, GitHub Actions artifact uploads (`DisabledArtifactTransport`), live interactive streaming, real-time remote input, and persistent cloud Android sessions.
- **Project status**: Phase 1 **Completed**; Phase 2 **Accepted (synthetic-fixture batch scope with amended transport-independent evidence retrieval)**; Phase 0 live feasibility qualification (`FEASIBILITY.md`) **Open**; Phase 3 **Pending authorization and feasibility testing**.

## Verification

```bash
python3 -m venv /tmp/droidlab-tests
/tmp/droidlab-tests/bin/pip install -r requirements-test.txt
/tmp/droidlab-tests/bin/python -m unittest discover -v
```

The schema tests require `jsonschema`. SDK integration tests require `aapt2` and an installed platform `android.jar` (`apksigner` is used for signature verification). Source fixtures cover `fixtures/native/root-groovy`, `fixtures/native/nested-kotlin`, `fixtures/native/gradle-hello`, `fixtures/journey`, and prebuilt `fixtures/apk/synthetic-hello.apk`.

See `docs/PHASE1_RESULTS.md`, `PHASE2_RESULTS.md`, `ROADMAP.md`, and `FEASIBILITY.md` for verified evidence, scope boundaries, and Phase 3 readiness criteria.
