"""Read a bounded subset of Android Gradle source declarations on Linux."""
import json
import os
from pathlib import Path
import re
import stat
import tomllib
from xml.etree import ElementTree as ET

from .errors import LabError


class _Source:
    """Anchor every lookup to an opened directory. Refuse all symlink hops."""

    def __init__(self, fd):
        self.fd = fd
        self.remaining = 4 * 1024 * 1024

    def read(self, path):
        parts = Path(path).parts
        fd = os.dup(self.fd)
        try:
            for index, part in enumerate(parts):
                flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                if index < len(parts) - 1:
                    flags |= os.O_DIRECTORY
                next_fd = os.open(part, flags, dir_fd=fd)
                os.close(fd)
                fd = next_fd
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise LabError("unsafe_source", f"Expected regular file at {path}")
            limit = min(self.remaining, 256 * 1024)
            with os.fdopen(os.dup(fd), 'rb') as stream:
                data = stream.read(limit + 1)
            if len(data) > limit:
                raise LabError("inspection_limit", f"Read limit exceeded at {path}")
            self.remaining -= len(data)
            return data.decode("utf-8-sig")
        except FileNotFoundError:
            return None
        except UnicodeError as exc:
            raise LabError("invalid_source", f"Expected UTF-8 at {path}") from exc
        finally:
            os.close(fd)

    def script(self, base):
        found = []
        for extension in (".gradle", ".gradle.kts"):
            path = base + extension
            content = self.read(path)
            if content is not None:
                found.append((path, content))
        if len(found) > 1:
            raise LabError("ambiguous_project", f"Multiple scripts for {base}")
        return found[0] if found else (None, None)


# Tokenize strings and comments before identifying blocks or statements.
_TOKEN = re.compile(r"""//[^\n]*|/\*[\s\S]*?\*/|'(?:\\.|[^'\\\n])*'|"(?:\\.|[^"\\\n])*"|[\w.$:-]+|[^\S\n]+|.""", re.S)


def _statements(source):
    if any(marker in source for marker in ('"""', "'''", '$/')):
        raise LabError("unsupported_metadata", "Unsupported multiline Gradle string")
    blocks, words, rows = [], [], []
    for match in _TOKEN.finditer(source):
        token = match[0]
        if token.startswith(("//", "/*")) or token.isspace() and token != "\n":
            continue
        if token in ("{", "}", "\n", ";"):
            if words:
                rows.append((tuple(blocks), words))
            if token == "{":
                blocks.append(words[0] if len(words) == 1 else "?")
                if len(blocks) > 48:
                    raise LabError("inspection_limit", "Gradle block depth exceeded")
            if token == "}":
                if not blocks:
                    raise LabError("invalid_source", "Unbalanced Gradle block")
                blocks.pop()
            words = []
        else:
            words.append(token)
    if blocks:
        raise LabError("invalid_source", "Unbalanced Gradle block")
    if words:
        rows.append(((), words))
    joined = []
    for scope, words in rows:
        if joined and joined[-1][0] == scope and (words[0].startswith(".") or words[0] == "+"):
            joined[-1][1].extend(words)
        else:
            joined.append((scope, words))
    return joined


def _args(words):
    if words[:1] == ["="]:
        words = words[1:]
    if words[:1] == ["("] and words[-1:] == [")"]:
        words = words[1:-1]
    return words


def _literal(word):
    if len(word) >= 2 and word[0] in "\"'" and word[-1] == word[0]:
        return word[1:-1]
    return None


def _fact(value, evidence):
    return {"value": value, "evidence": evidence}


def _field(rows, block, names, path, numeric=False, modifiers=()):
    found = []
    modified = False
    for scope, words in rows:
        if words[0] in modifiers or words[0] in names and scope != block:
            modified = True
        if scope == block and words[0] in names:
            args = _args(words[1:])
            value = None
            if len(args) == 1:
                if numeric and re.fullmatch(r"[0-9]{1,3}", args[0]):
                    value = int(args[0])
                elif not numeric:
                    name = _literal(args[0]) or ""
                    if re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+", name, re.ASCII):
                        value = name
            found.append(value)
    return _fact(found[0] if len(found) == 1 and not modified else None,
                 path if found or modified else None)


def _launcher(xml, path, namespace):
    if xml is None:
        return _fact(None, None)
    if "<!DOCTYPE" in xml or "<!ENTITY" in xml:
        raise LabError("invalid_manifest", f"XML declarations forbidden at {path}")
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise LabError("invalid_manifest", f"Malformed XML at {path}") from exc
    attr = "{http://schemas.android.com/apk/res/android}"
    names = []
    for component in root.findall("./application/*"):
        if component.tag not in ("activity", "activity-alias"):
            continue
        for intent in component.findall("intent-filter"):
            actions = {e.get(attr + "name") for e in intent.findall("action")}
            categories = {e.get(attr + "name") for e in intent.findall("category")}
            if "android.intent.action.MAIN" in actions and "android.intent.category.LAUNCHER" in categories:
                name = component.get(attr + "name", "")
                if not re.fullmatch(r"\.?[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*", name, re.ASCII):
                    name = None
                elif name.startswith(".") or "." not in name:
                    name = namespace + "." + name.lstrip(".") if namespace else None
                names.append(name)
                break
    return _fact(names[0] if len(names) == 1 else None, path)


def _modules(settings):
    modules = [":"]
    for scope, words in _statements(settings or ""):
        if words[0] in ("include", "includeFlat") or "projectDir" in " ".join(words):
            args = _args(words[1:])
            if (scope or words[0] != "include" or not args or len(args) % 2 == 0
                    or any(token != "," for token in args[1::2])):
                raise LabError("unsupported_metadata", "Dynamic Gradle project layout")
            for token in args[::2]:
                name = _literal(token) or ""
                if not re.fullmatch(r":?[\w-]+(?::[\w-]+){0,15}", name, re.ASCII):
                    raise LabError("unsupported_metadata", "Dynamic Gradle module name")
                modules.append(":" + name.lstrip(":"))
                if len(modules) > 64:
                    raise LabError("inspection_limit", "Gradle module count exceeded")
    return dict.fromkeys(modules)


def _plugin_catalog(src):
    content = src.read("gradle/libs.versions.toml")
    try:
        entries = tomllib.loads(content or "").get("plugins", {})
    except (ValueError, RecursionError) as exc:
        raise LabError("invalid_source", "Malformed Gradle version catalog") from exc
    if not isinstance(entries, dict):
        raise LabError("invalid_source", "Expected a plugins table in version catalog")
    aliases = {}
    for name, entry in entries.items():
        accessor = "libs.plugins." + re.sub(r"[-_]", ".", name)
        if accessor in aliases:
            raise LabError("unsupported_metadata", "Ambiguous version catalog plugin accessor")
        plugin = entry.get("id") if isinstance(entry, dict) else entry
        aliases[accessor] = plugin.split(":", 1)[0] if isinstance(plugin, str) else None
    return aliases


def _plugin_ids(rows, aliases):
    for scope, words in rows:
        if words[-2:] == ["apply", "false"] or words[-4:] == ["apply", "(", "false", ")"]:
            continue
        if not scope and words[:2] == ["apply", "plugin:"] and len(words) == 3:
            yield _literal(words[2])
        if scope != ("plugins",):
            continue
        if words[0] == "id" and len(words) > 1:
            args = words[1:]
            if args[:1] == ["("] and len(args) >= 3 and args[2] == ")":
                args = args[1:]
            yield _literal(args[0])
        if words[0] == "alias":
            args = _args(words[1:])
            if len(args) == 1:
                yield aliases.get(args[0])


def _inspect(src):
    for marker in ("project.godot", "capacitor.config.ts", "capacitor.config.json",
                   "ProjectSettings/ProjectVersion.txt"):
        if src.read(marker) is not None:
            raise LabError("unsupported_framework", f"Framework marker at {marker}")
    if re.search(r"(?m)^\s*flutter\s*:", src.read("pubspec.yaml") or ""):
        raise LabError("unsupported_framework", "Flutter project")
    package = src.read("package.json")
    if package is not None:
        try:
            data = json.loads(package)
        except (ValueError, RecursionError) as exc:
            raise LabError("invalid_source", "Malformed package.json") from exc
        if not isinstance(data, dict):
            raise LabError("invalid_source", "Expected object in package.json")
        for field in ("dependencies", "devDependencies"):
            deps = data.get(field, {})
            if isinstance(deps, dict) and deps.keys() & {"react-native", "expo", "@capacitor/core"}:
                raise LabError("unsupported_framework", "Unsupported JavaScript framework")

    _, settings = src.script("settings")
    aliases = _plugin_catalog(src)
    apps = []
    for module in _modules(settings):
        prefix = module.strip(":").replace(":", "/")
        prefix = prefix + "/" if prefix else ""
        script, content = src.script(prefix + "build")
        if content is None:
            continue
        rows = _statements(content)
        ids = set(_plugin_ids(rows, aliases))
        if ids & {"dev.flutter.flutter-gradle-plugin", "com.facebook.react"}:
            raise LabError("unsupported_framework", f"Framework plugin in {script}")
        if "com.android.application" not in ids:
            continue
        android = ("android",)
        default = android + ("defaultConfig",)
        namespace = _field(rows, android, {"namespace"}, script)
        manifest = prefix + "src/main/AndroidManifest.xml"
        apps.append(dict(module=module, build_script=script, namespace=namespace,
                         package=_field(rows, default, {"applicationId"}, script,
                                        modifiers={"applicationIdSuffix"}),
                         compile_sdk=_field(rows, android, {"compileSdk", "compileSdkVersion"}, script, True),
                         min_sdk=_field(rows, default, {"minSdk", "minSdkVersion"}, script, True),
                         target_sdk=_field(rows, default, {"targetSdk", "targetSdkVersion"}, script, True),
                         launch_activity=_launcher(src.read(manifest), manifest, namespace["value"])))
    if not apps:
        raise LabError("unsupported_project", "No statically identifiable native application module")
    return {"schema_version": 1, "framework": "native", "modules": apps}


def inspect_native(root: Path) -> dict:
    """Inspect the selected project without invoking its wrapper, tools, or code."""
    try:
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            return _inspect(_Source(fd))
        finally:
            os.close(fd)
    except OSError as exc:
        raise LabError("unsafe_source", f"Cannot open project input safely (errno {exc.errno})") from exc
