# Interactive feasibility review · 2 December 2026

**Decision pending.** The first candidate is a command-line Android Emulator on an operator-controlled Linux KVM host, viewed on the laptop with scrcpy. Its feasibility depends on access to such a host at acceptable cost, usable encoding on its Android image, and measured network latency. No host or live session was demonstrated.

## Host observations

| Probe | Observed result | Consequence |
|---|---|---|
| uname, os-release, lscpu | Zorin OS 18.1, Linux 7.0 x86-64, i5-7200U, VT-x | Compatible CPU instruction set |
| free -h, df -h, lsblk | 3.7 GiB RAM, 1.9 GiB available, 561 MiB swap used, 41 GiB free on rotating disk | A local build alongside a virtual device risks paging |
| Device nodes | Host /dev/kvm exists, hidden inside sandbox | Emulator acceleration still needs a successful per-user acceleration check |
| SDK inventory | Platforms 35/36, build-tools 34–36, ADB 37.0.1, Java and gh available | Some inspection tools already installed |
| Emulator inventory | SDK lacks emulator and system-images directories, default AVD directory absent | Local virtual boot untested |
| Desktop and ADB | X11, scrcpy executable present, Waydroid absent from PATH, host adb devices -l returned zero devices | No screen, input, recording or latency result |

Intel HD 620 is user-reported. GPU decode, sustained memory pressure and usable encoder support require measurement. Git has no configured remote. No runner was dispatched. The supplied [conversation link](https://chatgpt.com/share/6b103005-1d0c-83ee-a006-d88dbf0ab9d9) returned HTTP 200 with generic preview metadata and a self-link. Transcript review requires a readable export.

## Candidate assessment

| Candidate | Feasibility and decision |
|---|---|
| Remote KVM emulator | First trial if an existing free host is available. Use SDK CLI, a matching guest ABI and a private authenticated connection. Operator supplies compute. |
| Local standalone emulator | Possible fallback with KVM. System image download, HDD startup and 4 GB RAM make a measured trial necessary. [Android acceleration](https://developer.android.com/studio/run/emulator-acceleration) |
| Local Waydroid | Shares Linux kernel. Verify binder support, Wayland session, GPU compatibility and APK ABI before installing. Container fidelity varies from Google emulator profiles. [Waydroid installation](https://docs.waydro.id/usage/install-on-desktops) |
| GitHub temporary debugging | Evaluate through a bounded diagnostic rerun attached to a repository test, collecting video, logs and screenshots. Live forwarding has unverified policy fit, connectivity and latency. Exclude it from the interactive design. |
| Existing Android device | Optional compatibility check over authorized USB ADB. Cannot establish phone-free feasibility. |

scrcpy provides display, control and recording for a compatible running device. It needs a working Android guest and encoder. [Upstream scrcpy](https://github.com/Genymobile/scrcpy)

## CI constraints

Standard hosted runners for public repositories have free compute. GitHub Free lists 2,000 included monthly minutes for private use and 500 MB artifact storage shared with Packages. Larger runners incur charges. A hosted job has a six-hour ceiling. Plan for a 30-minute project job, one active job per project, short artifact retention and explicit cancellation. Verify account headroom and spending controls before dispatch. Tie every job to a repository build or test. [Billing](https://docs.github.com/en/billing/concepts/product-billing/github-actions) · [Limits](https://docs.github.com/en/actions/reference/limits) · [Additional product terms](https://docs.github.com/en/site-policy/github-terms/github-terms-for-additional-products-and-features)

## Live trial and acceptance gate

1. Obtain an authorized virtual host or stage a local trial. Record host, image, API, ABI, KVM check, tool versions, network RTT and actual cost. Use a disposable guest and a non-sensitive APK.
2. Install and launch the APK on an explicitly selected serial. Drive a visible state change with mouse, keyboard, tap, swipe, scroll and long-press. Rotate, relaunch, change profile and recover after disconnect. Save before/after PNGs, playable recording and timestamped logcat.
3. Proposed baseline is 720p at 24 delivered frames/s during scrolling for ten minutes. Record 50 input events and first visible responses on one client clock using an instrumented input marker and display capture. Report median and p95, targeting p95 at most 200 ms. Record capture overhead and dropped frames.
4. Sample client process-tree RSS and CPU every second against idle baseline. Target peak incremental RSS below 500 MiB, mean CPU below one logical core and no sustained swap-in. Track cold start separately. Confirm teardown removes forwarding and compute. Archive raw samples and report every failed capability.

Live backend selection requires measured results. If the remote host is unavailable and neither local option meets the budget, ship only independently verified batch capabilities pending another live trial.

## Phase 1 & Phase 3A follow-up

- **Phase 1 follow-up (2 December 2026)**: A host-side read-only KVM ioctl returned API version 12, confirming user access to `/dev/kvm` outside restricted sandboxes.
- **Phase 3A revalidation (3 December 2026)**: Revalidated HP 15-bs0xx (`i5-7200U`, `Intel HD Graphics 620` Mesa `25.2.8` + VA-API `iHD`/`i965`, `3828 MiB` RAM with `1422 MiB` available and `775.8 MiB` active in `/dev/zram0`, `ST1000LM035` rotating HDD with `40 GiB` free on `/`, Zorin OS 18.1 `Linux 7.0.0-42-generic` XFCE X11). Confirmed signed in-tree `binder_linux.ko.zst` and `CONFIG_ANDROID_BINDERFS=m` on Zorin, `scrcpy 5.0.1` via `/snap/bin/scrcpy`, `adb 37.0.1`, and `901 MiB` SDK missing `emulator/` and `system-images/`.
- **Decision**: Remote free KVM remains blocked by credit-card requirements across providers; Standalone CLI Emulator poses severe RAM/HDD-swap thrashing risk on `3.74 GiB` RAM. **Local Waydroid (Vanilla `x86_64`) + `scrcpy`** is recommended as the primary Phase 3B live trial candidate (minimal CLI Emulator as fallback). See `PHASE3_FEASIBILITY.md` for full Phase 3A findings, measurement design, and the proposed Phase 3B trial awaiting authorization.
