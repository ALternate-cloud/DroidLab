# Review gates

Phase 0 received conditional approval. Live qualification remains open under the protocol in FEASIBILITY.md.

## Phase 1 plan

1. Define versioned project configuration, stable IDs, schema migrations and isolated SQLite records. Test repeated import and two projects with identical names.
2. Implement read-only local source, revision-pinned GitHub checkout and APK inspection. Start with a native sample and a real APK. Record manifest evidence, unresolved Gradle expressions and unsupported or ambiguous inputs.
3. Define adapter, batch, device and session contracts with capability discovery, explicit target selection and typed errors. Keep unavailable operations visibly unavailable.
4. Deliver CLI import, list, inspect and doctor operations. JSON includes schema version, status, findings, evidence and actionable errors. Exercise these commands in a fresh Linux workspace, including malformed APK, missing SDK tools and an offline remote.
5. Review real command outputs, fixture provenance, automated tests, repeated-import behavior and idle resource use before authorizing cloud execution.

## Subsequent evidence gates

| Phase | Status & Evidence |
|---|---|
| 1 · Universal Core | **Completed.** Validated local import, read-only inspection, SQLite state, and schema contracts. |
| 2 · CI Batch Execution | **Accepted (synthetic-fixture batch scope).** Real standalone Android journey (Run 5 `47064358050`), native Gradle build & run (Run 7 `47074830202`), and independent prebuilt APK run (Run 8 `47077592082`) passed on `ubuntu-24.04` API 35 `x86_64`. Evidence transport amended to bounded synthetic-fixture retrieval + local ZIP export (`phase2-eighth-bundle.zip`); GitHub Actions artifact uploads remain disabled pending billing/security verification. |
| 3 · Interactive | **Phase 3A feasibility review complete; live trial awaiting authorization (`PHASE3_FEASIBILITY.md`, `FEASIBILITY.md`).** Primary trial candidate: Local Waydroid (Vanilla `x86_64`) + `scrcpy`; fallback: minimal CLI Emulator KVM. Requires passing live trial (`<= 200 ms` p95 at 720p/24 FPS, `< 500 MiB` incremental target check / zero sustained swap-in, and disconnect recovery). |
| 4 · Studio | Planned (pending Phase 3): Reproducible journeys, baseline comparison and measured findings across profiles |
| 5 · Frameworks | Planned: Build and launch a representative project per supported adapter |
| 6 · Dashboard | Planned: Complete multi-project build, inspect, compare and performance workflows through the UI |
| 7 · Agents | Planned: CLI and permission-scoped MCP complete a bounded build-test-inspect-retest loop |
| 8 · Distribution | Planned: Clean Linux install, recovery tests, cache limits and end-to-end resource measurements |

## Phase 1 review decision and Phase 2 entry

Phase 0 received conditional approval. The universal inspection core is authorized. The mandatory first Phase 2 milestone is a time-bounded GitHub Actions emulator proof using a standalone sample. This checkout has no Git remote. A repository authorized for workflow dispatch and a verified free compute budget are dependencies. Do not provision a runner on this laptop.

Acceptance requires a successful run URL at a recorded commit, runner image and SDK/tool versions, device API/ABI/profile and explicit serial, APK checksum, successful install and launcher start, foreground activity verification, an actual viewable PNG of the launched sample, timestamped logcat, exit statuses and downloadable artifacts. Record run duration and teardown. Fail on boot timeout, failed install, wrong foreground activity, missing evidence or upload failure. Limit the job to 30 minutes, one emulator and short artifact retention. Track the live KVM trial separately under FEASIBILITY.md.

## Phase 2 authorization and closure

Phase 1 is **completed**. Phase 2 is **accepted within the documented synthetic-fixture batch execution scope** (`ALternate-cloud/DroidLab`, `ubuntu-24.04`, API `35`, `x86_64`, `default` profile, approved fixtures `journey-fixture`, `gradle-hello`, and `synthetic-apk`). Under the approved Phase 2 evidence transport amendment, transport-independent bounded retrieval (SHA-256 verification, decoded PNG validation, versioned v1 manifests, and local downloadable ZIP bundle export via `droidlab evidence --bundle-zip`) fulfills evidence delivery for approved synthetic fixtures while GitHub Actions artifact uploads (`DisabledArtifactTransport`), arbitrary hosted project builds, private/arbitrary APK cloud transfer (`unsafe_transfer`), and interactive streaming remain disabled/unsupported. Phase 0 live KVM feasibility qualification (`FEASIBILITY.md`) remains open, and Phase 3 awaits explicit authorization and live feasibility testing. See `PHASE2_RESULTS.md`.
