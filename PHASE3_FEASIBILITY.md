# DroidLab Phase 3A: Interactive Backend Feasibility Review

**Status:** Phase 3A feasibility investigation complete (read-only). No packages installed, no kernel changes made, no images downloaded, no cloud accounts created, and no live trial executed. Full Phase 3 implementation awaits explicit user authorization and a passing Phase 3B measured trial.

Every claim below is labeled with its evidence basis: **Observed** (directly measured on host/CLI in this session), **Documented** (verified from official/vendor documentation), **Estimated** (derived sizing/pressure bound), or **Unverified** (requires live Phase 3B execution to confirm).

---

## 1. Updated Host Observations (Revalidated 2026-12-03)

Revalidated read-only on the HP Laptop 15-bs0xx currently booted into Zorin OS 18.1:

| Probe | Observed Result | Significance for Interactive Android |
|---|---|---|
| OS & Kernel (**Observed**) | `Zorin OS 18.1` (`noble`, `ID_LIKE="ubuntu debian"`), `Linux 7.0.0-42-generic` (`x86_64`) | Matches Ubuntu 24.04 userland; not currently booted into Arch Linux + Hyprland |
| CPU (**Observed**) | `Intel(R) Core(TM) i5-7200U CPU @ 2.50GHz`, `4` logical CPUs, `VT-x` (`vmx`), `ept`, `avx2` | Dual-core/4-thread 7th-gen mobile CPU; supports KVM and `x86_64` guests |
| Physical RAM & Usage (**Observed**) | `3828 MiB` total (`~3.74 GiB`), `2405 MiB` used, `1422 MiB` available at idle | Tight RAM budget; IDE/browser workload leaves `< 1.5 GiB` free |
| Swap & ZRAM (**Observed**) | `3962 MiB` total swap: `/dev/zram0` `1.9 GiB` (`775.8 MiB` already used) + `/swapfile` `2 GiB` (`0 B` used) | Memory pressure is already active via `zram0` before starting any Android guest |
| Storage & Disk Type (**Observed**) | `sda` `931.5G` `ST1000LM035-1RK1` (`ROTA=1` rotating HDD); `/` (`sda5`, `165G` ext4) `40 GiB` free; `/media/kulosa/...` (`sda10`, `146.5G` ext4, Linux Mint 22.3); `sda6` (`75G` ext4, unmounted — likely Arch partition, **Unverified** without mounting) | Rotating HDD makes swap-in (`pswpin`) and cold VM disk reads major latency hazards; `/` has `40 GiB` free |
| GPU & Mesa (**Observed**) | `Mesa Intel(R) HD Graphics 620 (KBL GT2) (0x5916)`, `Mesa 25.2.8-0ubuntu0.24.04.4`, `OpenGL 4.6`, `OpenGL ES 3.2`, unified memory `3828MB`, `/dev/dri/{card1,renderD128}` | Direct hardware GL/GLES works; shares the same `3828 MiB` system RAM |
| Video Decode / Encode (**Observed**) | `/usr/lib/x86_64-linux-gnu/dri/{iHD_drv_video.so, i965_drv_video.so}`, `libva{,-drm,-x11,-wayland}.so.2`; `ffmpeg` reports `vaapi`, `qsv`, `h264`, `h264_vaapi`, `h264_qsv`, `libx264` (`vainfo` CLI not installed) | Kaby Lake HD 620 has Intel Quick Sync/VA-API H.264 decode & encode hardware libraries present (**Unverified** runtime decode overhead under `scrcpy`) |
| KVM (**Observed**) | `/dev/kvm` (`crw-rw----+`, ioctl `0xAE00` returned API `12`), modules `kvm_intel` & `kvm` loaded | Hardware virtualization works for the user outside restricted sandboxes |
| Binder & Namespaces (**Observed**) | Kernel config `CONFIG_PSI=y`, `CONFIG_NAMESPACES=y`, `CONFIG_USER_NS=y`, `CONFIG_ANDROID_BINDER_IPC=m`, `CONFIG_ANDROID_BINDERFS=m`; signed `/lib/modules/7.0.0-42-generic/kernel/drivers/android/binder_linux.ko.zst` exists, **not loaded**, no `/dev/binder*` or `/dev/binderfs` mounted | Kernel supports Waydroid/container Android once `binder_linux` is loaded; zero kernel recompile needed on Zorin |
| Display & Compositors (**Observed**) | `XDG_SESSION_TYPE=x11`, `XDG_CURRENT_DESKTOP=XFCE` (`zorin-os-lite`); no Wayland compositor running; `weston`, `cage`, `sway`, `hyprland` not installed (`weston`/`cage` exist in `ubuntu noble/universe`) | Running Waydroid on this Zorin XFCE X11 session requires adding a nested Wayland compositor (`cage`/`weston`) or running headless + `scrcpy`; Arch + Hyprland has native Wayland (**Documented**) |
| ADB (**Observed**) | `/home/kulosa/Android/Sdk/platform-tools/adb` (`Android Debug Bridge version 1.0.41 / 37.0.1-15733141`), `adb` daemon not running | Modern host ADB ready |
| scrcpy (**Observed**) | `/snap/bin/scrcpy` (`scrcpy 5.0.1` via unofficial snap `brlin-tw/scrcpy-snap` rev `529`, SDL `3.4.18`, `libavcodec` `61.19.101`, `libusb` `1.0.27`); Ubuntu `apt` candidate is older `1.25-1ubuntu1` (not installed) | Modern `scrcpy` exists on Zorin via Snap; notice dialog appears unless `SNAP_LAUNCHER_NOTICE_ENABLED=false` |
| Android SDK (**Observed**) | `/home/kulosa/Android/Sdk` (`901 MiB`): `build-tools/{34,35,36}`, `platforms/{35,36}`, `platform-tools`, `cmdline-tools/latest`; `emulator/` and `system-images/` absent | `droidlab doctor` reports `status: partial`, `missing: ["emulator"]` |

**Zorin OS 18.1 (current session) vs. Arch Linux + Hyprland (user's alternate environment):**
- **Zorin OS 18.1 (**Observed**)**: Has in-tree signed `binder_linux.ko.zst` ready without DKMS; `waydroid` package is absent from default `apt` repos (requires adding `repo.waydro.id`); runs X11 XFCE, so Waydroid windowing needs a lightweight Wayland compositor (`cage`/`weston`) or headless Waydroid + `scrcpy` X11 window.
- **Arch Linux + Hyprland (**Documented** / **Unverified** locally while Zorin is booted)**: Native Wayland compositor (`Hyprland`) eliminates nested compositor overhead; `waydroid` and `scrcpy` are in Arch's official `extra` repo; stock Arch `linux` kernel requires `binder_linux-dkms` (AUR) or `linux-zen` for native `binder` support.

---

## 2. Candidate Execution Backend Investigation

### Candidate A: Remote Linux KVM
- **Evaluation**: Searched current major and community cloud providers (`Oracle Cloud Always Free`, `AWS`, `GCP`, `Azure`, `GitHub Codespaces`, `Google Cloud Shell`, micro-trials).
- **Findings**:
  - **Oracle Cloud Always Free (**Documented**)**: Offers up to `4` Ampere ARM64 OCPUs / `24 GB` RAM (or `2` `1-OCPU`/`1 GB` x86 micro VMs), `200 GB` block storage, and KVM/bare-metal capability, **but mandates a valid bank-issued credit/debit card for anti-fraud identity verification** (with common regional ARM capacity shortages).
  - **AWS / GCP / Azure Free Tiers (**Documented**)**: All require credit card verification; free compute shapes generally lack nested KVM or expire after 12 months.
  - **GitHub Codespaces (**Documented**)**: Offers `120` free core-hours/month + `15 GB-month` storage without a card on personal Free plans, **but** runs in Docker containers where standard policies restrict `/dev/kvm`, stopped workspaces consume GB-month quota continuously, and `15 GB-month` is tight for SDKs + Android system images.
  - **GitHub Actions (`ubuntu-24.04`) (**Observed** in Phase 2)**: Has `/dev/kvm`, **but** is a disposable batch CI runner explicitly restricted to automated repository tests (<= 30 min jobs); using CI runners as interactive remote desktops violates intended usage and fails persistent/low-latency session requirements.
- **Verdict**: **No legitimate zero-cost, zero-payment-method, persistent remote `/dev/kvm` host exists** today unless user-provided/self-hosted hardware is supplied. **Blocked by cost/payment-method constraint.**

### Candidate B: Local Waydroid (LXC Android Container)
- **Kernel & Containers**: Host kernel (`7.0.0-42-generic`) already includes `CONFIG_ANDROID_BINDER_IPC=m`, `CONFIG_ANDROID_BINDERFS=m`, `CONFIG_NAMESPACES=y`, `CONFIG_USER_NS=y`, and `CONFIG_PSI=y` (**Observed**). `lxc` must be installed (**Observed**: available in `ubuntu noble-updates/universe`).
- **Display & GPU**: Uses host Mesa `i915` OpenGL ES 3.2 directly (**Documented** + **Observed** Intel HD 620 driver support), avoiding virtualized GPU translation copies. Requires Wayland (`cage`/`weston` on Zorin XFCE, or native Hyprland on Arch).
- **Resources**:
  - **Disk (**Documented** / **Estimated**)**: `3–5 GiB` total (`~2–2.5 GiB` Vanilla system/vendor images + app data). Fits cleanly in the `40 GiB` free space on `/`.
  - **RAM (**Documented** / **Estimated**)**: No duplicate guest Linux kernel; container idles around `50–200 MiB` (`1.5–2.5 GiB` total under heavy app workloads). Still tight against `1422 MiB` current available host RAM unless heavy desktop apps are closed during testing.
- **APK & Google Services**:
  - Native ABI is `x86_64`/`x86` (**Documented**); ARM-only APKs (`armeabi-v7a`/`arm64-v8a`) require optional proprietary translation layers (`libndk_translation` or `libhoudini` system overlay), adding security/stability risk. Universal/Java APKs and `x86_64` NDK builds work natively.
  - Google Play Services (GApps) are excluded from Vanilla images and add background RAM pressure plus uncertified device registration requirements (**Documented**). Recommended default is **Vanilla AOSP image** for DroidLab test workloads.
- **Privileges & Isolation**: Requires privileged LXC container service (`waydroid-container.service` as `root`), user-namespace/AppArmor/SELinux container isolation sharing the host kernel (**Documented**). Clean session teardown via `waydroid session stop` + `sudo systemctl stop waydroid-container`.
- **Device Profiles**: Fixed to host ABI (`x86_64`) and shares host Linux kernel version (cannot emulate arbitrary kernel versions or CPU ISAs without translation overlays). Resolution/DPI/orientation overrides exist via Waydroid properties (**Documented**).

### Candidate C: Standalone Android Emulator (Command-Line QEMU + KVM)
- **Prerequisites (**Observed** / **Documented**)**: Host has `/dev/kvm` (API `12`), `VT-x`, Mesa OpenGL 4.6, and `901 MiB` partial SDK (`platform-tools`, `platforms`). Missing `emulator` binary (`~300–500 MiB` compressed) and a system image (`~1.5–3+ GiB` download, e.g., `system-images;android-34;default;x86_64` or API `35`).
- **Resource Reality (**Documented** / **Estimated**)**:
  - Android official docs recommend **8 GB** minimum host RAM (`16 GB` recommended) and SSD storage.
  - Minimum practical emulator guest RAM is `-memory 1536` to `-memory 2048` MiB (note: API 37 emulator docs note `4096 MiB` enforcement on newest builds), plus QEMU/gfxstream/host process RSS (`~400–700 MiB`), totaling **`~2.0–2.7 GiB` incremental memory**.
  - On this `3828 MiB` laptop with rotating HDD (`ST1000LM035`) and `775.8 MiB` already compressed into `zram0` at idle, booting Emulator alongside a desktop session will almost certainly spill into HDD `/swapfile`, causing severe boot/UI latency stalls and risking swap thrashing. A minimal bare X11/TTY launch with `-memory 1536 -no-audio -gpu host` is possible ONLY as a constrained fallback experiment.
- **Graphics**: `-gpu host` (using Intel HD 620 OpenGL/EGL) avoids `swiftshader_indirect` CPU rendering spikes, though Intel Kaby Lake host-driver stability under QEMU Vulkan/GLES must be measured (**Unverified**).

### Candidate D: Physical Android Device (Optional Complementary Backend)
- **Compatibility (**Observed** / **Documented**)**: Host has `adb 37.0.1` + `scrcpy 5.0.1` + `libusb 1.0.27` ready. Physical USB or private SSH-tunneled ADB adds zero guest RAM/CPU load (`scrcpy` client only). Supports full ARM64 fidelity and hardware `MediaCodec`.
- **Role**: Supported optional target when a user already owns a device; **not** a primary solution because DroidLab explicitly avoids making a physical Android phone mandatory.

### Candidate E: Other Legitimate Alternatives
- **Redroid (Docker/Podman Android container) (**Documented**)**: Same kernel `binder_linux` needs as Waydroid, supports headless/server deployments cleanly with Mesa/Intel GPU (`renderD128`) or SwiftShader; however, running Docker daemon locally adds unnecessary memory overhead vs LXC Waydroid on a 4 GB laptop. Good future candidate if running on a self-hosted Linux home server.
- **Cuttlefish (`crosvm`/QEMU VM) (**Documented**)**: Official AOSP virtual reference platform requiring `2–4 GB` guest RAM + `2–4` vCPUs and heavy artifacts; higher resource cost than both Waydroid and minimal Emulator.
- **Commercial emulators (Genymotion, cloud device farms) / Public ADB**: Rejected (paid/licensing constraints, VirtualBox weight, or unacceptable security risk of exposing ADB).
- **Abuse of CI runners / Codespaces workarounds**: Rejected per billing, terms, and interactive-latency constraints.

---

## 3. Verified Compatibility Matrix (Summary)

All labels indicate verification state (`Observed`, `Documented`, `Estimated`, `Unverified`):

| Dimension | A: Remote Free KVM | B: Local Waydroid | C: Standalone CLI Emulator | D: Physical Device |
|---|---|---|---|---|
| **Actual availability** | **Unavailable** (no card-free KVM found; **Observed** search) | Installable (Zorin via `repo.waydro.id` + `weston`/`cage`; Arch via `extra`; **Observed**/**Doc**) | Installable via existing `sdkmanager` (**Observed**) | Optional only if user owns phone (**Doc**) |
| **Cost** | Paid / card required (**Doc**) | **$0** (**Doc**) | **$0** (**Doc**) | **$0** if owned (**Doc**) |
| **Hardware fit (4 GB, HDD, i5-7200U)** | N/A | **Tight but viable** (`~3–5 GB` disk, no VM kernel duplication; **Est**) | **Poor / High Risk** (8 GB recommended, SSD recommended, swap risk; **Doc**/**Est**) | **Excellent** (client only; **Est**) |
| **Android fidelity** | High (**Doc**) | Medium-High (AOSP/Lineage container, host kernel; **Doc**) | Very High (full guest kernel & AVD configs; **Doc**) | Native Hardware (**Doc**) |
| **APK ABIs** | `arm64` or `x86_64` (**Doc**) | `x86_64`/`x86`; ARM needs proprietary overlay (**Doc**) | `x86_64`/`x86`; Google system images may include binary translator (**Doc**) | Native `arm64-v8a` (**Doc**) |
| **Google services** | Depends on image | Excluded in Vanilla; GApps adds RAM + certification step (**Doc**) | Available in `google_apis` images (heavier RAM; **Doc**) | Full (**Doc**) |
| **Security & isolation** | Depends on SSH/host | Root `waydroid-container` daemon + LXC namespace isolation (**Doc**) | Unprivileged user process inside KVM hypervisor (**Doc**) | Physical device trust boundary |
| **Est. RAM footprint (guest + viewer)** | Remote guest; `< 200 MiB` client (**Est**) | `~200 MiB` idle, `~700–1500 MiB` active (**Est**/**Doc**) | `~2000–2700+ MiB` with `-memory 1536` (**Est**) | `~60–150 MiB` (`scrcpy` client; **Est**) |
| **Live input & `scrcpy`** | Requires remote ADB over SSH | Native Wayland input **and** `adb` + `scrcpy` (**Unverified** on Zorin snap) | Built-in window (`-gpu host`) or headless + `scrcpy` (**Unverified**) | `adb` + `scrcpy` (`uhid`/`sdk`; **Doc**) |
| **Device profiles** | Customizable VM | Resolution/DPI props; host kernel/ABI fixed (**Doc**) | Rich AVD APIs (`33`–`36`), skins, rotation, sensors (**Doc**) | Fixed hardware |
| **Install complexity** | N/A | Medium (on Zorin X11: repo + `weston`/`cage` + `binder_linux`); Low on Arch+Hyprland (**Doc**/**Obs**) | Low (`sdkmanager`, but multi-GB download; **Obs**) | Trivial (USB debugging; **Doc**) |
| **Dev & maintenance** | High (cloud provisioning) | Medium (service + LXC lifecycle + ADB correlation) | Low (already aligns with `proof_journey.py` CLI patterns) | Low (reuses ADB layer) |
| **Remaining unknowns** | No zero-card host | Real RSS on 4 GB Zorin; Snap `scrcpy` ADB compatibility; `adbd` + H.264 encode inside Waydroid | Actual HDD boot time & `pswpin` swap impact on 4 GB host; `-gpu host` stability on HD 620 | USB/network latency on user hardware |

---

## 4. Interactive Streaming Strategy (`scrcpy`)

- **Local Inventory (**Observed**)**: `/snap/bin/scrcpy` (`5.0.1`, SDL `3.4.18`, `libavcodec` `61.19.101`) supports:
  - `--video-codec=h264`, `--video-encoder`, `-m/--max-size`, `--max-fps` (bounded 720p@24 FPS configuration)
  - Input forwarding: `--keyboard={disabled,sdk,uhid,aoa}`, `--mouse={disabled,sdk,uhid,aoa}` (`uhid` requires kernel `/dev/uhid`), touch/tap/swipe/scroll, shortcut controls (`HOME`/`BACK`/`APP_SWITCH`/notification panel)
  - Screen recording: `-r/--record=file.mp4` (`mp4`/`mkv`/`m4a`/`opus`/etc.) and `--record-orientation`
  - Orientation & clipboard: `--display-orientation`, bidirectional clipboard autosync (`--no-clipboard-autosync` opt-out)
  - Explicit targeting: `-s/--serial=<serial>`
  - Headless / screen power saving: `-S/--turn-screen-off`, `--no-audio`
- **Remote / Private Transport Architecture (**Documented**)**: Always bind remote `adb` to loopback only (`localhost:5037` or forwarded TCP port over `ssh -L` with host key verification; zero public ADB exposure).
- **Observed / Version-Specific Caveats**:
  1. Installed `scrcpy` is an **unofficial Snap** (`brlin-tw/scrcpy-snap` rev `529`). Running it shows an interactive GUI notice unless `SNAP_LAUNCHER_NOTICE_ENABLED=false` is exported, and Snap strict confinement can restrict writing `--record` recordings to `/tmp` (recording into a directory under `$HOME` avoids Snap confinement failures) and may bundle its own `adb` server binary (**Unverified** conflict with `/home/kulosa/Android/Sdk/platform-tools/adb` unless `ADB` path / matching server is verified).
  2. Ubuntu's `apt` `scrcpy` (`1.25`) is outdated and lacks modern `--keyboard=uhid`, `--video-codec` selection, and newer Android API fixes.
  3. On hardware decoding (**Observed**/**Unverified**): Intel HD 620 supports VA-API H.264 (`iHD_drv_video.so`, `i965_drv_video.so`, `libva`), while `scrcpy`'s `libavcodec` hardware decoder integration inside Snap must be verified empirically vs low-CPU software decoding at 720p24.

---

## 5. Recommended Primary & Fallback Architecture

1. **Primary Candidate — Local Waydroid (Vanilla x86_64 image + `scrcpy` / `adb`)**:
   - **Rationale**: Eliminates hypervisor/guest-kernel RAM duplication on a `3.74 GiB` RAM, rotating-HDD laptop (`~200 MiB` container idle vs `>= 2 GiB` KVM emulator floor), leverages existing Mesa Intel HD 620 acceleration (`OpenGL ES 3.2`) and in-tree signed `binder_linux.ko.zst` on Zorin (`7.0.0-42-generic`), and requires `$0` infrastructure cost. Works most cleanly on the user's **Arch Linux + Hyprland** native Wayland desktop, and can also be trialed on **Zorin OS 18.1** using a lightweight Wayland compositor (`cage`/`weston`) or headless session + `scrcpy`.
2. **Fallback Candidate — Minimal Standalone CLI Emulator (Local KVM, API 34/35 non-Play image, `-memory 1536`, `-gpu host`)**:
   - **Rationale**: Requires zero system `apt` repos or Wayland compositor changes and provides highest Android profile fidelity, **but** carries severe RAM/swap-thrash risk on `3.74 GiB` RAM + rotating HDD. Reserved only if Waydroid fails compatibility/UX requirements (and tested in a stripped desktop environment).
3. **Complementary Optional Path**: Candidate D (**Physical Device via USB/private SSH ADB**) remains an additive zero-overhead option whenever a user attaches a phone.

---

## 6. Cost and Security Assessment

- **Cost**: `$0` for Waydroid, standalone Emulator, Physical Device, `adb`, and `scrcpy`. Rejected all remote KVM/cloud GPU providers requiring credit cards, payments, or exceeding free limits. CI (`github-actions`) stays strictly for Phase 2 batch workflows (`<= 30 min`).
- **Security**:
  - Waydroid runs `waydroid-container` with `root` privileges to mount Android rootfs/overlay and `binderfs`; keep system rootfs immutable for untrusted APKs, avoid third-party closed-source ARM translation blobs (`libhoudini`/`libndk_translation`) and Google account sign-ins during untrusted test runs.
  - Enforce loopback-only ADB (`127.0.0.1`), explicit serial targeting (`-s`), `SNAP_LAUNCHER_NOTICE_ENABLED=false` isolation, and deterministic session teardown removing container mounts and forwarding sockets.
  - Private SSH tunnels (if remote host is later user-supplied) require explicit host-key verification and no passwordless exposed ADB ports (`0.0.0.0:5555` forbidden).

---

## 7. Performance Acceptance & Repeatable Measurement Protocol

Targets preserved from `FEASIBILITY.md`:
- `720p`-class stream (`--max-size=1280` or native `720x1280`), `>= 24 FPS` delivered during active scrolling for **10 minutes** (`600 s`).
- `>= 50` measured input-to-visible-frame events on **one host monotonic clock**, reporting **median** and **p95** (`p95 <= 200 ms`).
- **Critical Guest-Accounting Rule**: Because the Android guest executes locally on the HP 15-bs0xx, DroidLab will measure **total incremental system memory and CPU** (Android guest container/QEMU process tree + Wayland compositor if launched + ADB daemon + `scrcpy` client + system `MemAvailable` delta), NOT `scrcpy` client RSS in isolation!
  - Target baseline threshold (against `FEASIBILITY.md`): incremental resident memory below `500 MiB` (likely exceeded by any full Android runtime — must be measured honestly against total system stability and **zero sustained HDD swap-in**), mean incremental CPU `< 1` logical core (`< 25%` across 4 logical CPUs / `< 100%` of one core).

### Measurement Design & Collection Plan

| Metric | Measurement Method |
|---|---|
| Cold boot time | `clock_monotonic()` from container/VM start to `adb -s <serial> shell getprop sys.boot_completed == 1` |
| App launch time | `adb -s <serial> shell am start -W -n <pkg>/<act>` (`TotalTime` ms) + first drawn frame |
| Remote RTT (if remote) | 20 TCP/SSH echo probes prior to stream start (median & p95 ms; `0` / N/A on local guest) |
| Input-to-visible latency (`>= 50` events) | Local Python harness sends ADB/HID tap/scroll events against a deterministic high-contrast synthetic test APK (`synthetic-hello.apk` or instrumented counter/color-flip test screen), recording `t_send = time.monotonic_ns()` alongside captured screen frame timestamps / recorded `mp4` pts mapped back to host `time.monotonic_ns()` (`t_visible - t_send`) |
| Delivered FPS & dropped frames | `ffprobe` / `libavformat` packet & decoded frame timestamps over the 10-minute `scrcpy --record` / null-muxed capture during continuous automated scroll (`adb shell input swipe` loop) vs expected cadence |
| Process-tree RSS & total RAM | Sample `/proc/<pid>/smaps_rollup` (`Pss`/`Rss`) every `1.0s` across guest processes + `waydroid`/`qemu` + compositor + `adb` + `scrcpy` PLUS host `/proc/meminfo` (`MemAvailable`) & `/proc/pressure/memory` (`PSI` `some`/`full` avg10) relative to pre-trial idle baseline |
| CPU utilization | Sample `/proc/<pid>/stat` (`utime + stime`) + `/proc/stat` total delta every `1.0s` (total host % + per-component cores) |
| Swap activity | Sample `/proc/vmstat` (`pswpin`, `pswpout`) and `/sys/block/zram0/mm_stat` every `1.0s`; check HDD backing swap `/swapfile` stays quiet (zero sustained HDD swap-in) |
| Streaming bandwidth | Read H.264 stream byte rate directly from `scrcpy` socket / `adb` traffic counter (`bytes/s`) |
| Disconnect & reconnect recovery | Kill `scrcpy` client (and drop/re-establish ADB transport), measure time until live frame + input work again |
| Cleanup completeness | Verify `waydroid session stop` / container shutdown, zero orphaned guest/compositor/`scrcpy` processes, and host `MemAvailable` restoration |

*(No benchmark numbers are fabricated here; all live metrics await Phase 3B execution.)*

---

## 8. Proposed Phase 3B Live Trial Plan (Pending Authorization)

- **Target Environment**:
  - **Recommended Option 1 (Preferred)**: Boot **Arch Linux + Hyprland** (native Wayland), install `waydroid` (from official `extra` repo) and load `binder_linux` (`linux-zen` or `binder_linux-dkms`).
  - **Option 2 (If run on current Zorin OS 18.1 X11)**: Add `repo.waydro.id`, install `waydroid` (`~50 MB` package deps + `lxc`), install `weston` or `cage` (`~5 MB` nested Wayland compositor from `noble/universe`), run `sudo modprobe binder_linux devices=binder,hwbinder,vndbinder`.
- **Downloads & Disk Budget (**Estimated**)**: Waydroid Vanilla `x86_64` Android 13/14/15 system+vendor images (`~1.2–1.5 GiB` download, `~3–4 GiB` extracted in `/var/lib/waydroid`). Total disk footprint fits cleanly inside `40 GiB` free on `/`.
- **Privileges Required**: `sudo` for package installation, `modprobe binder_linux`, `waydroid init`, and starting/stopping `waydroid-container.service`.
- **Cleanup & Rollback Procedure**: Stop session (`waydroid session stop`), stop container (`sudo systemctl stop waydroid-container`), remove test APKs, optionally disable/purge Waydroid (`/var/lib/waydroid`, `sudo apt purge waydroid` or `sudo pacman -Rns waydroid`) cleanly if trial fails.
- **Guest & Streaming Configuration**:
  - Headless or `720x1280` Waydroid display + existing `fixtures/apk/synthetic-hello.apk` (SHA-256 `fa3901ec56d64544b85790afab8413a847bf0351338242951ffc0c4507146074`, `8611` bytes) or a minimal scrolling test screen if scroll FPS is tested cleanly.
  - `SNAP_LAUNCHER_NOTICE_ENABLED=false /snap/bin/scrcpy -s <waydroid_adb_serial> --video-codec=h264 --max-size=1280 --max-fps=24 --no-audio --record="$HOME/droidlab-trial.mp4"`.
- **Interaction Sequence & Benchmark**: Cold boot timing -> install/launch approved synthetic APK -> affirmative foreground verification -> baseline `before.png` -> `50` timed input events -> `10-minute` continuous scroll capture with `1.0s` RSS/CPU/PSI/`vmstat` sampling -> disconnect & reconnect test -> `after.png` -> timestamped `logcat` -> teardown & cleanup audit.
- **Acceptance Criteria**: All targets in Section 7 met without sustained HDD swap thrashing or OOM kills; clean teardown verified.
- **Stop Conditions (Abort Immediately)**:
  1. Host `MemAvailable` drops below `250 MiB` or `swapfile` sustained `pswpin > 0` for `> 10` consecutive seconds (`PSI memory full > 20%`).
  2. Kernel panic / GPU hang / unrecoverable `binder` failure.
  3. Any download/dependency exceeds bounded disk headroom or attempts GApps/arbitrary network downloads.

---

## 9. Required User Authorizations Before Phase 3B

Explicit approval is required from the user for:
1. Target OS choice for the live trial (**Arch Linux + Hyprland** vs **Zorin OS 18.1 X11 + nested `cage`/`weston`**).
2. Installing Waydroid (+ `lxc`, and `weston`/`cage` if on Zorin, or `binder_linux-dkms`/`linux-zen` if on Arch) using `sudo`.
3. Loading `binder_linux` kernel module (`modprobe binder_linux`) and starting `waydroid-container`.
4. Downloading the `~1.2–1.5 GiB` Vanilla AOSP `x86_64` Waydroid system/vendor images.
5. Executing one bounded 10-minute benchmark run (`Phase 3B`).

## 10. Remaining Feasibility Blockers

1. **Physical RAM limit (`3828 MiB` total, `1422 MiB` available at rest)**: Even lightweight Waydroid may approach or exceed total incremental `500 MiB` guest+client budget; must verify whether active app + Waydroid avoids HDD swap thrashing on minimal desktop usage.
2. **Current X11 desktop (`XFCE` on Zorin OS 18.1)**: Requires a nested Wayland compositor or switching to Arch Linux + Hyprland for native Wayland execution.
3. **Unofficial Snap `scrcpy` (`5.0.1`) interoperability**: Must verify ADB daemon coordination with `/home/kulosa/Android/Sdk/platform-tools/adb` and Intel VA-API hardware decode behavior inside Snap confinement.
4. **No zero-card free remote Linux `/dev/kvm` host**: Offloading the Android guest to free cloud hardware remains blocked unless user-supplied remote hardware or payment verification is authorized.
