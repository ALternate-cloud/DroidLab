# Phase 2 execution status · 3 December 2026

The repository is public and authenticated access has admin and push permissions. Source and the first manual workflow were published at commit 8d235e0.

Exactly one manual workflow was dispatched. [Run 47050583863](https://github.com/ALternate-cloud/DroidLab/actions/runs/47050583863) failed with exit 127 because sdkmanager was absent from PATH. Checkout and JDK selection succeeded. APK compilation, emulator boot and Android interaction were not reached. Real execution acceptance remains incomplete.

The workflow uses standard ubuntu-24.04, workflow_dispatch only, a 30-minute timeout, serialized concurrency and read-only contents permissions. It performs no artifact uploads or cache writes. The billing API could not establish account-specific allowance because the current token lacks user scope. The initial proof therefore uses bounded base64 evidence in workflow logs. GitHub documents public standard-runner compute as free and logs as excluded from artifact storage. One-day artifact retention is deferred until artifact uploads are authorized against verified allowance. No paid service was enabled.

The standalone fixture provides a text field, navigation to a greeting screen and a confirmation state. The proof script resolves its launcher and verifies process and UI state, with before/after screenshot and hierarchy collection. These steps remain unvalidated on Android.

The sdkmanager failure has been addressed by adding SDK command-line tools, platform-tools and emulator directories to PATH. This correction is unverified on the hosted runner. No retry was dispatched. Another manual run requires authorization under the user's one-test restriction.

Phase 2 remains incomplete. Reusable backend, complete CLI integration, validated artifact retrieval and remaining execution tests follow the successful real execution milestone. Phase 3 remains gated on review.

GitHub billing conditions were checked at [Actions billing](https://docs.github.com/en/billing/concepts/product-billing/github-actions). Actual account charges were not readable. The selected compute and log-only storage path falls under the documented free conditions.
