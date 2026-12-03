# Proposed architecture

A short-lived Python CLI orchestrates independent project records in SQLite. Store large artifacts on disk under project/run IDs, indexed by checksum and provenance. Use argparse initially to minimize installation cost. Reconsider Typer if command complexity justifies it.

An adapter inspects an immutable revision or APK digest and returns evidence, build requirements and a build plan. Dynamic Gradle values remain unknown until an authorized build resolves the selected variant. APK inspection uses Android build-tools and bypasses compilation. Persist per-project module, variant and profile overrides.

A batch backend accepts a bounded build/test plan and returns a run ID, status and artifacts. GitHub Actions runs disposable jobs against approved source with least-privilege tokens and pinned actions. Isolate untrusted builds from credentials. Collect Gradle output, install result, launch status, screenshots, logcat and exit codes even after test failure.

A session backend leases a designated device and advertises capabilities. ADB operations select its serial explicitly. A private SSH channel with host verification and loopback-only services connects to an operator-controlled host. Session expiry and cancellation release the device and transport. scrcpy is the candidate native viewer. Browser display needs a separate measured transport.

Studio consumes comparable artifacts keyed by app revision, device profile, locale, theme, font scale and UI state. Align baselines before pixel comparison. Accessibility nodes expose reported bounds and labels. Custom drawing may hide elements. Use Maestro for compatible journeys, Perfetto for supported traces, and opt-in Paparazzi or Roborazzi for instrumented project-specific rendering comparisons.

Defer FastAPI, WebSocket and React/TypeScript until a dashboard needs concurrent local operations and event delivery. Consider Tauri only after measuring packaging benefits. MCP will call validated engine operations with scoped project permissions and finite execution budgets.
