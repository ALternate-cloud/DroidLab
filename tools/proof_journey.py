"""Single bounded device trial. Evidence is real device output."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time
import xml.etree.ElementTree as ET

start = time.monotonic()
events = []
report = dict(schema_version=1, execution_id=os.environ["GITHUB_RUN_ID"],
              project_id="standalone-journey-fixture", source_revision=os.environ["GITHUB_SHA"],
              backend="github-actions", device=dict(serial="emulator-5554", api=35),
              events=events, status="running", limitations=["Automated CI only"])
out = Path("evidence")


def adb(*args):
    return subprocess.check_output(["adb", "-s", "emulator-5554", *args], timeout=30)


def hierarchy():
    adb("shell", "uiautomator", "dump", "/sdcard/window.xml")
    return adb("exec-out", "cat", "/sdcard/window.xml")


def tap(text):
    root = ET.fromstring(hierarchy())
    node = next(n for n in root.iter("node") if text in (n.get("text"), n.get("content-desc")))
    x1, y1, x2, y2 = map(int, re.findall(r"\d+", node.get("bounds")))
    adb("shell", "input", "tap", str((x1+x2)//2), str((y1+y2)//2))


def assertion(text):
    deadline = time.monotonic()+20
    while time.monotonic() < deadline:
        xml = hierarchy()
        if any(n.get("text") == text for n in ET.fromstring(xml).iter("node")):
            events.append(dict(assertion=text, passed=True))
            return xml
        time.sleep(1)
    raise RuntimeError("UI assertion failed: "+text)


try:
    deadline = time.monotonic()+300
    while time.monotonic() < deadline:
        try:
            if adb("shell", "getprop", "sys.boot_completed").strip() == b"1":
                break
        except subprocess.SubprocessError:
            pass
        time.sleep(2)
    else:
        raise RuntimeError("Emulator boot timeout")
    adb("shell", "input", "keyevent", "82")
    report["install"] = adb("install", "/tmp/proof/app.apk").decode()
    activity = adb("shell", "cmd", "package", "resolve-activity", "--brief",
                   "org.droidlab.journey").decode().strip().splitlines()[-1]
    report["launch"] = adb("shell", "am", "start", "-W", "-n", activity).decode()
    report["pid"] = adb("shell", "pidof", "org.droidlab.journey").decode().strip()
    if not report["pid"]:
        raise RuntimeError("App process absent")
    out.joinpath("before.xml").write_bytes(assertion("DroidLab welcome"))
    out.joinpath("before.png").write_bytes(adb("exec-out", "screencap", "-p"))
    tap("Name")
    adb("shell", "input", "text", "Ada")
    adb("shell", "input", "keyevent", "4")
    tap("Continue")
    assertion("Hello Ada")
    tap("Confirm")
    out.joinpath("after.xml").write_bytes(assertion("Journey complete"))
    out.joinpath("after.png").write_bytes(adb("exec-out", "screencap", "-p"))
    report["status"] = "passed"
finally:
    report["duration_seconds"] = time.monotonic()-start
    try:
        out.joinpath("logcat.txt").write_bytes(adb("logcat", "-d", "-t", "150")[:65536])
    except subprocess.SubprocessError:
        pass
    out.joinpath("report.json").write_text(json.dumps(report))
    for path in sorted(out.iterdir()):
        raw = path.read_bytes()
        if len(raw) > 500000:
            raise RuntimeError("Evidence exceeds log transport limit")
        encoded = base64.b64encode(raw).decode()
        print("DROIDLAB_FILE", path.name, hashlib.sha256(raw).hexdigest(), flush=True)
        for offset in range(0,len(encoded),3000):
            print("DROIDLAB_DATA", encoded[offset:offset+3000], flush=True)
        print("DROIDLAB_END", flush=True)
