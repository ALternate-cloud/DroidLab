"""Mocked unit tests for the Phase 2 cloud proof harness and diagnostics."""
import base64
import hashlib
import io
import json
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest
import zlib

from tools import proof_journey as pj


def make_fake_png(width: int = 10, height: int = 20, extra_bytes: int = 0) -> bytes:
    """Build a valid RGB PNG image with optional trailing data or uncompressed size padding."""
    def chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    ihdr_data = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    # Mix pseudo-random/varied bytes when extra_bytes > 0 so compressed PNG exceeds transport limit.
    if extra_bytes > 0:
        row = b"\x00" + bytes(((i * 73 + 19) % 256) for i in range(width * 3))
        raw_pixels = b"".join(
            b"\x00" + bytes((((r * 37 + c * 91) ^ 0x5A) % 256) for c in range(width * 3))
            for r in range(height)
        )
        idat = zlib.compress(raw_pixels, level=0) + (b"Z" * extra_bytes)
        # Keep CRC valid on IDAT? Better: put incompressible data inside an ancillary tEXt chunk so PNG stays 100% valid!
        text_chunk = chunk(b"tEXt", b"pad\x00" + (b"X" * extra_bytes))
        normal_row = b"\x00" + (b"\x42" * (width * 3))
        idat_data = zlib.compress(normal_row * height)
        return pj.PNG_SIGNATURE + chunk(b"IHDR", ihdr_data) + text_chunk + chunk(b"IDAT", idat_data) + chunk(b"IEND", b"")
    row = b"\x00" + (b"\x42" * (width * 3))
    idat_data = zlib.compress(row * height)
    return pj.PNG_SIGNATURE + chunk(b"IHDR", ihdr_data) + chunk(b"IDAT", idat_data) + chunk(b"IEND", b"")


def make_ui_xml(*texts: str, content_descs: tuple[str, ...] = (), button_texts: tuple[str, ...] = ()) -> bytes:
    """Build a minimal uiautomator XML hierarchy."""
    nodes = [
        f'<node text="{t}" class="android.widget.TextView" enabled="true" clickable="false" bounds="[0,0][100,40]" />'
        for t in texts
    ]
    nodes.extend(
        f'<node text="{b}" class="android.widget.Button" enabled="true" clickable="true" bounds="[0,0][100,40]" />'
        for b in button_texts
    )
    nodes.extend(
        f'<node text="" content-desc="{d}" class="android.widget.EditText" enabled="true" clickable="true" bounds="[10,50][210,90]" />'
        for d in content_descs
    )
    return f'<?xml version="1.0" encoding="UTF-8"?><hierarchy>{"".join(nodes)}</hierarchy>'.encode("utf-8")


class FakeClock:
    """Deterministic monotonic clock advanced by sleep calls."""

    def __init__(self, start: float = 100.0):
        self.now = start

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class CloudProofTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.proc_root = self.root / "proc"
        self.proc_root.mkdir()
        self.out_dir = self.root / "evidence"
        self.sdk = self.root / "sdk"
        img_dir = self.sdk.joinpath("system-images", "android-35", "google_apis", "x86_64")
        img_dir.mkdir(parents=True)
        (img_dir / "source.properties").write_text("Pkg.Revision=5\nSystemImage.GpuSupport=true\n", encoding="utf-8")
        (self.sdk / "platforms" / "android-35").mkdir(parents=True)
        (self.sdk / "platforms" / "android-35" / "android.jar").write_bytes(b"jar")
        (self.sdk / "build-tools" / "35.0.0").mkdir(parents=True)
        (self.sdk / "cmdline-tools" / "latest" / "bin").mkdir(parents=True)
        (self.sdk / "platform-tools").mkdir(parents=True)
        (self.sdk / "emulator" / "qemu" / "linux-x86_64").mkdir(parents=True)
        for exe in (
            self.sdk / "emulator" / "emulator",
            self.sdk / "platform-tools" / "adb",
            self.sdk / "cmdline-tools" / "latest" / "bin" / "avdmanager",
            self.sdk / "emulator" / "qemu" / "linux-x86_64" / "qemu-system-x86_64",
        ):
            exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            exe.chmod(0o755)

        self.avd_home = self.root / "avd"
        self.avd_home.mkdir()
        (self.avd_home / "proof.ini").write_text("avd.ini.encoding=UTF-8\n", encoding="utf-8")
        (self.avd_home / "proof.avd").mkdir()

        self.emu_log = self.root / "emulator.log"
        self.emu_pid_file = self.root / "emulator.pid"
        self.emu_exit_file = self.root / "emulator.exit"
        self.emu_args_file = self.root / "emulator-args.txt"
        self.accel_file = self.root / "accel-check.txt"
        self.accel_rc_file = self.root / "accel-rc.txt"
        self.emu_ver_file = self.root / "emulator-version.txt"
        self.emu_ver_rc_file = self.root / "emulator-version.rc"
        self.qemu_path_file = self.root / "qemu-path.txt"
        self.qemu_ldd_file = self.root / "qemu-ldd.txt"
        self.list_avds_file = self.root / "list-avds.txt"
        self.preflight_file = self.root / "preflight.json"
        self.kvm_file = self.root / "dev_kvm"

        self.emu_args_file.write_text("emulator\n-avd\nproof\n-port\n5554\n", encoding="utf-8")
        self.accel_file.write_text("KVM (version 12) is installed and usable.\n", encoding="utf-8")
        self.accel_rc_file.write_text("0\n", encoding="utf-8")
        self.emu_ver_file.write_text("Android emulator version 37.3.10.0\n", encoding="utf-8")
        self.emu_ver_rc_file.write_text("0\n", encoding="utf-8")
        self.qemu_path_file.write_text(
            str(self.sdk / "emulator" / "qemu" / "linux-x86_64" / "qemu-system-x86_64") + "\n",
            encoding="utf-8",
        )
        self.qemu_ldd_file.write_text("\tlibpulse.so.0 => /lib/x86_64-linux-gnu/libpulse.so.0 (0x0)\n", encoding="utf-8")
        self.list_avds_file.write_text("proof\n", encoding="utf-8")
        self.kvm_file.write_text("", encoding="utf-8")
        self.kvm_file.chmod(0o666)
        (self.proc_root / "cpuinfo").write_text("model name\t: Test x86_64\nflags\t\t: fpu vmx hypervisor\n", encoding="utf-8")
        (self.proc_root / "meminfo").write_text(
            "MemTotal:        16366488 kB\nMemAvailable:    15342828 kB\nSwapTotal:             0 kB\nSwapFree:              0 kB\n",
            encoding="utf-8",
        )

    def _set_proc_state(self, pid: int, state_char: str, comm: str = "qemu-system (x86)") -> None:
        pdir = self.proc_root / str(pid)
        pdir.mkdir(exist_ok=True)
        (pdir / "stat").write_text(f"{pid} ({comm}) {state_char} 1 1 1 0 -1 0 0\n", encoding="utf-8")

    def _config(self, **overrides) -> pj.ProofConfig:
        defaults = dict(
            out_dir=self.out_dir,
            avd_home=self.avd_home,
            emulator_log_path=self.emu_log,
            emulator_pid_path=self.emu_pid_file,
            emulator_exit_path=self.emu_exit_file,
            emulator_args_path=self.emu_args_file,
            accel_check_path=self.accel_file,
            accel_rc_path=self.accel_rc_file,
            emulator_version_path=self.emu_ver_file,
            emulator_version_rc_path=self.emu_ver_rc_file,
            qemu_path_file=self.qemu_path_file,
            qemu_ldd_path=self.qemu_ldd_file,
            list_avds_path=self.list_avds_file,
            preflight_path=self.preflight_file,
            proc_root=self.proc_root,
            kvm_path=self.kvm_file,
            android_home=self.sdk,
            emulator_pid=4242,
            boot_timeout_seconds=600.0,
            poll_interval_seconds=2.0,
            min_free_disk_bytes=1,
            execution_id="test-run-1",
            source_revision="deadbeef",
        )
        defaults.update(overrides)
        return pj.ProofConfig(**defaults)

    @staticmethod
    def _ok_cmd(cmd, timeout=15.0):
        if "-version" in cmd:
            return 0, "Android emulator version 35.1.4.0\nCopyright"
        if "avdmanager" in cmd:
            return 0, "Name: proof\nPath: /tmp/.android/avd/proof.avd"
        return 0, ""

    @staticmethod
    def _decode_stream(stream_text: str) -> dict[str, bytes]:
        files: dict[str, bytes] = {}
        name = None
        chunks: list[str] = []
        for line in stream_text.splitlines():
            if line.startswith("DROIDLAB_FILE "):
                _, name, expected_sha = line.split(" ", 2)
                chunks = []
            elif line.startswith("DROIDLAB_DATA "):
                chunks.append(line.split(" ", 1)[1])
            elif line == "DROIDLAB_END" and name is not None:
                raw = base64.b64decode("".join(chunks))
                assert hashlib.sha256(raw).hexdigest() == expected_sha
                files[name] = raw
                name = None
        return files

    def test_process_state_distinguishes_running_zombie_and_missing(self):
        self._set_proc_state(1001, "S", comm="qemu-system-x86 (1)")
        self._set_proc_state(1002, "Z", comm="qemu-system-x86")
        self.assertEqual(pj.inspect_process(1001, self.proc_root)["state"], "running")
        self.assertEqual(pj.inspect_process(1002, self.proc_root)["state"], "zombie")
        self.assertEqual(pj.inspect_process(1003, self.proc_root)["state"], "missing")
        self.assertEqual(pj.inspect_process(None, self.proc_root)["state"], "unknown")

    def test_zombie_emulator_fails_fast_and_captures_exit_status(self):
        self._set_proc_state(4242, "Z")
        self.emu_exit_file.write_text("139\n", encoding="utf-8")
        self.emu_log.write_bytes(b"HEAD_MARKER: startup\n" + (b"M" * 40000) + b"\nTAIL_MARKER: segfault")
        clock = FakeClock()
        stream = io.StringIO()

        def fail_adb(*_args):
            raise subprocess.CalledProcessError(1, "adb")

        status, report = pj.run_proof(
            self._config(),
            adb_device_fn=fail_adb,
            adb_global_fn=lambda *_a: b"List of devices attached\n\n",
            run_cmd=self._ok_cmd,
            sleep_fn=clock.sleep,
            monotonic_fn=clock.monotonic,
            stream=stream,
        )
        self.assertEqual(status, 1)
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["failure"]["category"], "emulator_process_crashed")
        self.assertEqual(report["emulator_process"]["state"], "zombie")
        self.assertEqual(report["emulator_process"]["exit_code"], 139)
        self.assertLess(report["duration_seconds"], 5.0)
        emu_txt = self.out_dir.joinpath("emulator.txt").read_bytes()
        self.assertLessEqual(len(emu_txt), pj.DEFAULT_EMULATOR_LOG_MAX_BYTES)
        self.assertIn(b"HEAD_MARKER: startup", emu_txt)
        self.assertIn(b"TAIL_MARKER: segfault", emu_txt)
        emitted = self._decode_stream(stream.getvalue())
        self.assertIn("report.json", emitted)
        self.assertIn("host_diagnostics.json", emitted)
        self.assertIn("emulator.txt", emitted)

    def test_missing_emulator_process_captures_exit_status(self):
        self.emu_exit_file.write_text("1\n", encoding="utf-8")
        self.emu_log.write_text("ERROR: x86_64 emulation requires KVM\n", encoding="utf-8")
        clock = FakeClock()
        stream = io.StringIO()

        status, report = pj.run_proof(
            self._config(emulator_pid=9999),
            adb_device_fn=lambda *_a: (_ for _ in ()).throw(subprocess.CalledProcessError(1, "adb")),
            adb_global_fn=lambda *_a: b"List of devices attached\n",
            run_cmd=self._ok_cmd,
            sleep_fn=clock.sleep,
            monotonic_fn=clock.monotonic,
            stream=stream,
        )
        self.assertEqual(status, 1)
        self.assertEqual(report["failure"]["category"], "emulator_process_crashed")
        self.assertEqual(report["emulator_process"]["state"], "missing")
        self.assertEqual(report["emulator_process"]["exit_code"], 1)

    def test_adb_offline_state_classified_as_adb_failure(self):
        self._set_proc_state(4242, "S")
        self.emu_log.write_text("emulator started\n", encoding="utf-8")
        clock = FakeClock()
        stream = io.StringIO()

        def dev_adb(*args):
            if args[:2] == ("shell", "getprop"):
                raise subprocess.CalledProcessError(1, "adb", output=b"error: device offline")
            raise subprocess.CalledProcessError(1, "adb")

        status, report = pj.run_proof(
            self._config(boot_timeout_seconds=10.0, poll_interval_seconds=2.0),
            adb_device_fn=dev_adb,
            adb_global_fn=lambda *_a: b"List of devices attached\nemulator-5554\toffline transport_id:1\n",
            run_cmd=self._ok_cmd,
            sleep_fn=clock.sleep,
            monotonic_fn=clock.monotonic,
            stream=stream,
        )
        self.assertEqual(status, 1)
        self.assertEqual(report["failure"]["category"], "adb_failure")
        self.assertEqual(report["adb_diagnostics"]["device_state"], "offline")
        self.assertEqual(report["emulator_process"]["state"], "running")

    def test_boot_completion_timeout_at_600s_classified_as_boot_timeout(self):
        self._set_proc_state(4242, "S")
        self.emu_log.write_text("emulator booting\n", encoding="utf-8")
        clock = FakeClock()
        stream = io.StringIO()

        def dev_adb(*args):
            if args == ("shell", "getprop", "sys.boot_completed"):
                return b"0\n"
            if args[:2] == ("shell", "getprop"):
                return b"running\n"
            if args[:1] == ("logcat",):
                return b"01-01 00:00:01.000 I/init: booting\n"
            return b""

        cfg = self._config()  # defaults to 600s
        self.assertEqual(cfg.boot_timeout_seconds, 600.0)
        status, report = pj.run_proof(
            cfg,
            adb_device_fn=dev_adb,
            adb_global_fn=lambda *_a: b"List of devices attached\nemulator-5554\tdevice product:sdk\n",
            run_cmd=self._ok_cmd,
            sleep_fn=clock.sleep,
            monotonic_fn=clock.monotonic,
            stream=stream,
        )
        self.assertEqual(status, 1)
        self.assertEqual(report["failure"]["category"], "boot_timeout")
        self.assertEqual(report["boot_timeout_seconds"], 600.0)
        self.assertEqual(report["adb_diagnostics"]["device_state"], "device")
        self.assertEqual(report["adb_diagnostics"]["boot_properties"]["sys.boot_completed"], "0")
        self.assertIn("logcat.txt", self._decode_stream(stream.getvalue()))

    def test_oversized_screenshot_and_ordering_do_not_block_reports(self):
        self.out_dir.mkdir(parents=True, exist_ok=True)
        oversized_png = make_fake_png(1080, 1920, extra_bytes=600000)
        self.out_dir.joinpath("before.png").write_bytes(oversized_png)
        self.out_dir.joinpath("after.xml").write_bytes(b"<xml>" + b"A" * 600000 + b"</xml>")
        self.out_dir.joinpath("emulator.txt").write_text("emu diag\n", encoding="utf-8")
        self.out_dir.joinpath("logcat.txt").write_text("logcat diag\n", encoding="utf-8")
        self.out_dir.joinpath("host_diagnostics.json").write_text('{"ok":true}', encoding="utf-8")
        self.out_dir.joinpath("report.json").write_text('{"status":"passed"}', encoding="utf-8")

        stream = io.StringIO()
        results = pj.emit_log_evidence(self.out_dir, max_bytes=500000, stream=stream)
        output = stream.getvalue()

        # PNG screenshots must never appear in workflow logs.
        self.assertNotIn("before.png", output)
        self.assertEqual([r["file"] for r in results], [
            "report.json", "host_diagnostics.json", "emulator.txt", "logcat.txt", "after.xml"
        ])
        self.assertEqual(results[-1]["status"], "skipped_oversized")
        self.assertIn("DROIDLAB_FILE_SKIPPED after.xml", output)
        decoded = self._decode_stream(output)
        self.assertEqual(set(decoded), {"report.json", "host_diagnostics.json", "emulator.txt", "logcat.txt"})

    def test_missing_diagnostic_files_and_individual_probe_failures_do_not_suppress_report(self):
        self._set_proc_state(4242, "S")
        # Remove optional files to simulate missing diagnostic inputs.
        self.emu_args_file.unlink()
        self.accel_file.unlink()
        self.accel_rc_file.unlink()
        self.emu_ver_file.unlink()
        self.emu_ver_rc_file.unlink()
        self.qemu_ldd_file.unlink()
        self.list_avds_file.unlink()
        self.kvm_file.unlink()
        clock = FakeClock()
        stream = io.StringIO()

        def failing_cmd(cmd, timeout=15.0):
            raise FileNotFoundError(cmd[0])

        def dev_adb(*args):
            if args[:1] == ("logcat",):
                raise subprocess.CalledProcessError(1, "adb")
            if args[:2] == ("shell", "getprop"):
                return b"0\n"
            return b""

        status, report = pj.run_proof(
            self._config(boot_timeout_seconds=4.0, poll_interval_seconds=2.0),
            adb_device_fn=dev_adb,
            adb_global_fn=lambda *_a: (_ for _ in ()).throw(OSError("adb binary missing")),
            run_cmd=failing_cmd,
            sleep_fn=clock.sleep,
            monotonic_fn=clock.monotonic,
            stream=stream,
        )
        self.assertEqual(status, 1)
        self.assertIn("emulator_log", report["diagnostic_errors"])
        self.assertIn("logcat", report["diagnostic_errors"])
        host_diag = json.loads(self.out_dir.joinpath("host_diagnostics.json").read_text(encoding="utf-8"))
        self.assertIn("emulator_version", host_diag["errors"])
        self.assertIn("accel_check", host_diag["errors"])
        self.assertFalse(host_diag["kvm"]["exists"])
        # Even when individual probes and logcat fail, report.json & host_diagnostics.json are emitted.
        decoded = self._decode_stream(stream.getvalue())
        self.assertIn("report.json", decoded)
        self.assertIn("host_diagnostics.json", decoded)

    def test_successful_boot_and_journey_omits_base64_screenshots_from_logs(self):
        self._set_proc_state(4242, "S")
        self.emu_log.write_text("boot ok\n", encoding="utf-8")
        clock = FakeClock()
        stream = io.StringIO()
        state = {"screen": 0}
        before_png = make_fake_png(720, 1280, extra_bytes=600000)
        after_png = make_fake_png(720, 1280, extra_bytes=600000)

        def dev_adb(*args):
            if args == ("shell", "getprop", "sys.boot_completed"):
                return b"1\n"
            if args[:2] == ("shell", "getprop"):
                return b"stopped\n"
            if args == ("install", "/tmp/proof/app.apk"):
                return b"Performing Streamed Install\nSuccess\n"
            if args[:3] == ("shell", "cmd", "package"):
                return b"org.droidlab.journey/.Main\n"
            if args[:3] == ("shell", "am", "start"):
                return b"Status: ok\n"
            if args[:2] == ("shell", "pidof"):
                return b"5150\n"
            if args[:2] == ("shell", "uiautomator"):
                return b""
            if args == ("exec-out", "cat", "/sdcard/window.xml"):
                if state["screen"] == 0:
                    return make_ui_xml("DroidLab welcome", content_descs=("Name",), button_texts=("CONTINUE",))
                if state["screen"] == 1:
                    return make_ui_xml("Hello Ada", button_texts=("CONFIRM",))
                return make_ui_xml("Journey complete")
            if args[:2] == ("shell", "dumpsys"):
                if args[2] == "input_method":
                    return b"mInputShown=false\n"
                return b"mCurrentFocus=Window{1 u0 org.droidlab.journey/org.droidlab.journey.Main}\n"
            if args[:3] == ("shell", "input", "tap"):
                # Tapping Name (y=70) keeps screen 0; tapping Continue/Confirm (y=20) advances screen.
                if int(args[4]) == 20:
                    state["screen"] += 1
                return b""
            if args == ("exec-out", "screencap", "-p"):
                return before_png if state["screen"] == 0 else after_png
            if args[:1] == ("logcat",):
                return b"01-01 00:01:00.000 I/ActivityTaskManager: Displayed org.droidlab.journey/.Main\n"
            return b""

        status, report = pj.run_proof(
            self._config(),
            adb_device_fn=dev_adb,
            adb_global_fn=lambda *_a: b"List of devices attached\nemulator-5554\tdevice\n",
            run_cmd=self._ok_cmd,
            sleep_fn=clock.sleep,
            monotonic_fn=clock.monotonic,
            stream=stream,
        )
        self.assertEqual(status, 0)
        self.assertEqual(report["status"], "passed")
        self.assertEqual([e["assertion"] for e in report["events"]], ["DroidLab welcome", "Hello Ada", "Journey complete"])
        self.assertTrue(report["screenshots"]["before.png"]["omitted_from_log"])
        self.assertEqual(report["screenshots"]["before.png"]["width"], 720)
        self.assertEqual(report["screenshots"]["after.png"]["height"], 1280)
        self.assertEqual(
            report["screenshots"]["before.png"]["sha256"],
            hashlib.sha256(before_png).hexdigest(),
        )
        raw_log = stream.getvalue()
        self.assertNotIn("before.png", raw_log)
        self.assertNotIn("after.png", raw_log)
        decoded = self._decode_stream(raw_log)
        self.assertIn("report.json", decoded)
        self.assertIn("before.xml", decoded)
        self.assertIn("after.xml", decoded)
        # Verify priority ordering: report.json appears before emulator.txt and before.xml
        self.assertLess(raw_log.index("DROIDLAB_FILE report.json"), raw_log.index("DROIDLAB_FILE emulator.txt"))
        self.assertLess(raw_log.index("DROIDLAB_FILE emulator.txt"), raw_log.index("DROIDLAB_FILE before.xml"))

    def test_application_failure_classified_distinctly(self):
        self._set_proc_state(4242, "S")
        self.emu_log.write_text("boot ok\n", encoding="utf-8")
        clock = FakeClock()

        def dev_adb(*args):
            if args == ("shell", "getprop", "sys.boot_completed"):
                return b"1\n"
            if args[:2] == ("shell", "getprop"):
                return b"1\n"
            if args == ("install", "/tmp/proof/app.apk"):
                return b"Failure [INSTALL_FAILED_INVALID_APK]\n"
            return b""

        status, report = pj.run_proof(
            self._config(),
            adb_device_fn=dev_adb,
            adb_global_fn=lambda *_a: b"List of devices attached\nemulator-5554\tdevice\n",
            run_cmd=self._ok_cmd,
            sleep_fn=clock.sleep,
            monotonic_fn=clock.monotonic,
            stream=io.StringIO(),
        )
        self.assertEqual(status, 1)
        self.assertEqual(report["failure"]["category"], "application_failure")

    def test_preflight_passes_when_all_readiness_checks_succeed(self):
        stream = io.StringIO()
        status, result = pj.run_preflight_mode(
            self._config(),
            adb_global_fn=lambda *_a: b"List of devices attached\n",
            run_cmd=self._ok_cmd,
            which_fn=lambda name: f"/usr/bin/{name}",
            stream=stream,
        )
        self.assertEqual(status, 0)
        self.assertTrue(result["passed"])
        self.assertEqual(result["failed_checks"], [])
        self.assertTrue(self.preflight_file.is_file())
        host_diag = json.loads(self.out_dir.joinpath("host_diagnostics.json").read_text(encoding="utf-8"))
        self.assertEqual(host_diag["android_env"]["ANDROID_AVD_HOME"], str(self.avd_home))

    def test_preflight_catches_missing_shared_library_and_avd_mismatch(self):
        self.qemu_ldd_file.write_text("\tlibpulse.so.0 => not found\n", encoding="utf-8")
        self.emu_ver_rc_file.write_text("127\n", encoding="utf-8")
        self.list_avds_file.write_text("", encoding="utf-8")
        (self.avd_home / "proof.ini").unlink()
        stream = io.StringIO()

        status, report = pj.run_preflight_mode(
            self._config(),
            adb_global_fn=lambda *_a: b"List of devices attached\n",
            run_cmd=self._ok_cmd,
            which_fn=lambda name: f"/usr/bin/{name}",
            stream=stream,
        )
        self.assertEqual(status, 1)
        self.assertEqual(report["failure"]["category"], "preflight_failed")
        self.assertIn("native_libraries", report["preflight"]["failed_checks"])
        self.assertIn("avd_visibility", report["preflight"]["failed_checks"])
        decoded = self._decode_stream(stream.getvalue())
        self.assertIn("report.json", decoded)
        self.assertIn("preflight.json", decoded)
        self.assertIn("host_diagnostics.json", decoded)

    def test_preflight_catches_sdk_kvm_resources_and_adb_failures(self):
        (self.proc_root / "meminfo").write_text("MemTotal: 1024000 kB\nMemAvailable: 512000 kB\n", encoding="utf-8")
        self.kvm_file.unlink()
        (self.sdk / "platforms" / "android-35" / "android.jar").unlink()
        stream = io.StringIO()

        status, report = pj.run_preflight_mode(
            self._config(),
            adb_global_fn=lambda *_a: (_ for _ in ()).throw(OSError("adb failed")),
            run_cmd=self._ok_cmd,
            which_fn=lambda _name: None,
            stream=stream,
        )
        self.assertEqual(status, 1)
        failed = set(report["preflight"]["failed_checks"])
        self.assertEqual(failed, {"sdk_paths", "kvm", "resources", "adb_server"})

    def test_cloud_proof_shell_script_syntax_and_guardrails(self):
        root = Path(__file__).resolve().parents[1]
        shell_path = root / "tools" / "cloud_proof.sh"
        subprocess.run(["bash", "-n", str(shell_path)], check=True)
        text = shell_path.read_text(encoding="utf-8")
        self.assertIn('export ANDROID_AVD_HOME="/tmp/proof/avd"', text)
        self.assertIn("libpulse0", text)
        self.assertIn("ldd", text)
        self.assertIn("-list-avds", text)
        self.assertIn("--preflight-only", text)
        self.assertIn("proof.ini", text)
        self.assertIn("proof.avd", text)
        self.assertIn("DROIDLAB_BOOT_TIMEOUT_SECONDS=600", text)
        self.assertIn("DROIDLAB_ALLOW_FIXTURE_SCREENSHOT_LOG=1", text)
        self.assertIn("-verbose", text)
        self.assertIn("emulator.exit", text)
        self.assertIn("emulator-args.txt", text)
        self.assertIn("accel-check.txt", text)
        self.assertIn("trap cleanup EXIT", text)

    def test_authorized_fixture_screenshot_transport_and_200kib_limit(self):
        self._set_proc_state(4242, "S")
        self.emu_log.write_text("boot ok\n", encoding="utf-8")
        clock = FakeClock()
        stream = io.StringIO()
        state = {"screen": 0}
        before_png = make_fake_png(320, 640)  # small valid PNG < 200 KiB
        after_png = make_fake_png(320, 640, extra_bytes=210000)  # oversized > 200 KiB
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.out_dir.joinpath("extra.png").write_bytes(make_fake_png(8, 8))  # never allowlisted

        def dev_adb(*args):
            if args == ("shell", "getprop", "sys.boot_completed"):
                return b"1\n"
            if args[:2] == ("shell", "getprop"):
                return b"stopped\n"
            if args == ("install", "/tmp/proof/app.apk"):
                return b"Success\n"
            if args[:3] == ("shell", "cmd", "package"):
                return b"org.droidlab.journey/.Main\n"
            if args[:3] == ("shell", "am", "start"):
                return b"Status: ok\n"
            if args[:2] == ("shell", "pidof"):
                return b"5150\n"
            if args[:2] == ("shell", "dumpsys"):
                if args[2] == "input_method":
                    return b"mInputShown=true\n"
                return b"mCurrentFocus=Window{1 u0 org.droidlab.journey/org.droidlab.journey.Main}\n"
            if args[:2] == ("shell", "uiautomator"):
                return b""
            if args == ("exec-out", "cat", "/sdcard/window.xml"):
                if state["screen"] == 0:
                    return make_ui_xml("DroidLab welcome", content_descs=("Name",), button_texts=("CONTINUE",))
                if state["screen"] == 1:
                    return make_ui_xml("Hello Ada", button_texts=("CONFIRM",))
                return make_ui_xml("Journey complete")
            if args[:3] == ("shell", "input", "tap"):
                if int(args[4]) == 20:
                    state["screen"] += 1
                return b""
            if args == ("exec-out", "screencap", "-p"):
                return before_png if state["screen"] == 0 else after_png
            if args[:1] == ("logcat",):
                return b"logcat\n"
            return b""

        status, report = pj.run_proof(
            self._config(allow_screenshot_transport=True),
            adb_device_fn=dev_adb,
            adb_global_fn=lambda *_a: b"List of devices attached\nemulator-5554\tdevice\n",
            run_cmd=self._ok_cmd,
            sleep_fn=clock.sleep,
            monotonic_fn=clock.monotonic,
            stream=stream,
        )
        self.assertEqual(status, 0)
        self.assertEqual(report["keyboard"]["action"], "dismissed_with_back")
        self.assertTrue(report["screenshot_comparison"]["hashes_differ"])
        raw_log = stream.getvalue()
        self.assertNotIn("extra.png", raw_log)
        self.assertIn("DROIDLAB_FILE_SKIPPED after.png", raw_log)
        self.assertLess(raw_log.index("DROIDLAB_FILE report.json"), raw_log.index("DROIDLAB_FILE before.png"))

        extracted_dir = self.root / "extracted"
        extracted = pj.extract_and_validate_log_evidence(raw_log, extracted_dir)
        self.assertIn("before.png", extracted["files"])
        self.assertNotIn("after.png", extracted["files"])
        self.assertEqual(extracted["files"]["before.png"]["png"]["width"], 320)
        self.assertEqual(extracted_dir.joinpath("before.png").read_bytes(), before_png)

    def test_extract_and_validate_detects_sha256_mismatch_and_compares_before_after(self):
        self.out_dir.mkdir(parents=True, exist_ok=True)
        b_png = make_fake_png(16, 16)
        a_png = make_fake_png(16, 16)
        # Change pixel fill inside a_png by building a different valid PNG
        import zlib as _z
        def _diff_png():
            def c(t, d):
                return struct.pack(">I", len(d)) + t + d + struct.pack(">I", _z.crc32(t + d) & 0xFFFFFFFF)
            ihdr = struct.pack(">IIBBBBB", 16, 16, 8, 2, 0, 0, 0)
            row = b"\x00" + (b"\x99" * (16 * 3))
            return pj.PNG_SIGNATURE + c(b"IHDR", ihdr) + c(b"IDAT", _z.compress(row * 16)) + c(b"IEND", b"")

        a_png = _diff_png()
        self.out_dir.joinpath("before.png").write_bytes(b_png)
        self.out_dir.joinpath("after.png").write_bytes(a_png)
        stream = io.StringIO()
        pj.emit_log_evidence(self.out_dir, allow_screenshots=True, stream=stream)
        log_text = stream.getvalue()

        res = pj.extract_and_validate_log_evidence(log_text, self.root / "out_valid")
        self.assertTrue(res["screenshot_comparison"]["hashes_differ"])
        self.assertTrue(res["screenshot_comparison"]["dimensions_match"])

        tampered = log_text.replace("DROIDLAB_DATA ", "DROIDLAB_DATA AAAA", 1)
        with self.assertRaises(Exception):
            pj.extract_and_validate_log_evidence(tampered, self.root / "out_bad")

    def test_foreground_failure_after_keyboard_dismissal_is_caught(self):
        self._set_proc_state(4242, "S")
        self.emu_log.write_text("boot ok\n", encoding="utf-8")
        clock = FakeClock()

        def dev_adb(*args):
            if args == ("shell", "getprop", "sys.boot_completed"):
                return b"1\n"
            if args[:2] == ("shell", "getprop"):
                return b"stopped\n"
            if args == ("install", "/tmp/proof/app.apk"):
                return b"Success\n"
            if args[:3] == ("shell", "cmd", "package"):
                return b"org.droidlab.journey/.Main\n"
            if args[:3] == ("shell", "am", "start"):
                return b"Status: ok\n"
            if args[:2] == ("shell", "pidof"):
                return b"5150\n"
            if args[:2] == ("shell", "uiautomator"):
                return b""
            if args == ("exec-out", "cat", "/sdcard/window.xml"):
                return make_ui_xml("DroidLab welcome", content_descs=("Name",), button_texts=("CONTINUE",))
            if args == ("exec-out", "screencap", "-p"):
                return make_fake_png(16, 16)
            if args[:2] == ("shell", "dumpsys"):
                if args[2] == "input_method":
                    return b"mInputShown=false\n"
                return b"mCurrentFocus=Window{1 u0 com.android.launcher3/.Launcher}\n"
            return b""

        status, report = pj.run_proof(
            self._config(),
            adb_device_fn=dev_adb,
            adb_global_fn=lambda *_a: b"List of devices attached\nemulator-5554\tdevice\n",
            run_cmd=self._ok_cmd,
            sleep_fn=clock.sleep,
            monotonic_fn=clock.monotonic,
            stream=io.StringIO(),
        )
        self.assertEqual(status, 1)
        self.assertEqual(report["failure"]["category"], "application_failure")
        self.assertIn("foreground", report["failure"]["message"].lower())
