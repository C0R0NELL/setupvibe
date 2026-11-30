"""Check plugin selection and TOML preservation without touching live Herdr."""

from contextlib import redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import tomllib
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("herdr_plugins", ROOT / "utils/install_herdr_plugins.py")
HELPER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(HELPER)


class HerdrPluginTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="setupvibe-herdr-test-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.config = self.directory / "config.toml"
        self.environment = {"HOME": str(self.directory), "PATH": "/usr/bin:/bin"}
        self.calls = []
        self.installed = {}
        self.fail_check = False
        self.fail_install = False

    def fake_run(self, args, env, **kwargs):
        self.calls.append((args, env.copy(), kwargs))
        output = ""
        if args[1:] == ["--help"]:
            output = f"Config: {self.config}\n"
        elif args[1:] == ["--version"]:
            output = "herdr 0.9.3\n"
        elif args[1:3] == ["plugin", "list"]:
            output = json.dumps({"result": {"plugins": list(self.installed.values())}})
        elif args[1:3] == ["plugin", "install"]:
            if self.fail_install:
                raise subprocess.CalledProcessError(23, args)
            source = args[3]
            plugin_id = next(p[1] for p in HELPER.PLUGINS if p[0] == source)
            self.installed[plugin_id] = {"plugin_id": plugin_id, "enabled": True}
        elif args[1:] == ["config", "check"] and self.fail_check:
            raise subprocess.CalledProcessError(17, args)
        return subprocess.CompletedProcess(args, 0, stdout=output)

    def main(self, *, platform="linux", runtimes=()):
        env = self.environment | {"HERDR_ENV": "1", "HERDR_SOCKET_PATH": "/live.sock",
                                 "HERDR_PLUGIN_CONFIG_DIR": "/other-user/plugin",
                                 "HERDR_CONFIG_PATH": str(self.config)}
        with patch.object(HELPER, "run", side_effect=self.fake_run), \
             patch.object(HELPER.sys, "platform", platform), \
             patch.object(HELPER.shutil, "which", side_effect=lambda name, **kwargs: "/fake/herdr" if name == "herdr" else None), \
             patch.object(HELPER, "runtime_available", side_effect=lambda name, env: name == "python3" or name in runtimes), \
             patch.dict(os.environ, env, clear=True), redirect_stdout(io.StringIO()) as output:
            HELPER.main()
        return output.getvalue()

    def shortcut(self):
        with patch.object(HELPER, "run", side_effect=self.fake_run), redirect_stdout(io.StringIO()):
            return HELPER.configure_shortcut("herdr", self.environment)

    def test_lean_server_installs_five_plugins_with_yes_and_no_live_context(self):
        output = self.main(runtimes=("curses",))
        installs = [args for args, _, _ in self.calls if args[1:3] == ["plugin", "install"]]
        self.assertEqual(len(installs), 5)
        for args in installs:
            self.assertIn("--yes", args)
        for _, env, _ in self.calls:
            self.assertNotIn("HERDR_SOCKET_PATH", env)
            self.assertNotIn("HERDR_ENV", env)
            self.assertNotIn("HERDR_PLUGIN_CONFIG_DIR", env)
            self.assertEqual(env["HERDR_CONFIG_PATH"], str(self.config))
        self.assertIn("missing or outdated dependencies: go", output)
        self.assertIn("missing or outdated dependencies: bun, node", output)
        self.assertIn("missing or outdated dependencies: cargo, rustc", output)
        self.assertEqual(tomllib.loads(self.config.read_text())["keys"]["command"][0]["key"], "prefix+p")

    def test_macos_installs_seven_plugins_and_keeps_board_pin(self):
        self.main(platform="darwin", runtimes=("go", "bun", "node", "cargo", "rustc"))
        installs = [args for args, _, _ in self.calls if args[1:3] == ["plugin", "install"]]
        self.assertEqual(len(installs), 7)
        board = next(args for args in installs if args[3] == "nelsonPires5/herdr-board")
        self.assertEqual(board[-2:], ["--ref", "v0.19.0"])
        self.assertNotIn("c0r0nell.agents-sidebar", self.installed)

    def test_rerun_preserves_registered_plugins_and_shortcut(self):
        self.main(runtimes=("curses",))
        original = self.config.read_bytes()
        self.calls.clear()
        self.main(runtimes=("curses",))
        self.assertFalse(any(args[1:3] == ["plugin", "install"] for args, _, _ in self.calls))
        self.assertEqual(self.config.read_bytes(), original)

    def test_disabled_local_plugins_and_old_web_ui_are_preserved(self):
        self.installed = {p[1]: {"plugin_id": p[1], "enabled": False, "source": {"kind": "local"}}
                          for p in HELPER.PLUGINS}
        self.installed["devswha.herdr-web-ui"] = self.installed.pop("devswha.ovis") | {"plugin_id": "devswha.herdr-web-ui"}
        self.main()
        self.assertFalse(any(args[1:3] == ["plugin", "install"] for args, _, _ in self.calls))
        self.assertFalse(self.config.exists())

    def test_failed_plugin_install_propagates_and_does_not_create_shortcut(self):
        self.fail_install = True
        with self.assertRaises(subprocess.CalledProcessError):
            self.main()
        self.assertFalse(self.config.exists())

    def test_shortcut_preserves_bom_crlf_permissions_first_backup_and_symlink(self):
        original = b'\xef\xbb\xbf# custom\r\n[theme]\r\nname = "gruvbox"\r\n'
        target = self.directory / "my settings.toml"
        target.write_bytes(original)
        target.chmod(0o640)
        self.config.symlink_to(target)
        backup = target.with_name(target.name + ".bak")
        backup.write_bytes(b"first backup")
        self.assertTrue(self.shortcut())
        self.assertTrue(self.config.is_symlink())
        self.assertTrue(target.read_bytes().startswith(original))
        self.assertEqual(target.read_bytes().count(b"[[keys.command]]"), 1)
        self.assertNotIn(b"\n", target.read_bytes().replace(b"\r\n", b""))
        self.assertEqual(target.stat().st_mode & 0o777, 0o640)
        self.assertEqual(backup.read_bytes(), b"first backup")
        self.assertFalse(self.shortcut())

    def test_conflicting_shortcuts_are_preserved(self):
        cases = ('[[keys.command]]\nkey = ["prefix+p", "prefix+x"]\ntype = "shell"\ncommand = "custom"\n',
                 '[keys]\nprevious_tab = "prefix+p"\n',
                 '[[keys.command]]\nkey = "prefix+m"\ntype = "plugin_action"\ncommand = "ray.plugin-manager.open"\n')
        for text in cases:
            with self.subTest(text=text):
                self.config.write_text(text)
                self.assertFalse(self.shortcut())
                self.assertEqual(self.config.read_text(), text)

    def test_invalid_toml_is_not_changed(self):
        self.config.write_bytes(b"[broken\n")
        with self.assertRaises(tomllib.TOMLDecodeError):
            self.shortcut()
        self.assertEqual(self.config.read_bytes(), b"[broken\n")
        self.assertFalse(self.config.with_name("config.toml.bak").exists())

    def test_failed_native_config_validation_restores_original(self):
        for original in (None, b"# original\n"):
            with self.subTest(original=original):
                self.config.unlink(missing_ok=True)
                if original is not None:
                    self.config.write_bytes(original)
                self.fail_check = True
                with self.assertRaises(subprocess.CalledProcessError):
                    self.shortcut()
                self.assertEqual(self.config.read_bytes() if self.config.exists() else None, original)

    def test_all_subprocesses_receive_empty_stdin(self):
        with patch.object(HELPER.subprocess, "run") as command:
            HELPER.run(["herdr", "plugin", "install", "owner/repo", "--yes"], {})
        self.assertEqual(command.call_args.kwargs["stdin"], subprocess.DEVNULL)

    def test_runtime_versions_are_checked(self):
        with patch.object(HELPER.shutil, "which", return_value="/fake/bun"), \
             patch.object(HELPER, "run", return_value=subprocess.CompletedProcess([], 0, stdout="1.3.9")):
            self.assertFalse(HELPER.runtime_available("bun", self.environment))

    def test_edition_loaders_stage_helper_for_target_user_from_checkout_or_main(self):
        helper_text = 'import os\nprint("STAGED_FOR=" + os.environ["HOME"])\n'
        for edition in ("desktop.sh", "server.sh", "omarchy.sh"):
            source = (ROOT / edition).read_text()
            function = re.search(r"^install_herdr_plugins\(\) \{\n.*?^\}", source, re.M | re.S).group()
            if edition == "omarchy.sh":
                function += "\n" + re.search(r"^install_setupvibe_helper\(\) \{\n.*?^\}", source, re.M | re.S).group()
            for remote in (False, True):
                with self.subTest(edition=edition, remote=remote):
                    checkout = self.directory / f"checkout-{edition}-{remote}"
                    checkout.mkdir()
                    (checkout / "utils").mkdir()
                    fixture = checkout / "utils/install_herdr_plugins.py"
                    fixture.write_text(helper_text)
                    home = checkout / "user home"
                    home.mkdir()
                    prefix = '''set -euo pipefail
IS_MACOS=false
BREW_PREFIX=/no-brew
SETUPVIBE_RAW=https://raw.githubusercontent.com/C0R0NELL/setupvibe/main
user_do() { "$@"; }
safe_download() {
  test "$1" = https://raw.githubusercontent.com/C0R0NELL/setupvibe/main/utils/install_herdr_plugins.py
  mkdir -p "$(dirname "$2")"
  cp "$FIXTURE" "$2"
}
'''
                    script = prefix + function + "\ninstall_herdr_plugins\n"
                    env = os.environ | {"HOME": str(home), "REAL_HOME": str(home), "FIXTURE": str(fixture)}
                    if remote:
                        result = subprocess.run(["bash"], input=script, env=env, cwd=checkout, text=True, capture_output=True, timeout=10)
                    else:
                        installer = checkout / edition
                        installer.write_text(script)
                        result = subprocess.run(["bash", str(installer)], env=env, cwd=checkout, text=True, capture_output=True, timeout=10)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertIn(f"STAGED_FOR={home}", result.stdout)
                    self.assertEqual((home / ".setupvibe/bin/install_herdr_plugins.py").read_text(), helper_text)


if __name__ == "__main__":
    unittest.main()
