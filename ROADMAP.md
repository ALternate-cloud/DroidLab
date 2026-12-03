# Review gates

Phase 0 received conditional approval. Live qualification remains open under the protocol in FEASIBILITY.md.

## Phase 1 plan

1. Define versioned project configuration, stable IDs, schema migrations and isolated SQLite records. Test repeated import and two projects with identical names.
2. Implement read-only local source, revision-pinned GitHub checkout and APK inspection. Start with a native sample and a real APK. Record manifest evidence, unresolved Gradle expressions and unsupported or ambiguous inputs.
3. Define adapter, batch, device and session contracts with capability discovery, explicit target selection and typed errors. Keep unavailable operations visibly unavailable.
4. Deliver CLI import, list, inspect and doctor operations. JSON includes schema version, status, findings, evidence and actionable errors. Exercise these commands in a fresh Linux workspace, including malformed APK, missing SDK tools and an offline remote.
5. Review real command outputs, fixture provenance, automated tests, repeated-import behavior and idle resource use before authorizing cloud execution.

## Subsequent evidence gates

| Phase | Evidence required |
|---|---|
| 2 · CI | A real native build and independent APK run with boot, install, launch, screenshots, logs and bounded teardown |
| 3 · Interactive | Passing live trial with measured latency, client resources and disconnect recovery |
| 4 · Studio | Reproducible journeys, baseline comparison and measured findings across profiles |
| 5 · Frameworks | Build and launch a representative project per supported adapter |
| 6 · Dashboard | Complete multi-project build, inspect, compare and performance workflows through the UI |
| 7 · Agents | CLI and permission-scoped MCP complete a bounded build-test-inspect-retest loop |
| 8 · Distribution | Clean Linux install, recovery tests, cache limits and end-to-end resource measurements |

## Phase 1 review decision and Phase 2 entry

Phase 0 received conditional approval. The universal inspection core is authorized. The mandatory first Phase 2 milestone is a time-bounded GitHub Actions emulator proof using a standalone sample. This checkout has no Git remote. A repository authorized for workflow dispatch and a verified free compute budget are dependencies. Do not provision a runner on this laptop.

Acceptance requires a successful run URL at a recorded commit, runner image and SDK/tool versions, device API/ABI/profile and explicit serial, APK checksum, successful install and launcher start, foreground activity verification, an actual viewable PNG of the launched sample, timestamped logcat, exit statuses and downloadable artifacts. Record run duration and teardown. Fail on boot timeout, failed install, wrong foreground activity, missing evidence or upload failure. Limit the job to 30 minutes, one emulator and short artifact retention. Track the live KVM trial separately under FEASIBILITY.md.

## Phase 2 authorization

Phase 1 is approved. Phase 2 starts with the mandatory emulator execution milestone. PHASE2_RESULTS.md records the repository and budget boundary. Obtain the authorized repository target before publishing workflow or fixture changes. Complete and retrieve real execution evidence before expanding the backend architecture.
