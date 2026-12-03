# DroidLab

Phase 1 provides a Linux Python 3.11+ CLI for importing and inspecting Android sources and APKs. Run it from this checkout. Runtime dependencies use the Python standard library. APK inspection additionally needs Android SDK Build Tools with aapt2.

```bash
python3 -m droidlab doctor
python3 -m droidlab import fixtures/native/root-groovy
python3 -m droidlab import fixtures/native/nested-kotlin
python3 -m droidlab list
python3 -m droidlab inspect PROJECT_ID
python3 -m droidlab import /path/to/application.apk
python3 -m droidlab import https://github.com/OWNER/REPOSITORY --revision FULL_COMMIT_SHA
python3 -m droidlab capabilities
```

Use the global option `--state /private/directory` before the command to isolate a workspace. The default is `$XDG_STATE_HOME/droidlab`, falling back to `~/.local/state/droidlab`. State directories must be owned by the current user with mode 0700. SQLite transactions protect metadata and duplicate imports. Source paths are referenced and metadata is captured at import time. Inspect reads that saved snapshot. Source edits require a new source location for another import in this phase.

Every command returns a version 1 JSON envelope. Success exits 0 with `ok: true` and `data`. Failure exits 1 with `ok: false` and `error.code` and `error.message`. Help uses normal CLI text. The schemas in `schemas/` cover response envelopes, configuration, projects, native/APK metadata and execution contracts.

Optional `droidlab.json` at a source root accepts `schema_version: 1` and nonempty `name` and `variant` strings. These are stored preferences. Variant resolution requires a future build adapter. Unknown keys and malformed configuration fail explicitly.

Native detection handles literal Groovy/Kotlin Android application plugins, conventional version-catalog plugin aliases, root modules and included nested modules. Metadata carries relative evidence paths. Dynamic SDK expressions, computed package names and ambiguous values remain null. Values describe source declarations. Gradle execution and manifest merging are future work. Symlinked inspected source files are rejected. Static reads have size and module limits.

APK inspection uses a bounded private copy, aapt2 badging, SHA-256 and a timeout. It reports manifest metadata without verifying installability, signatures or execution. Duplicate APK content is rejected regardless of filename. Native duplicates use canonical source paths. GitHub duplicates use canonical repository URL and exact commit. Public GitHub checkouts are temporary and run without user Git hooks or credential helpers. Private repositories and refresh/delete operations remain unsupported.

Doctor reports available executables and platform files in the current process environment. A tool's presence does not prove that it runs, that SDK licenses are accepted, or that an emulator can boot. KVM access inside a sandbox can differ from host access.

Execution interfaces describe batch backends, device requests, sessions, events, visual evidence, test results and performance measurements. The current capability response marks execution operations unsupported. Device screenshots, interaction and cloud execution await implemented backends.

## Verification

```bash
python3 -m venv /tmp/droidlab-tests
/tmp/droidlab-tests/bin/pip install -r requirements-test.txt
/tmp/droidlab-tests/bin/python -m unittest discover -v
```

The schema tests require jsonschema. SDK integration tests require aapt2 and an installed platform android.jar. Tests report skips when those prerequisites are absent. Two standalone source fixtures exercise root Groovy and nested Kotlin DSL layouts. The APK fixture recipe is in `tests/fixtures/apk/README.md`. Its manifest-only APK supports inspection tests.

See `docs/PHASE1_RESULTS.md` for execution evidence and limitations. The mandatory first Phase 2 milestone in ROADMAP.md defines the bounded Actions emulator run and acceptance criteria.
