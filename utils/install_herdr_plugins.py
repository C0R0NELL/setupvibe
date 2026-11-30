#!/usr/bin/env python3
"""Install compatible Herdr plugins and add the Plugin Manager shortcut."""

import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib


# source, plugin id, minimum Herdr version, runtime requirements, platforms, ref
PLUGINS = (
    ("speardragon/herdr-plugin-manager", "ray.plugin-manager", (0, 7, 4), (), ("linux", "darwin"), None),
    ("C0R0NELL/herdr-account-hub", "c0r0nell.account-hub", (0, 8, 0), ("python3",), ("linux", "darwin"), None),
    ("cloudmanic/herdr-plus", "cloudmanic.herdr-plus", (0, 7, 0), (), ("linux", "darwin"), None),
    ("jwkicklighter/herdr-prompt-library", "herdr.prompt-library", (0, 7, 5), ("go",), ("linux", "darwin"), None),
    ("devswha/ovis", "devswha.ovis", (0, 9, 0), ("bun", "node"), ("linux", "darwin"), None),
    ("nelsonPires5/herdr-board", "herdr-board", (0, 9, 0), ("cargo", "rustc"), ("linux", "darwin"), "v0.19.0"),
    ("C0R0NELL/herdr-agents-sidebar", "c0r0nell.agents-sidebar", (0, 9, 3), ("python3", "curses"), ("linux",), None),
    ("eugenioenko/ttt/herdr-plugin", "ttt.editor", (0, 8, 2), (), ("linux", "darwin"), None),
)
MINIMUM_RUNTIME = {"go": (1, 25, 0), "bun": (1, 4, 0), "node": (18, 0, 0), "python3": (3, 11, 0)}
MANAGER_ACTION = "ray.plugin-manager.open"


def version(text):
    match = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", text)
    if not match:
        raise ValueError("Unrecognized command version")
    return tuple(int(part or 0) for part in match.groups())


def run(args, env, *, capture=False, timeout=30):
    return subprocess.run(args, env=env, stdin=subprocess.DEVNULL, check=True,
                          capture_output=capture, text=True, timeout=timeout)


def installed_plugins(herdr, env):
    data = json.loads(run([herdr, "plugin", "list", "--json"], env, capture=True).stdout)
    plugins = data["result"]["plugins"]
    if not isinstance(plugins, list) or any("plugin_id" not in item for item in plugins):
        raise ValueError("Herdr returned an invalid plugin list")
    return {item["plugin_id"]: item for item in plugins}


def runtime_available(name, env):
    if name == "curses":
        try:
            __import__("curses")
            return True
        except ImportError:
            return False
    executable = shutil.which(name, path=env.get("PATH"))
    if not executable:
        return False
    try:
        args = [executable, "version" if name == "go" else "--version"]
        output = run(args, env, capture=True).stdout
        return name not in MINIMUM_RUNTIME or version(output) >= MINIMUM_RUNTIME[name]
    except (OSError, subprocess.SubprocessError, ValueError):
        return False


def atomic_write(path, content, mode):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            os.fchmod(stream.fileno(), mode)
            stream.write(content)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def configure_shortcut(herdr, env):
    # Let Herdr resolve its native config path and HERDR_CONFIG_PATH override.
    help_text = run([herdr, "--help"], env, capture=True).stdout
    match = re.search(r"^Config:\s*(.+)$", help_text, re.M)
    if not match:
        raise ValueError("Herdr did not report its configuration path")
    path = Path(match[1].strip()).expanduser().resolve()
    existed = path.exists()
    old = path.read_bytes() if existed else b""
    text = old.decode("utf-8-sig")
    keys = tomllib.loads(text).get("keys", {})
    if not isinstance(keys, dict):
        raise ValueError("Unrecognized keys configuration; file preserved")
    commands = keys.get("command", [])
    if not isinstance(commands, list) or any(not isinstance(entry, dict) for entry in commands):
        raise ValueError("Unrecognized keys.command configuration; file preserved")
    for command in commands:
        if command.get("type") == "plugin_action" and command.get("command") == MANAGER_ACTION:
            print("PRESERVED: existing Plugin Manager shortcut")
            return False
    for value in [entry.get("key") for entry in commands] + [v for k, v in keys.items() if k != "command"]:
        if value == "prefix+p" or (isinstance(value, list) and "prefix+p" in value):
            print("SKIPPED: prefix+p already has a custom binding; existing shortcut preserved")
            return False
    newline = "\r\n" if "\r\n" in text else "\n"
    addition = newline.join(("", "", "# SetupVibe: Plugin Manager", "[[keys.command]]",
                             'key = "prefix+p"', 'type = "plugin_action"',
                             f'command = "{MANAGER_ACTION}"',
                             'description = "Open Plugin Manager"', ""))
    updated = old + addition.encode("utf-8")
    tomllib.loads(updated.decode("utf-8-sig"))
    mode = stat.S_IMODE(path.stat().st_mode) if existed else 0o600
    if existed:
        backup = path.with_name(path.name + ".bak")
        try:
            with backup.open("xb") as stream:
                os.fchmod(stream.fileno(), mode)
                stream.write(old)
        except FileExistsError:
            pass
        if path.read_bytes() != old:
            raise ValueError("Herdr configuration changed during setup; file preserved")
    atomic_write(path, updated, mode)
    try:
        run([herdr, "config", "check"], env)
    except (OSError, subprocess.SubprocessError):
        if path.read_bytes() == updated:
            if existed:
                atomic_write(path, old, mode)
            else:
                path.unlink()
        raise
    print("CONFIGURED: prefix+p opens Plugin Manager (default prefix: Ctrl+B)")
    print("For an already-running session, run: herdr server reload-config")
    return True


def main():
    if sys.platform not in ("linux", "darwin"):
        raise ValueError("Herdr plugins are managed only on Unix editions")
    # Inherited pane/socket/plugin context can forward local commands to a live
    # server, even with another HOME. Setup operates on the target user's files.
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("HERDR_") or key == "HERDR_CONFIG_PATH"}
    herdr = shutil.which("herdr", path=env.get("PATH"))
    if not herdr:
        raise ValueError("Herdr is not available; install it before its plugins")
    current_version = version(run([herdr, "--version"], env, capture=True).stdout)
    installed = installed_plugins(herdr, env)
    for source, plugin_id, minimum, runtimes, platforms, ref in PLUGINS:
        aliases = (plugin_id, "devswha.herdr-web-ui") if plugin_id == "devswha.ovis" else (plugin_id,)
        if any(alias in installed for alias in aliases):
            print(f"PRESERVED: {source} already registered (including disabled/local plugins)")
            continue
        if sys.platform not in platforms or current_version < minimum:
            print(f"SKIPPED: {source} requires a supported platform and Herdr {'.'.join(map(str, minimum))}+")
            continue
        missing = [name for name in runtimes if not runtime_available(name, env)]
        if missing:
            print(f"SKIPPED: {source}; missing or outdated dependencies: {', '.join(missing)}")
            continue
        if plugin_id == "herdr-board" and shutil.which("board", path=env.get("PATH")):
            # The pinned build script stops standalone board daemons before
            # compiling. Preserve a user's unmanaged installation/processes.
            print("SKIPPED: Herdr Board CLI already exists outside the plugin registry")
            continue
        args = [herdr, "plugin", "install", source, "--yes"]
        if ref:
            args += ["--ref", ref]
        print(f"INSTALLING: {source}", flush=True)
        run(args, env, timeout=1800)
        installed = installed_plugins(herdr, env)
        if plugin_id not in installed:
            raise ValueError(f"Herdr did not register {source} after installation")
    manager = installed.get("ray.plugin-manager", {})
    if manager.get("enabled"):
        configure_shortcut(herdr, env)
    else:
        print("SKIPPED: Plugin Manager shortcut; plugin is unavailable or disabled")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        print(f"Herdr plugin setup failed: {error}", file=sys.stderr)
        sys.exit(1)
