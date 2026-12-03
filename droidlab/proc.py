"""Bounded subprocess execution enforcing output byte limits while streaming."""
import os
from pathlib import Path
import selectors
import subprocess
import time

from .errors import LabError


def run_bounded_command(
    cmd: list[str],
    *,
    timeout: float = 30.0,
    max_bytes: int = 2 * 1024 * 1024,
    cwd: Path | None = None,
) -> tuple[int, str, str, bool]:
    """Execute cmd while bounding combined stdout+stderr bytes during streaming reads."""
    deadline = time.monotonic() + max(0.1, float(timeout))
    stdout_buf = bytearray()
    stderr_buf = bytearray()
    total_bytes = 0
    truncated = False

    try:
        proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except OSError as exc:
        raise LabError("unavailable_backend", f"Failed to execute {cmd[0]}: {exc}") from exc

    assert proc.stdout is not None and proc.stderr is not None
    with proc, proc.stdout, proc.stderr, selectors.DefaultSelector() as sel:
        sel.register(proc.stdout, selectors.EVENT_READ, data="stdout")
        sel.register(proc.stderr, selectors.EVENT_READ, data="stderr")
        try:
            while sel.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise LabError("timed_out", f"Command timed out after {timeout}s: {cmd[0]}")
                events = sel.select(timeout=remaining)
                if not events:
                    raise LabError("timed_out", f"Command timed out after {timeout}s: {cmd[0]}")
                for key, _ in events:
                    chunk = os.read(key.fd, 65536)
                    if not chunk:
                        sel.unregister(key.fileobj)
                        continue
                    remaining_budget = max_bytes - total_bytes
                    if remaining_budget <= 0:
                        truncated = True
                        proc.kill()
                        break
                    if len(chunk) > remaining_budget:
                        chunk = chunk[:remaining_budget]
                        truncated = True
                    total_bytes += len(chunk)
                    if key.data == "stdout":
                        stdout_buf.extend(chunk)
                    else:
                        stderr_buf.extend(chunk)
                    if truncated:
                        proc.kill()
                        break
                if truncated:
                    break
            rc = proc.wait(timeout=max(0.1, deadline - time.monotonic()))
        except subprocess.TimeoutExpired as exc:
            proc.kill()
            raise LabError("timed_out", f"Command timed out after {timeout}s: {cmd[0]}") from exc
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()

    return (
        rc,
        stdout_buf.decode("utf-8", errors="replace"),
        stderr_buf.decode("utf-8", errors="replace"),
        truncated,
    )
