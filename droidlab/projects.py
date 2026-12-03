"""Import sources without running their build logic."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
from typing import Protocol

from .errors import LabError
from .store import save


class FrameworkAdapter(Protocol):
    def __call__(self, source: Path, /) -> dict: ...


def config(root):
    path = root / "droidlab.json"
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    except FileNotFoundError:
        return {"schema_version": 1}
    except OSError as exc:
        raise LabError("invalid_config", "Cannot safely open project configuration.") from exc
    try:
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError("Expected a regular project configuration file")
            content = stream.read(65537)
            if len(content) > 65536:
                raise ValueError("Project configuration exceeds 64 KiB")
            value = json.loads(content.decode("utf8"))
        if not isinstance(value, dict) or type(value.get("schema_version")) is not int or value["schema_version"] != 1:
            raise ValueError("Expected schema_version 1")
        if set(value) - {"schema_version", "name", "variant"}:
            raise ValueError("Unknown project configuration field")
        for key in value.keys() - {"schema_version"}:
            if not isinstance(value[key], str) or not value[key].strip():
                raise ValueError(f"Expected nonempty string for {key}")
        return value
    except (ValueError, RecursionError) as exc:
        raise LabError("invalid_config", str(exc)) from exc


@contextmanager
def checkout(url, revision):
    if not re.fullmatch(r"https://github\.com/[\w.-]+/[\w.-]+", url, re.ASCII) or any(
        part in {".", ".."} for part in url.split("/")[-2:]
    ):
        raise LabError("invalid_source", "Use an HTTPS github.com owner/repository URL.")
    if not revision or not re.fullmatch("[a-fA-F0-9]{40}", revision):
        raise LabError("invalid_revision", "GitHub import requires --revision FULL_COMMIT_SHA.")
    git = shutil.which("git")
    if not git:
        raise LabError("missing_prerequisite", "GitHub imports require git.")
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        env = dict(PATH=os.defpath, HOME=temp, GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0")
        for args in (["init", "--template="], ["fetch", "--no-tags", "--depth=1", url, revision],
                     ["checkout", "--detach", revision]):
            result = subprocess.run([git, "-c", "core.hooksPath=/dev/null", *args], cwd=root,
                                    env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90)
            if result.returncode:
                raise LabError("checkout_failed", "GitHub checkout failed. Check network, public access and revision.")
        yield root


def import_project(con, source, revision=None):
    from .android import inspect_apk
    from .native import inspect_native
    native: FrameworkAdapter = inspect_native
    apk: FrameworkAdapter = inspect_apk
    if "://" in source:
        with checkout(source, revision) as root:
            url = source.removesuffix(".git").lower()
            commit = revision.lower()
            return save(con, f"git:{url}@{commit}", dict(kind="github", location=url, revision=commit),
                        "native", native(root), config(root))
    if revision:
        raise LabError("invalid_revision", "--revision applies only to GitHub imports.")
    path = Path(source).expanduser().resolve()
    if not path.exists():
        raise LabError("missing_source", f"Missing source: {path}")
    if path.is_dir():
        settings = config(path)
        return save(con, f"path:{path}", dict(kind="directory", location=str(path)),
                    "native", native(path), settings)
    if path.suffix.lower() != ".apk" or not path.is_file():
        raise LabError("unsupported_source", "Expected a source directory or regular .apk file.")
    metadata = apk(path)
    digest = metadata["sha256"]
    return save(con, f"apk:{digest}", dict(kind="apk", location=str(path), sha256=digest),
                "apk", metadata, {"schema_version": 1})
