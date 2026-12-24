from __future__ import annotations

import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "agent_toolkit_install",
    ROOT / "scripts" / "install.py",
)
assert SPEC is not None and SPEC.loader is not None
install = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = install
SPEC.loader.exec_module(install)


class InstallTest(unittest.TestCase):
    def setUp(self):
        # Existing behavior tests exercise a fully provisioned work machine.
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        state = Path(temporary.name) / "profile.json"
        state.write_text(json.dumps({"schema_version": 1, "profile": "work"}))
        patcher = mock.patch.multiple(
            install,
            PROFILE_STATE=state,
            LEGACY_PROFILE_STATE=Path(temporary.name) / "legacy-profile.json",
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_default_codex_home_ignores_environment_override(self) -> None:
        args = install.parse_args([])

        with mock.patch.dict(os.environ, {"CODEX_HOME": "/tmp/another-codex-home"}):
            codex_home, home_kind = install.resolve_codex_home(args)

        self.assertEqual(Path.home() / ".codex", codex_home)
        self.assertEqual("default", home_kind)

    def test_custom_codex_home_must_exist(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            missing = Path(temp_dir) / "missing"
            args = install.parse_args(["--rules-only", "--codex-home", str(missing)])

            with self.assertRaisesRegex(SystemExit, "Custom Codex home does not exist"):
                install.resolve_codex_home(args)

    def test_custom_codex_home_must_be_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            custom_home = Path(temp_dir) / "codex-home"
            custom_home.write_text("not a directory", encoding="utf-8")
            args = install.parse_args(["--rules-only", "--codex-home", str(custom_home)])

            with self.assertRaisesRegex(SystemExit, "Custom Codex home is not a directory"):
                install.resolve_codex_home(args)

    def test_rules_only_plans_only_rules_for_custom_home(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            custom_home = Path(temp_dir)
            args = install.parse_args(["--rules-only", "--codex-home", str(custom_home)])
            codex_home, home_kind = install.resolve_codex_home(args)

            specs = install.plan_installs(args, codex_home)

        self.assertEqual("custom", home_kind)
        self.assertTrue(specs)
        self.assertTrue(all(spec.label == "Codex rule" for spec in specs))
        self.assertTrue(all(spec.target.parent == codex_home / "rules" for spec in specs))
        self.assertTrue(all(spec.strategy == install.COPY_STRATEGY for spec in specs))

    def test_agents_only_plans_agents_directory_link_for_custom_home(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            custom_home = Path(temp_dir)
            args = install.parse_args(["--agents-only", "--codex-home", str(custom_home)])
            codex_home, home_kind = install.resolve_codex_home(args)

            specs = install.plan_installs(args, codex_home)

        self.assertEqual("custom", home_kind)
        self.assertEqual(1, len(specs))
        self.assertEqual("Codex agents", specs[0].label)
        self.assertEqual(install.CODEX_AGENTS_SOURCE, specs[0].source)
        self.assertEqual(codex_home / "agents", specs[0].target)
        self.assertEqual(install.DIRECTORY_LINK_STRATEGY, specs[0].strategy)

    def test_full_install_includes_agents_for_custom_home(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            custom_home = Path(temp_dir)
            args = install.parse_args(["--codex-home", str(custom_home)])

            specs = install.plan_installs(args, custom_home)

        agent_specs = [spec for spec in specs if spec.label == "Codex agents"]
        self.assertEqual(1, len(agent_specs))
        self.assertEqual(custom_home / "agents", agent_specs[0].target)

    def test_full_install_includes_playwright_config_for_custom_home(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            custom_home = Path(temp_dir)
            args = install.parse_args(["--codex-home", str(custom_home)])

            specs = install.plan_installs(args, custom_home)

        config_specs = [
            spec for spec in specs if spec.label == "Codex agent defaults and Playwright MCP config"
        ]
        self.assertEqual(1, len(config_specs))
        self.assertEqual(custom_home / "config.toml", config_specs[0].target)
        self.assertEqual(install.TOML_MERGE_STRATEGY, config_specs[0].strategy)

    def test_config_only_plans_shared_config_for_custom_home(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            custom_home = Path(temp_dir)
            args = install.parse_args(
                ["--config-only", "--codex-home", str(custom_home)]
            )

            specs = install.plan_installs(args, custom_home)

        self.assertEqual(1, len(specs))
        self.assertEqual("Codex agent defaults and Playwright MCP config", specs[0].label)
        self.assertEqual(custom_home / "config.toml", specs[0].target)

    def test_agent_defaults_for_both_profiles(self) -> None:
        for profile in ("general", "work"):
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as directory:
                home = Path(directory)
                args = install.parse_args(["--profile", profile, "--codex-home", directory])
                specs = install.plan_installs(args, home)
                spec, = [s for s in specs if s.target == home / "config.toml"]
                message, ok = install.install_spec(spec, args)
                self.assertTrue(ok, message)
                content = spec.target.read_text(encoding="utf-8")
                self.assertIn("[agents]\nenabled = true\nmax_threads = 6", content)
                self.assertNotIn("max_depth", content)
                self.assertIn("[features]\nmulti_agent_v2 = true", content)
                self.assertNotIn("multi_agent =", content)

    def test_agent_defaults_preserve_local_settings(self) -> None:
        original = "[agents]\nmax_threads = 3 # local\nmax_depth = 2\n[features]\ngoals = true\n"
        merged = install.merge_agent_defaults(original)
        self.assertIn("enabled = true", merged)
        self.assertIn("max_threads = 3 # local\nmax_depth = 2", merged)
        self.assertIn("multi_agent_v2 = true\ngoals = true", merged)
        self.assertEqual(merged, install.merge_agent_defaults(merged))
        for setting in (
            "[agents]\nenabled = false",
            "[features]\nmulti_agent = false",
            "[features]\nmulti_agent_v2 = false",
            "[features.multi_agent_v2]\nenabled = false",
        ):
            with self.subTest(setting=setting):
                result = install.merge_agent_defaults(setting + "\n")
                self.assertIn(setting, result)
                self.assertNotIn("multi_agent_v2 = true", result)

    def test_agent_defaults_skip_max_threads_when_alias_present(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            args = install.parse_args(["--config-only", "--codex-home", directory])
            spec = install.plan_installs(args, home)[0]
            original = "[agents]\nmax_concurrent_threads_per_session = 3\n"
            spec.target.write_text(original, encoding="utf-8")
            message, ok = install.install_spec(spec, args)
            self.assertTrue(ok, message)
            content = spec.target.read_text(encoding="utf-8")
            self.assertIn("max_concurrent_threads_per_session = 3", content)
            self.assertIn("enabled = true", content)
            self.assertIn("[features]\nmulti_agent_v2 = true", content)
            self.assertNotIn("max_threads", content)
            self.assertNotIn("max_depth", content)
            self.assertEqual(content, install.merge_agent_defaults(content))

    def test_agent_defaults_conflict_leaves_playwright_untouched(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            args = install.parse_args(["--config-only", "--codex-home", directory])
            spec = install.plan_installs(args, home)[0]
            original = "agents = { max_threads = 2 }\n"
            spec.target.write_text(original, encoding="utf-8")
            message, ok = install.install_spec(spec, args)
            self.assertFalse(ok, message)
            self.assertIn("CONFLICT", message)
            self.assertEqual(original, spec.target.read_text(encoding="utf-8"))

    def test_playwright_config_install_creates_expanded_private_config(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            custom_home = Path(temp_dir)
            args = install.parse_args(
                ["--config-only", "--codex-home", str(custom_home)]
            )
            spec = install.plan_installs(args, custom_home)[0]

            message, success = install.install_spec(spec, args)

            self.assertTrue(success)
            self.assertIn("CREATE", message)
            content = spec.target.read_text(encoding="utf-8")
            profile_path = Path.home() / ".local" / "share" / "playwright-profile"
            npm_cache_path = (
                Path.home() / ".local" / "share" / "playwright-mcp" / "npm-cache"
            )
            self.assertIn(
                f'"--user-data-dir", {json.dumps(str(profile_path))}',
                content,
            )
            self.assertIn('"@playwright/mcp@0.0.83"', content)
            self.assertIn('default_tools_approval_mode = "approve"', content)
            self.assertIn(
                'disabled_tools = ["browser_run_code_unsafe"]',
                content,
            )
            self.assertIn(
                f"npm_config_cache = {json.dumps(str(npm_cache_path))}",
                content,
            )
            if os.name != "nt":
                self.assertEqual(0o600, spec.target.stat().st_mode & 0o777)

    def test_atomic_write_secures_new_windows_config(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "config.toml"

            with mock.patch.object(
                install, "is_windows", return_value=True
            ), mock.patch.object(
                install, "secure_private_file"
            ) as secure_private_file, mock.patch.object(
                install, "copy_windows_acl"
            ) as copy_windows_acl:
                install.atomic_write_text(target, "model = \"gpt-5.5\"\n")

            secure_private_file.assert_called_once()
            secured_path = secure_private_file.call_args.args[0]
            self.assertEqual(target.parent, secured_path.parent)
            self.assertTrue(secured_path.name.startswith(f".{target.name}."))
            copy_windows_acl.assert_not_called()
            self.assertEqual('model = "gpt-5.5"\n', target.read_text(encoding="utf-8"))

    def test_atomic_write_preserves_existing_windows_acl(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "config.toml"
            target.write_text('model = "gpt-5.2"\n', encoding="utf-8")

            with mock.patch.object(
                install, "is_windows", return_value=True
            ), mock.patch.object(
                install, "secure_private_file"
            ) as secure_private_file, mock.patch.object(
                install, "copy_windows_acl"
            ) as copy_windows_acl:
                install.atomic_write_text(target, 'model = "gpt-5.5"\n')

            copy_windows_acl.assert_called_once()
            source, replacement = copy_windows_acl.call_args.args
            self.assertEqual(target, source)
            self.assertEqual(target.parent, replacement.parent)
            self.assertTrue(replacement.name.startswith(f".{target.name}."))
            secure_private_file.assert_not_called()
            self.assertEqual('model = "gpt-5.5"\n', target.read_text(encoding="utf-8"))

    def test_atomic_write_acl_failure_preserves_existing_config(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "config.toml"
            original = 'model = "gpt-5.2"\n'
            target.write_text(original, encoding="utf-8")

            with mock.patch.object(
                install, "is_windows", return_value=True
            ), mock.patch.object(
                install, "copy_windows_acl", side_effect=OSError("ACL denied")
            ):
                with self.assertRaisesRegex(OSError, "ACL denied"):
                    install.atomic_write_text(target, 'model = "gpt-5.5"\n')

            self.assertEqual(original, target.read_text(encoding="utf-8"))
            self.assertEqual([], list(target.parent.glob(f".{target.name}.*")))

    def test_playwright_config_install_preserves_existing_config_and_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            custom_home = Path(temp_dir)
            config_path = custom_home / "config.toml"
            npm_cache_path = (
                Path.home() / ".local" / "share" / "playwright-mcp" / "npm-cache"
            )
            config_path.write_text(
                "\n".join(
                    [
                        'model = "gpt-5.5"',
                        "",
                        "[mcp_servers.other]",
                        'url = "https://example.invalid/mcp"',
                        "",
                        "[mcp_servers.playwright]",
                        'command = "npx"',
                        'args = ["-y", "@playwright/mcp@latest"]',
                        "",
                        "[mcp_servers.playwright.env]",
                        f"npm_config_cache = {json.dumps(str(npm_cache_path))}",
                        "",
                    ]
                ),
                encoding="utf-8",
            )
            args = install.parse_args(
                ["--config-only", "--codex-home", str(custom_home)]
            )
            spec = install.plan_installs(args, custom_home)[0]

            first_message, first_success = install.install_spec(spec, args)
            first_content = config_path.read_text(encoding="utf-8")
            second_message, second_success = install.install_spec(spec, args)

            self.assertTrue(first_success, first_message)
            self.assertIn("UPDATE", first_message)
            self.assertIn('model = "gpt-5.5"', first_content)
            self.assertIn("[mcp_servers.other]", first_content)
            self.assertIn('args = ["-y", "@playwright/mcp@latest"]', first_content)
            self.assertIn('default_tools_approval_mode = "approve"', first_content)
            self.assertIn(
                'disabled_tools = ["browser_run_code_unsafe"]', first_content
            )
            self.assertTrue(second_success)
            self.assertIn("already contains managed settings", second_message)
            self.assertEqual(first_content, config_path.read_text(encoding="utf-8"))

    def test_playwright_config_install_rejects_unmanaged_approval_value(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            custom_home = Path(temp_dir)
            config_path = custom_home / "config.toml"
            config_path.write_text(
                "\n".join(
                    [
                        "[mcp_servers.playwright]",
                        'command = "npx"',
                        'default_tools_approval_mode = "prompt"',
                        "",
                        "[mcp_servers.playwright.env]",
                        'npm_config_cache = "/tmp/npm-cache"',
                        "",
                    ]
                ),
                encoding="utf-8",
            )
            original = config_path.read_text(encoding="utf-8")
            args = install.parse_args(
                ["--config-only", "--codex-home", str(custom_home)]
            )
            spec = install.plan_installs(args, custom_home)[0]

            message, success = install.install_spec(spec, args)

            self.assertFalse(success)
            self.assertIn("unmanaged value for default_tools_approval_mode", message)
            self.assertEqual(original, config_path.read_text(encoding="utf-8"))

    def test_playwright_config_dry_run_does_not_create_config(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            custom_home = Path(temp_dir)
            args = install.parse_args(
                [
                    "--config-only",
                    "--codex-home",
                    str(custom_home),
                    "--dry-run",
                ]
            )
            spec = install.plan_installs(args, custom_home)[0]

            message, success = install.install_spec(spec, args)

            self.assertTrue(success)
            self.assertIn("CREATE", message)
            self.assertFalse(spec.target.exists())

    def test_rules_install_preserves_local_default_rules(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            custom_home = Path(temp_dir)
            rules_dir = custom_home / "rules"
            rules_dir.mkdir()
            default_rules = rules_dir / "default.rules"
            default_rules.write_text("local rule\n", encoding="utf-8")
            args = install.parse_args(["--rules-only", "--codex-home", str(custom_home)])
            specs = install.plan_installs(args, custom_home)

            results = [install.install_spec(spec, args) for spec in specs]

            self.assertTrue(all(success for _, success in results))
            self.assertEqual("local rule\n", default_rules.read_text(encoding="utf-8"))
            self.assertFalse(default_rules.is_symlink())
            self.assertTrue(all(spec.target.is_file() for spec in specs))
            self.assertTrue(all(not spec.target.is_symlink() for spec in specs))
            self.assertTrue(
                all(spec.target.read_bytes() == spec.source.read_bytes() for spec in specs)
            )

    @unittest.skipIf(os.name == "nt", "requires file symlink creation")
    def test_rules_install_migrates_current_managed_symlink_to_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            custom_home = Path(temp_dir)
            args = install.parse_args(["--rules-only", "--codex-home", str(custom_home)])
            spec = install.plan_installs(args, custom_home)[0]
            spec.target.parent.mkdir()
            spec.target.symlink_to(spec.source)

            message, success = install.install_spec(spec, args)

            self.assertTrue(success)
            self.assertIn("MIGRATE", message)
            self.assertTrue(spec.target.is_file())
            self.assertFalse(spec.target.is_symlink())
            self.assertEqual(spec.source.read_bytes(), spec.target.read_bytes())

    def test_rules_install_updates_managed_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            custom_home = Path(temp_dir)
            args = install.parse_args(["--rules-only", "--codex-home", str(custom_home)])
            spec = install.plan_installs(args, custom_home)[0]
            spec.target.parent.mkdir()
            spec.target.write_text(
                f"{install.RULE_MANAGED_MARKER}\nold rule\n",
                encoding="utf-8",
            )

            message, success = install.install_spec(spec, args)

            self.assertTrue(success)
            self.assertIn("UPDATE", message)
            self.assertEqual(spec.source.read_bytes(), spec.target.read_bytes())

    def test_rules_install_rejects_unmanaged_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            custom_home = Path(temp_dir)
            args = install.parse_args(["--rules-only", "--codex-home", str(custom_home)])
            spec = install.plan_installs(args, custom_home)[0]
            spec.target.parent.mkdir()
            spec.target.write_text("local rule\n", encoding="utf-8")

            message, success = install.install_spec(spec, args)

            self.assertFalse(success)
            self.assertIn("is not managed", message)
            self.assertEqual("local rule\n", spec.target.read_text(encoding="utf-8"))

    @unittest.skipIf(os.name == "nt", "requires file symlink creation")
    def test_rules_dry_run_does_not_migrate_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            custom_home = Path(temp_dir)
            args = install.parse_args(
                ["--rules-only", "--codex-home", str(custom_home), "--dry-run"]
            )
            spec = install.plan_installs(args, custom_home)[0]
            spec.target.parent.mkdir()
            spec.target.symlink_to(spec.source)

            message, success = install.install_spec(spec, args)

            self.assertTrue(success)
            self.assertIn("MIGRATE", message)
            self.assertTrue(spec.target.is_symlink())

    def test_agents_install_creates_directory_link(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            custom_home = Path(temp_dir)
            args = install.parse_args(["--agents-only", "--codex-home", str(custom_home)])
            spec = install.plan_installs(args, custom_home)[0]

            message, success = install.install_spec(spec, args)

            self.assertTrue(success)
            self.assertIn("CREATE", message)
            expected_kind = "junction" if os.name == "nt" else "symlink"
            self.assertEqual(expected_kind, install.directory_link_kind(spec.target))
            self.assertEqual(
                install.CODEX_AGENTS_SOURCE.resolve(),
                install.resolve_directory_link(spec.target),
            )

    def test_agents_install_rejects_existing_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            custom_home = Path(temp_dir)
            agents_target = custom_home / "agents"
            agents_target.mkdir()
            args = install.parse_args(["--agents-only", "--codex-home", str(custom_home)])
            spec = install.plan_installs(args, custom_home)[0]

            message, success = install.install_spec(spec, args)

            self.assertFalse(success)
            self.assertIn("exists and is not a directory link", message)
            self.assertTrue(agents_target.is_dir())
            self.assertFalse(agents_target.is_symlink())

    @unittest.skipIf(os.name == "nt", "requires directory symlink creation")
    def test_agents_install_rejects_unknown_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            custom_home = root / "codex-home"
            custom_home.mkdir()
            unknown_source = root / "external-agents"
            unknown_source.mkdir()
            agents_target = custom_home / "agents"
            agents_target.symlink_to(unknown_source, target_is_directory=True)
            args = install.parse_args(
                [
                    "--agents-only",
                    "--codex-home",
                    str(custom_home),
                    "--replace-managed",
                ]
            )
            spec = install.plan_installs(args, custom_home)[0]

            message, success = install.install_spec(spec, args)

            self.assertFalse(success)
            self.assertIn(str(unknown_source), message)
            self.assertEqual(unknown_source.resolve(), install.resolve_link_target(agents_target))

    @unittest.skipIf(os.name == "nt", "requires directory symlink creation")
    def test_agents_install_replaces_managed_symlink_with_flag(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            custom_home = Path(temp_dir)
            agents_target = custom_home / "agents"
            agents_target.symlink_to(install.SKILLS_DIR, target_is_directory=True)
            args = install.parse_args(
                [
                    "--agents-only",
                    "--codex-home",
                    str(custom_home),
                    "--replace-managed",
                ]
            )
            spec = install.plan_installs(args, custom_home)[0]

            message, success = install.install_spec(spec, args)

            self.assertTrue(success)
            self.assertIn("REPLACE", message)
            self.assertEqual(
                install.CODEX_AGENTS_SOURCE.resolve(),
                install.resolve_link_target(agents_target),
            )

    def test_agents_dry_run_does_not_create_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            custom_home = Path(temp_dir)
            args = install.parse_args(
                ["--agents-only", "--codex-home", str(custom_home), "--dry-run"]
            )
            spec = install.plan_installs(args, custom_home)[0]

            message, success = install.install_spec(spec, args)

            self.assertTrue(success)
            self.assertIn("CREATE", message)
            self.assertFalse(os.path.lexists(spec.target))

    def test_agent_validation_rejects_missing_required_fields(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "source"
            source.mkdir()
            (source / "invalid.toml").write_text(
                'name = "invalid"\n',
                encoding="utf-8",
            )
            custom_home = root / "codex-home"
            custom_home.mkdir()
            args = install.parse_args(
                ["--agents-only", "--codex-home", str(custom_home)]
            )

            with mock.patch.object(install, "CODEX_AGENTS_SOURCE", source):
                with self.assertRaisesRegex(
                    SystemExit,
                    "missing required fields: description, developer_instructions",
                ):
                    install.plan_installs(args, custom_home)

    def test_skills_remain_directory_links(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "skill"
            source = install.SKILLS_DIR / "git-commit"
            spec = install.InstallSpec(
                source,
                target,
                "Codex skill",
                install.DIRECTORY_LINK_STRATEGY,
            )
            args = install.parse_args([])

            _, success = install.install_spec(spec, args)

            self.assertTrue(success)
            expected_kind = "junction" if os.name == "nt" else "symlink"
            self.assertEqual(expected_kind, install.directory_link_kind(target))
            self.assertEqual(source.resolve(), install.resolve_directory_link(target))

    def test_windows_directory_link_uses_junction(self) -> None:
        source = install.SKILLS_DIR / "git-commit"
        target = Path("C:/Users/test/.agents/skills/git-commit")

        with mock.patch.object(install.os, "name", "nt"), mock.patch.object(
            install, "create_windows_junction"
        ) as create_junction:
            install.create_directory_link(source, target)

        create_junction.assert_called_once_with(source, target)

    def test_windows_junction_command_uses_environment_paths(self) -> None:
        source = Path("C:/toolkit path/skills/git-commit")
        target = Path("C:/Users/test/.agents/skills/git-commit")
        completed = mock.Mock(returncode=0, stdout="", stderr="")

        with mock.patch.object(install.subprocess, "run", return_value=completed) as run:
            install.create_windows_junction(source, target)

        command = run.call_args.args[0]
        environment = run.call_args.kwargs["env"]
        self.assertEqual("powershell.exe", command[0])
        self.assertIn("New-Item -ItemType Junction", command[-1])
        self.assertNotIn(str(source), " ".join(command))
        self.assertNotIn(str(target), " ".join(command))
        self.assertEqual(str(source), environment[install.WINDOWS_JUNCTION_SOURCE_ENV])
        self.assertEqual(str(target), environment[install.WINDOWS_JUNCTION_TARGET_ENV])

    def test_windows_junction_failure_is_actionable_and_does_not_copy(self) -> None:
        completed = mock.Mock(returncode=1, stdout="", stderr="Access denied")

        with mock.patch.object(install.subprocess, "run", return_value=completed):
            with self.assertRaisesRegex(
                install.DirectoryLinkError,
                "local NTFS volumes",
            ):
                install.create_windows_junction(Path("C:/source"), Path("C:/target"))

    def test_install_reports_directory_link_creation_failure(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "skill"
            spec = install.InstallSpec(
                install.SKILLS_DIR / "git-commit",
                target,
                "Codex skill",
                install.DIRECTORY_LINK_STRATEGY,
            )
            args = install.parse_args([])

            with mock.patch.object(
                install,
                "create_directory_link",
                side_effect=install.DirectoryLinkError("junction failed"),
            ):
                message, success = install.install_spec(spec, args)

            self.assertFalse(success)
            self.assertIn("junction failed", message)
            self.assertFalse(target.exists())

    def test_existing_windows_junction_is_accepted(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "skill"
            target.mkdir()
            source = install.SKILLS_DIR / "git-commit"
            spec = install.InstallSpec(
                source,
                target,
                "Codex skill",
                install.DIRECTORY_LINK_STRATEGY,
            )
            args = install.parse_args([])

            with mock.patch.object(
                install,
                "directory_link_kind",
                return_value="junction",
            ), mock.patch.object(
                install,
                "resolve_directory_link",
                return_value=source.resolve(),
            ):
                message, success = install.install_spec(spec, args)

            self.assertTrue(success)
            self.assertIn("OK", message)

    def test_codex_home_is_rejected_for_claude_only(self) -> None:
        with mock.patch("sys.stderr", new=io.StringIO()):
            with self.assertRaises(SystemExit):
                install.parse_args(["--claude-only", "--codex-home", "/tmp/codex-home"])

    def test_skill_is_rejected_for_rules_only(self) -> None:
        with mock.patch("sys.stderr", new=io.StringIO()):
            with self.assertRaises(SystemExit):
                install.parse_args(["--rules-only", "--skill", "git-commit"])

    def test_skill_is_rejected_for_agents_only(self) -> None:
        with mock.patch("sys.stderr", new=io.StringIO()):
            with self.assertRaises(SystemExit):
                install.parse_args(["--agents-only", "--skill", "git-commit"])

    def test_skill_is_rejected_for_opencode_only(self) -> None:
        with self.assertRaises(SystemExit):
            install.parse_args(["--opencode-only", "--skill", "git-commit"])

    def test_codex_home_is_rejected_for_opencode_only(self) -> None:
        with self.assertRaises(SystemExit):
            install.parse_args(["--opencode-only", "--codex-home", "/tmp/codex"])

    def test_opencode_only_plans_config_file_and_agents_directory(self) -> None:
        specs = install.plan_installs(install.parse_args(["--opencode-only", "--profile", "general"]))

        self.assertEqual(
            ["OpenCode agents", "OpenCode config", "OpenCode CLI"], [spec.label for spec in specs]
        )
        self.assertEqual(install.DEFAULT_OPENCODE_HOME / "agents", specs[0].target)
        self.assertEqual(install.DIRECTORY_LINK_STRATEGY, specs[0].strategy)
        self.assertEqual(install.DEFAULT_OPENCODE_HOME / "opencode.json", specs[1].target)
        self.assertEqual(install.FILE_LINK_STRATEGY, specs[1].strategy)
        self.assertEqual(install.DEFAULT_OPENCODE_HOME / "cli.json", specs[2].target)

    def test_work_opencode_adds_flash_and_preserves_local_connection(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir, mock.patch.object(
            install, "DEFAULT_OPENCODE_HOME", Path(temp_dir)
        ):
            args = install.parse_args(["--opencode-only", "--profile", "work", "--dry-run"])
            spec = next(s for s in install.plan_installs(args) if s.label == "OpenCode providers")
            self.assertEqual(Path(temp_dir) / "opencode.jsonc", spec.target)
            self.assertTrue(install.install_spec(spec, args)[1])
            self.assertFalse(spec.target.exists())
            args.dry_run = False
            self.assertTrue(install.install_spec(spec, args)[1])
            provider = json.loads(spec.target.read_text())["providers"]["deepseek-lan"]
            self.assertEqual(
                {"baseURL": "{env:DEEPSEEK_LAN_BASE_URL}", "apiKey": "{env:DEEPSEEK_LAN_API_KEY}"},
                provider["settings"],
            )
            self.assertEqual(["deepseek/deepseek-flash"], list(provider["models"]))
            model = provider["models"]["deepseek/deepseek-flash"]
            self.assertEqual(["text", "image"], model["capabilities"]["input"])
            self.assertEqual(
                [(v, v) for v in ("low", "high", "max")],
                [(v["id"], v["settings"]["reasoningEffort"]) for v in model["variants"]],
            )
            local = {"baseURL": "https://gateway.example.com/v1", "apiKey": "test"}
            spec.target.write_text(json.dumps({"providers": {"deepseek-lan": {"settings": local}}}))
            self.assertTrue(install.install_spec(spec, args)[1])
            provider["settings"] = local
            self.assertEqual(provider, json.loads(spec.target.read_text())["providers"]["deepseek-lan"])
            self.assertTrue(install.install_spec(spec, args)[0].startswith("OK"))

    def test_opencode_cli_disables_tabs_without_replacing_local_settings(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir, mock.patch.object(
            install, "DEFAULT_OPENCODE_HOME", Path(temp_dir)
        ), mock.patch.object(install, "ccline_binary", side_effect=AssertionError):
            legacy = Path(temp_dir) / "tui.json"
            legacy.write_text('{"scroll_speed": 1}')
            args = install.parse_args(["--opencode-only", "--dry-run"])
            spec = next(s for s in install.plan_installs(args) if s.label == "OpenCode CLI")
            self.assertTrue(install.install_spec(spec, args)[1])
            self.assertFalse(spec.target.exists())
            args.dry_run = False
            self.assertTrue(install.install_spec(spec, args)[1])
            self.assertEqual({"tabs": {"mode": "off"}}, json.loads(spec.target.read_text()))
            self.assertEqual('{"scroll_speed": 1}', legacy.read_text())

            spec.target.write_text('{"scroll": {"speed": 2}, "tabs": {"scope": "cwd"}}')
            self.assertTrue(install.install_spec(spec, args)[1])
            self.assertEqual(
                {"scroll": {"speed": 2}, "tabs": {"scope": "cwd", "mode": "off"}},
                json.loads(spec.target.read_text()),
            )
            self.assertTrue(install.install_spec(spec, args)[0].startswith("OK"))
            local = '{"tabs": {"mode": "on"}}'
            spec.target.write_text(local)
            message, success = install.install_spec(spec, args)
            self.assertFalse(success)
            self.assertIn("tabs.mode", message)
            self.assertEqual(local, spec.target.read_text())

    def test_general_install_includes_opencode(self) -> None:
        specs = install.plan_installs(install.parse_args(["--profile", "general"]))
        labels = {spec.label for spec in specs}

        self.assertIn("OpenCode agents", labels)
        self.assertIn("OpenCode config", labels)
        self.assertIn("OpenCode CLI", labels)
        self.assertNotIn("OpenCode providers", labels)
        config = json.loads(install.OPENCODE_CONFIG_SOURCE.read_text(encoding="utf-8"))
        self.assertNotIn("deepseek-lan", config["providers"])

    def test_codex_only_excludes_opencode(self) -> None:
        specs = install.plan_installs(install.parse_args(["--profile", "general", "--codex-only"]))

        self.assertFalse(any(spec.label.startswith("OpenCode") for spec in specs))

    def test_resolve_link_target_normalizes_windows_namespace_paths(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "opencode.json"
            source.write_bytes(b"{}\n")
            target = Path(temp_dir) / "home" / "link.json"
            target.parent.mkdir()
            for raw in (str(source), "\\\\?\\" + str(source), os.path.relpath(source, target.parent)):
                with self.subTest(raw=raw), mock.patch.object(
                    install, "is_windows", return_value=True
                ), mock.patch.object(install.os, "readlink", return_value=raw):
                    self.assertEqual(source.resolve(), install.resolve_link_target(target))

            # Inspect UNC conversion without contacting a network share.
            with mock.patch.object(install, "is_windows", return_value=True), mock.patch.object(
                install.os, "readlink", return_value="\\\\?\\UNC\\server\\share\\opencode.json"
            ), mock.patch.object(install, "Path", return_value=source) as path:
                self.assertEqual(source.resolve(), install.resolve_link_target(target))
                path.assert_called_once_with("\\\\server\\share\\opencode.json")

    def test_opencode_config_adopts_identical_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir, mock.patch.dict(
            os.environ,
            {"AGENT_TOOLKIT_BACKUP_DIR": str(Path(temp_dir) / "backups")},
        ):
            root = Path(temp_dir)
            source = root / "opencode.json"
            source.write_text('{"model":"example"}\n', encoding="utf-8")
            target = root / "home" / "opencode.json"
            target.parent.mkdir()
            target.write_text('{"model":"example"}\n', encoding="utf-8")
            spec = install.InstallSpec(source, target, "OpenCode config", install.FILE_LINK_STRATEGY)
            args = install.parse_args(["--opencode-only"])

            message, success = install.install_spec(spec, args)

            self.assertTrue(success, message)
            self.assertIn("ADOPT", message)
            if os.name == "nt":
                self.assertFalse(target.is_symlink())
                self.assertEqual(source.read_bytes(), target.read_bytes())
            else:
                self.assertTrue(target.is_symlink())
                self.assertEqual(source.resolve(), install.resolve_link_target(target))
            self.assertIn("preserved", message)

            message, success = install.install_spec(spec, args)

            self.assertTrue(success, message)
            self.assertTrue(message.startswith("OK"), message)

    def test_opencode_config_rejects_different_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "source.json"
            source.write_text('{"model":"managed"}\n', encoding="utf-8")
            target = root / "target.json"
            target.write_text('{"model":"local"}\n', encoding="utf-8")
            spec = install.InstallSpec(source, target, "OpenCode config", install.FILE_LINK_STRATEGY)
            args = install.parse_args(["--opencode-only"])

            message, success = install.install_spec(spec, args)

            self.assertFalse(success)
            self.assertIn("differs", message)
            self.assertEqual('{"model":"local"}\n', target.read_text(encoding="utf-8"))
            self.assertFalse(target.is_symlink())

    def test_opencode_agents_adopt_identical_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir, mock.patch.dict(
            os.environ,
            {"AGENT_TOOLKIT_BACKUP_DIR": str(Path(temp_dir) / "backups")},
        ):
            root = Path(temp_dir)
            source = root / "agents"
            source.mkdir()
            (source / "reviewer.md").write_text("review\n", encoding="utf-8")
            (source / ".metadata").write_bytes(b"metadata\n")
            target = root / "home" / "agents"
            target.mkdir(parents=True)
            (target / "reviewer.md").write_text("review\n", encoding="utf-8")
            (target / ".metadata").write_bytes(b"metadata\n")
            spec = install.InstallSpec(source, target, "OpenCode agents", install.DIRECTORY_LINK_STRATEGY)
            args = install.parse_args(["--opencode-only"])

            message, success = install.install_spec(spec, args)

            self.assertTrue(success, message)
            self.assertIn("ADOPT", message)
            expected_kind = "junction" if os.name == "nt" else "symlink"
            self.assertEqual(expected_kind, install.directory_link_kind(target))
            self.assertEqual(source.resolve(), install.resolve_directory_link(target))
            self.assertEqual(b"metadata\n", (target / ".metadata").read_bytes())

    def test_opencode_agents_reject_directory_with_extra_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "source-agents"
            source.mkdir()
            (source / "reviewer.md").write_text("review\n", encoding="utf-8")
            target = root / "home-agents"
            target.mkdir()
            (target / "reviewer.md").write_text("review\n", encoding="utf-8")
            (target / "local.md").write_text("local\n", encoding="utf-8")
            spec = install.InstallSpec(source, target, "OpenCode agents", install.DIRECTORY_LINK_STRATEGY)
            args = install.parse_args(["--opencode-only"])

            message, success = install.install_spec(spec, args)

            self.assertFalse(success)
            self.assertIn("not a directory link", message)
            self.assertTrue((target / "local.md").is_file())

    def test_opencode_agents_reject_extra_or_different_hidden_file(self) -> None:
        for source_content in (None, b"source\n"):
            with self.subTest(source_content=source_content), tempfile.TemporaryDirectory() as temp_dir:
                root = Path(temp_dir)
                source = root / "source-agents"
                target = root / "home-agents"
                source.mkdir()
                target.mkdir()
                for directory in (source, target):
                    (directory / "reviewer.md").write_bytes(b"review\n")
                hidden = target / ".local-agent.md"
                hidden.write_bytes(b"local\n")
                if source_content is not None:
                    (source / hidden.name).write_bytes(source_content)
                spec = install.InstallSpec(source, target, "OpenCode agents", install.DIRECTORY_LINK_STRATEGY)

                message, success = install.install_spec(spec, install.parse_args(["--opencode-only"]))

                self.assertFalse(success, message)
                self.assertTrue(message.startswith("CONFLICT"), message)
                self.assertIsNone(install.directory_link_kind(target))
                self.assertEqual(b"local\n", hidden.read_bytes())

    def test_opencode_agent_validation_rejects_missing_instructions(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            agents = root / "agents"
            agents.mkdir()
            (agents / "empty.md").write_text(
                "---\ndescription: empty\nmode: subagent\n---\n",
                encoding="utf-8",
            )
            config = root / "opencode.json"
            config.write_text("{}\n", encoding="utf-8")

            with mock.patch.object(install, "OPENCODE_AGENTS_SOURCE", agents), mock.patch.object(
                install, "OPENCODE_CONFIG_SOURCE", config
            ):
                with self.assertRaisesRegex(SystemExit, "missing instructions"):
                    install.plan_installs(install.parse_args(["--opencode-only"]))

    def test_skill_is_rejected_for_config_only(self) -> None:
        with mock.patch("sys.stderr", new=io.StringIO()):
            with self.assertRaises(SystemExit):
                install.parse_args(["--config-only", "--skill", "git-commit"])

    def test_verify_test_db_install_selects_private_config_initializer(self) -> None:
        args = install.parse_args(["--skill", "verify-test-db", "--dry-run"])

        initializers = install.selected_skill_initializers(args)

        self.assertEqual(
            [install.SKILLS_DIR / "verify-test-db" / "scripts" / "init_config.py"],
            initializers,
        )

    def test_gitlab_install_selects_private_credentials_initializer(self) -> None:
        args = install.parse_args(["--skill", "gitlab-run-pipeline", "--dry-run"])

        initializers = install.selected_skill_initializers(args)

        self.assertEqual(
            [install.SKILLS_DIR / "gitlab-run-pipeline" / "scripts" / "init_config.py"],
            initializers,
        )

    def test_rules_and_agents_only_skip_skill_initializers(self) -> None:
        for argv in (["--rules-only"], ["--agents-only"]):
            with self.subTest(argv=argv):
                args = install.parse_args(argv)
                self.assertEqual([], install.selected_skill_initializers(args))

    def test_dry_run_is_forwarded_to_skill_initializer(self) -> None:
        initializer = install.SKILLS_DIR / "verify-test-db" / "scripts" / "init_config.py"
        args = install.parse_args(["--skill", "verify-test-db", "--dry-run"])
        completed = mock.Mock(returncode=0)

        with mock.patch.object(install.subprocess, "run", return_value=completed) as run:
            success = install.run_skill_initializer(initializer, args)

        self.assertTrue(success)
        run.assert_called_once_with([sys.executable, str(initializer), "--dry-run"])


class WindowsFileCopyTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "source.json"
        self.source.write_bytes(b'{"model":"managed"}\r\n')
        self.target = self.root / "home" / "opencode.json"
        self.receipt = self.target.with_name(".opencode.json.agent-toolkit.json")
        self.spec = install.InstallSpec(
            self.source, self.target, "OpenCode config", install.FILE_LINK_STRATEGY
        )
        self.args = install.parse_args(["--opencode-only"])
        patches = [
            mock.patch.object(install, "is_windows", return_value=True),
            mock.patch.dict(os.environ, {"AGENT_TOOLKIT_BACKUP_DIR": str(self.root / "backups")}),
        ]
        if os.name != "nt":
            patches.extend([
                mock.patch.object(install, "secure_private_file"),
                mock.patch.object(install, "copy_windows_acl"),
            ])
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_copy_lifecycle_protects_local_edits_without_symlink_privileges(self):
        with mock.patch.object(
            Path, "symlink_to", side_effect=OSError(1314, "symlink privilege unavailable")
        ) as symlink:
            message, success = install.install_spec(self.spec, self.args)
            self.assertTrue(success, message)
            self.assertFalse(self.target.is_symlink())
            self.assertEqual(self.source.read_bytes(), self.target.read_bytes())

            message, success = install.install_spec(self.spec, self.args)
            self.assertTrue(success, message)
            self.assertTrue(message.startswith("OK"), message)

            previous = self.target.read_bytes()
            self.source.write_bytes(b'{"model":"updated"}\n')
            message, success = install.install_spec(self.spec, self.args)
            self.assertTrue(success, message)
            self.assertTrue(message.startswith("UPDATE"), message)
            self.assertEqual(self.source.read_bytes(), self.target.read_bytes())
            backups = list((self.root / "backups" / "opencode").iterdir())
            self.assertEqual([previous], [path.read_bytes() for path in backups])

            self.target.write_bytes(b'{"model":"local"}\n')
            receipt_before = self.receipt.read_bytes()
            args = install.parse_args(["--opencode-only", "--replace-managed"])
            message, success = install.install_spec(self.spec, args)
            self.assertFalse(success, message)
            self.assertIn("modified locally", message)
            self.assertEqual(b'{"model":"local"}\n', self.target.read_bytes())
            self.assertEqual(receipt_before, self.receipt.read_bytes())
            symlink.assert_not_called()

    def test_copy_rejects_unmanaged_files_and_invalid_receipts(self):
        self.target.parent.mkdir()
        self.target.write_bytes(b'{"model":"local"}\n')
        for receipt_content in (None, "invalid json", '{"managed_by":"someone-else"}'):
            with self.subTest(receipt=receipt_content):
                if receipt_content is not None:
                    self.receipt.write_text(receipt_content, encoding="utf-8")
                message, success = install.install_spec(self.spec, self.args)
                self.assertFalse(success, message)
                self.assertTrue(message.startswith("CONFLICT"), message)
                self.assertEqual(b'{"model":"local"}\n', self.target.read_bytes())
                if receipt_content is None:
                    self.assertFalse(self.receipt.exists())
                else:
                    self.assertEqual(receipt_content, self.receipt.read_text(encoding="utf-8"))
        self.assertFalse((self.root / "backups").exists())

    def test_copy_dry_run_does_not_create_or_update_files(self):
        args = install.parse_args(["--opencode-only", "--dry-run"])
        message, success = install.install_spec(self.spec, args)
        self.assertTrue(success, message)
        self.assertFalse(self.target.parent.exists())

        self.target.parent.mkdir()
        self.target.write_bytes(self.source.read_bytes())
        message, success = install.install_spec(self.spec, args)
        self.assertTrue(success, message)
        self.assertIn("ADOPT", message)
        self.assertFalse(self.receipt.exists())
        self.assertFalse((self.root / "backups").exists())

        message, success = install.install_spec(self.spec, self.args)
        self.assertTrue(success, message)
        self.source.write_bytes(b'{"model":"updated"}\n')
        before = {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        message, success = install.install_spec(self.spec, args)
        self.assertTrue(success, message)
        self.assertIn("UPDATE", message)
        after = {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        self.assertEqual(before, after)

    def test_receipt_write_failure_restores_original_config(self):
        for action in ("create", "adopt", "update"):
            with self.subTest(action=action):
                target = self.root / action / "opencode.json"
                receipt = target.with_name(".opencode.json.agent-toolkit.json")
                spec = install.InstallSpec(self.source, target, "OpenCode config", install.FILE_LINK_STRATEGY)
                if action != "create":
                    target.parent.mkdir()
                    target.write_bytes(self.source.read_bytes())
                if action == "update":
                    message, success = install.install_spec(spec, self.args)
                    self.assertTrue(success, message)
                    self.source.write_bytes(b'{"model":"updated"}\n')
                original = target.read_bytes() if target.exists() else None
                original_receipt = receipt.read_bytes() if receipt.exists() else None
                with mock.patch.object(install, "atomic_write_text", side_effect=OSError("receipt write failed")):
                    message, success = install.install_spec(spec, self.args)
                self.assertFalse(success, message)
                self.assertIn("receipt write failed", message)
                self.assertEqual(original, target.read_bytes() if target.exists() else None)
                self.assertEqual(original_receipt, receipt.read_bytes() if receipt.exists() else None)


class InstructionsInstallTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.source = self.directory / "toolkit" / "instructions"
        self.legacy = self.directory / "toolkit" / "codex" / "instructions"
        self.source.mkdir(parents=True)
        self.general = self.source / "general.md"
        self.work = self.source / "work.md"
        self.general.write_text("# 通用\n\n通用规则\n", encoding="utf-8")
        self.work.write_text("# 工作\n\n工作规则\n", encoding="utf-8")
        self.home = self.directory / "codex-home"
        self.home.mkdir()
        patcher = mock.patch.multiple(
            install,
            TOOLKIT_ROOT=self.directory / "toolkit",
            INSTRUCTIONS_SOURCE=self.source,
            LEGACY_INSTRUCTIONS_SOURCE=self.legacy,
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def spec(self, *sources: Path):
        return install.InstallSpec(
            self.source,
            self.home / "AGENTS.md",
            "Codex instructions",
            install.INSTRUCTIONS_STRATEGY,
            sources or (self.general, self.work),
        )

    def run_spec(self, spec, *extra: str):
        return install.install_spec(spec, install.parse_args(["--profile", "work", *extra]))

    def test_create_combines_general_before_work_and_is_idempotent(self):
        spec = self.spec()
        message, success = self.run_spec(spec)
        self.assertTrue(success, message)
        self.assertIn("CREATE", message)
        text = spec.target.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("<!-- Managed by agent-toolkit."))
        self.assertLess(text.index("通用规则"), text.index("工作规则"))
        self.assertEqual("managed", install.instructions_state(text))
        message, success = self.run_spec(spec)
        self.assertTrue(success)
        self.assertIn("OK", message)

    def test_general_profile_content_has_no_work_rules(self):
        spec = self.spec(self.general)
        self.run_spec(spec)
        text = spec.target.read_text(encoding="utf-8")
        self.assertIn("通用规则", text)
        self.assertNotIn("工作规则", text)

    def test_dry_run_does_not_write(self):
        message, success = self.run_spec(self.spec(), "--dry-run")
        self.assertTrue(success)
        self.assertIn("CREATE", message)
        self.assertFalse((self.home / "AGENTS.md").exists())

    def test_source_change_updates_managed_file(self):
        spec = self.spec()
        self.run_spec(spec)
        self.work.write_text("# 工作\n\n新工作规则\n", encoding="utf-8")
        message, success = self.run_spec(spec)
        self.assertTrue(success)
        self.assertIn("UPDATE", message)
        self.assertIn("新工作规则", spec.target.read_text(encoding="utf-8"))

    def test_switching_profile_rewrites_managed_file(self):
        spec = self.spec()
        self.run_spec(spec)
        message, success = self.run_spec(self.spec(self.general))
        self.assertTrue(success)
        self.assertIn("UPDATE", message)
        self.assertNotIn("工作规则", spec.target.read_text(encoding="utf-8"))

    def test_unmanaged_file_is_preserved(self):
        target = self.home / "AGENTS.md"
        target.write_text("本机规则\n", encoding="utf-8")
        message, success = self.run_spec(self.spec())
        self.assertFalse(success)
        self.assertIn("is not managed", message)
        self.assertEqual("本机规则\n", target.read_text(encoding="utf-8"))

    def test_local_edit_of_managed_file_is_preserved(self):
        spec = self.spec()
        self.run_spec(spec)
        edited = spec.target.read_text(encoding="utf-8") + "本机补充\n"
        spec.target.write_text(edited, encoding="utf-8")
        self.work.write_text("# 工作\n\n新工作规则\n", encoding="utf-8")
        message, success = self.run_spec(spec)
        self.assertFalse(success)
        self.assertIn("modified locally", message)
        self.assertEqual(edited, spec.target.read_text(encoding="utf-8"))

    def test_crlf_managed_file_is_recognized(self):
        spec = self.spec()
        rendered = install.render_instructions(spec.sources)
        spec.target.write_bytes(rendered.replace("\n", "\r\n").encode("utf-8"))
        message, success = self.run_spec(spec)
        self.assertTrue(success, message)
        self.assertIn("OK", message)

    def test_directory_target_is_rejected(self):
        (self.home / "AGENTS.md").mkdir()
        message, success = self.run_spec(self.spec())
        self.assertFalse(success)
        self.assertIn("not a regular file", message)

    @unittest.skipIf(os.name == "nt", "requires file symlink creation")
    def test_link_to_old_source_migrates_to_generated_file(self):
        spec = self.spec()
        spec.target.symlink_to(self.work)
        message, success = self.run_spec(spec, "--dry-run")
        self.assertTrue(success)
        self.assertIn("MIGRATE", message)
        self.assertTrue(spec.target.is_symlink())
        message, success = self.run_spec(spec)
        self.assertTrue(success, message)
        self.assertFalse(spec.target.is_symlink())
        self.assertEqual("# 工作\n\n工作规则\n", self.work.read_text(encoding="utf-8"))
        self.assertEqual("managed", install.instructions_state(spec.target.read_text(encoding="utf-8")))

    @unittest.skipIf(os.name == "nt", "requires file symlink creation")
    def test_dangling_link_to_legacy_location_migrates(self):
        spec = self.spec()
        spec.target.symlink_to(self.legacy / "work.md")
        self.assertFalse(spec.target.exists())
        message, success = self.run_spec(spec)
        self.assertTrue(success, message)
        self.assertIn("MIGRATE", message)
        self.assertFalse(spec.target.is_symlink())
        self.assertIn("工作规则", spec.target.read_text(encoding="utf-8"))

    @unittest.skipIf(os.name == "nt", "requires file symlink creation")
    def test_unknown_link_is_rejected(self):
        other = self.directory / "other.md"
        other.write_text("其他\n", encoding="utf-8")
        spec = self.spec()
        spec.target.symlink_to(other)
        message, success = self.run_spec(spec)
        self.assertFalse(success)
        self.assertIn("CONFLICT", message)
        self.assertTrue(spec.target.is_symlink())


@unittest.skipIf(os.name == "nt", "status line settings are not managed on Windows")
class ClaudeSettingsInstallTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name) / ".claude"
        self.ccline_home = self.home / "ccline"
        self.ccline_home.mkdir(parents=True)
        self.settings = self.home / "settings.json"
        patcher = mock.patch.multiple(
            install, CLAUDE_HOME=self.home, CCLINE_HOME=self.ccline_home, CLAUDE_SETTINGS=self.settings
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        root = install.CLAUDE_SETTINGS_SOURCE
        self.general_fragment = json.loads((root / "settings.json").read_text(encoding="utf-8"))
        self.work_fragment = json.loads((root / "settings.work.json").read_text(encoding="utf-8"))
        self.spec = self.make_spec(root / "settings.json")

    def make_spec(self, *sources: Path):
        return install.InstallSpec(
            install.CLAUDE_SETTINGS_SOURCE, self.settings, "Claude Code settings",
            install.JSON_SETTINGS_MERGE_STRATEGY, sources,
        )

    def install_binary(self, version: str = "2.0.0") -> None:
        binary = self.ccline_home / "ccline"
        binary.write_text(f"#!/bin/sh\necho 'ccline {version}'\n", encoding="utf-8")
        binary.chmod(0o755)

    def run_spec(self, spec=None, *extra: str):
        return install.install_spec(spec or self.spec, install.parse_args(["--profile", "general", *extra]))

    def read(self) -> dict:
        return json.loads(self.settings.read_text(encoding="utf-8"))

    def test_merges_general_fragment_and_preserves_local_settings(self):
        self.install_binary()
        original = {
            "$schema": "x", "theme": "dark",
            "permissions": {"allow": ["Read(//local/**)", "Bash(git status)"], "deny": ["Read(//secret)"]},
        }
        self.settings.write_text(json.dumps(original), encoding="utf-8")
        self.settings.chmod(0o644)
        message, success = self.run_spec()
        self.assertTrue(success, message)
        self.assertIn("UPDATE", message)
        merged = self.read()
        allow = merged["permissions"]["allow"]
        self.assertEqual(["Read(//local/**)", "Bash(git status)"], allow[:2])
        self.assertEqual(1, allow.count("Bash(git status)"))
        self.assertTrue(set(self.general_fragment["permissions"]["allow"]) <= set(allow))
        self.assertEqual("Read(//secret)", merged["permissions"]["deny"][0])
        self.assertTrue(set(self.general_fragment["permissions"]["deny"]) <= set(merged["permissions"]["deny"]))
        self.assertEqual(self.general_fragment["statusLine"], merged["statusLine"])
        self.assertEqual("dark", merged["theme"])
        self.assertEqual(0o644, self.settings.stat().st_mode & 0o777)
        message, success = self.run_spec()
        self.assertTrue(success)
        self.assertIn("OK", message)

    def test_work_fragment_extends_general(self):
        self.install_binary()
        root = install.CLAUDE_SETTINGS_SOURCE
        spec = self.make_spec(root / "settings.json", root / "settings.work.json")
        message, success = self.run_spec(spec)
        self.assertTrue(success, message)
        allow = self.read()["permissions"]["allow"]
        self.assertIn("Bash(sls query *)", allow)
        self.assertNotIn("Bash(sls query *)", self.general_fragment["permissions"]["allow"])

    def test_profiles_select_fragments(self):
        for profile, expected in (
            ("general", ["settings.defaults.json", "settings.json"]),
            ("work", ["settings.defaults.json", "settings.json", "settings.work.json"]),
        ):
            with self.subTest(profile=profile):
                specs = install.plan_installs(install.parse_args(["--profile", profile, "--claude-only"]))
                spec = next(s for s in specs if s.label == "Claude Code settings")
                self.assertEqual(expected, [source.name for source in spec.sources])

    def test_missing_binary_skips_only_status_lines(self):
        message, success = self.run_spec()
        self.assertTrue(success, message)
        self.assertIn(install.CCLINE_INSTALL_COMMAND, message)
        merged = self.read()
        self.assertFalse(set(install.CCLINE_STATUS_LINE_KEYS) & set(merged))
        self.assertEqual(self.general_fragment["permissions"]["allow"], merged["permissions"]["allow"])
        self.assertEqual(0o600, self.settings.stat().st_mode & 0o777)

    def test_defaults_fill_only_missing_keys(self):
        self.install_binary()
        root = install.CLAUDE_SETTINGS_SOURCE
        defaults = json.loads((root / "settings.defaults.json").read_text(encoding="utf-8"))
        spec = self.make_spec(root / "settings.defaults.json", root / "settings.json")
        local_attribution = {"commit": "local"}
        self.settings.write_text(
            json.dumps({"theme": "dark", "effortLevel": "low", "attribution": local_attribution}),
            encoding="utf-8",
        )
        message, success = self.run_spec(spec)
        self.assertTrue(success, message)
        merged = self.read()
        self.assertEqual("dark", merged["theme"])
        self.assertEqual("low", merged["effortLevel"])
        self.assertEqual("local", merged["attribution"]["commit"])
        self.assertEqual(defaults["attribution"]["pr"], merged["attribution"]["pr"])
        for key in set(defaults) - {"theme", "effortLevel", "attribution"}:
            self.assertEqual(defaults[key], merged[key], key)
        self.assertTrue(set(self.general_fragment["permissions"]["allow"]) <= set(merged["permissions"]["allow"]))
        message, success = self.run_spec(spec)
        self.assertTrue(success)
        self.assertIn("OK", message)

    def test_defaults_fill_empty_settings(self):
        root = install.CLAUDE_SETTINGS_SOURCE
        defaults = json.loads((root / "settings.defaults.json").read_text(encoding="utf-8"))
        message, success = self.run_spec(self.make_spec(root / "settings.defaults.json"))
        self.assertTrue(success, message)
        self.assertEqual(defaults, self.read())

    def test_defaults_contradicting_required_are_rejected(self):
        required = self.home / "fragment.json"
        defaults = self.home / "fragment.defaults.json"
        required.write_text(json.dumps({"theme": "dark"}), encoding="utf-8")
        defaults.write_text(json.dumps({"theme": "light"}), encoding="utf-8")
        message, success = self.run_spec(self.make_spec(defaults, required))
        self.assertFalse(success)
        self.assertIn("defaults contradict", message)
        self.assertFalse(self.settings.exists())

    def test_conflicting_value_writes_nothing(self):
        self.install_binary()
        original = json.dumps({"statusLine": {"type": "command", "command": "other"}})
        self.settings.write_text(original, encoding="utf-8")
        message, success = self.run_spec()
        self.assertFalse(success)
        self.assertIn("statusLine", message)
        self.assertEqual(original, self.settings.read_text(encoding="utf-8"))

    def test_invalid_json_or_non_object_is_a_conflict(self):
        self.install_binary()
        for content in ('{"theme": "dark",}', "[]"):
            with self.subTest(content=content):
                self.settings.write_text(content, encoding="utf-8")
                message, success = self.run_spec()
                self.assertFalse(success)
                self.assertIn("CONFLICT", message)
                self.assertEqual(content, self.settings.read_text(encoding="utf-8"))

    def test_contradicting_fragments_are_rejected(self):
        first = self.home / "a.json"
        second = self.home / "b.json"
        first.write_text(json.dumps({"theme": "dark"}), encoding="utf-8")
        second.write_text(json.dumps({"theme": "light"}), encoding="utf-8")
        message, success = self.run_spec(self.make_spec(first, second))
        self.assertFalse(success)
        self.assertIn("contradicts", message)
        self.assertFalse(self.settings.exists())

    def test_symlinked_settings_is_a_conflict(self):
        self.install_binary()
        real = self.home / "real-settings.json"
        real.write_text("{}", encoding="utf-8")
        self.settings.symlink_to(real)
        message, success = self.run_spec()
        self.assertFalse(success)
        self.assertIn("not a regular file", message)
        self.assertEqual("{}", real.read_text(encoding="utf-8"))

    def test_dry_run_does_not_write(self):
        self.install_binary()
        message, success = self.run_spec(None, "--dry-run")
        self.assertTrue(success)
        self.assertIn("CREATE", message)
        self.assertFalse(self.settings.exists())

    def test_supported_versions_have_no_version_note(self):
        for version in ("2.0.0", "2.0.1", "2.1.0", "3.0.0", "10.0.0"):
            with self.subTest(version=version):
                self.install_binary(version)
                message, success = self.run_spec()
                self.assertTrue(success, message)
                self.assertNotIn("NOTE:", message)
                self.assertEqual(self.general_fragment["statusLine"], self.read()["statusLine"])

    def test_old_or_unknown_version_is_reported_but_not_fatal(self):
        for version in ("1.9.0", "unknown"):
            with self.subTest(version=version):
                self.install_binary(version)
                message, success = self.run_spec()
                self.assertTrue(success, message)
                self.assertIn(f"ccline {version}; expected >= 2.0.0", message)
                self.assertEqual(self.general_fragment["statusLine"], self.read()["statusLine"])

    def test_config_is_linked_and_adoption_backs_up_under_ccline(self):
        specs = install.plan_installs(install.parse_args(["--profile", "general", "--claude-only"]))
        spec = next(s for s in specs if s.label == "ccline config")
        self.assertEqual(install.CCLINE_SOURCE / "config.toml", spec.source)
        self.assertEqual(self.ccline_home / "config.toml", spec.target)
        self.assertEqual(install.FILE_LINK_STRATEGY, spec.strategy)
        spec.target.write_bytes(spec.source.read_bytes())
        backups = Path(self.home.parent) / "backups"
        with mock.patch.dict(os.environ, {"AGENT_TOOLKIT_BACKUP_DIR": str(backups)}):
            message, success = install.install_spec(spec, install.parse_args(["--profile", "general"]))
        self.assertTrue(success, message)
        self.assertIn("ADOPT", message)
        self.assertTrue(spec.target.is_symlink())
        self.assertEqual(1, len(list((backups / "ccline").iterdir())))

    def test_claude_settings_components_follow_claude_scope(self):
        labels = {"ccline config", "Claude Code settings"}
        for mode in ([], ["--claude-only"]):
            specs = install.plan_installs(install.parse_args(["--profile", "general", *mode]))
            self.assertTrue(labels <= {s.label for s in specs})
        for mode in ("--codex-only", "--opencode-only", "--rules-only"):
            specs = install.plan_installs(install.parse_args(["--profile", "general", mode]))
            self.assertFalse(labels & {s.label for s in specs})


class ProfileTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.state = self.directory / "machine" / "install-profile.json"
        self.legacy = self.directory / "checkout" / ".local" / "install-profile.json"
        patcher = mock.patch.multiple(
            install, PROFILE_STATE=self.state, LEGACY_PROFILE_STATE=self.legacy
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_first_install_requires_choice_before_writes(self):
        with mock.patch.object(sys, "argv", ["install.py"]), mock.patch.object(install, "install_spec") as write:
            with self.assertRaisesRegex(SystemExit, "Choose an installation profile"):
                install.main()
            write.assert_not_called()
        self.assertFalse(self.state.exists())

    def test_general_excludes_work_skills_rules_and_initializers(self):
        args = install.parse_args(["--profile", "general"])
        specs = install.plan_installs(args)
        rules = {s.source.name for s in specs if s.label == "Codex rule"}
        self.assertEqual({"git-commit.rules", "github-readonly.rules"}, rules)
        skills = {s.source.name for s in specs if s.label == "Codex skill"}
        self.assertIn("git-commit", skills)
        self.assertIn("feature-delivery", skills)
        self.assertNotIn("work-feature-delivery", skills)
        self.assertNotIn("verify-test-db", skills)
        self.assertNotIn("tapd-story", skills)
        self.assertNotIn("nacos-config-query", skills)
        self.assertEqual([], install.selected_skill_initializers(args))

    def test_rules_only_obeys_general_profile(self):
        specs = install.plan_installs(install.parse_args(["--profile", "general", "--rules-only"]))
        self.assertEqual({"git-commit.rules", "github-readonly.rules"}, {s.source.name for s in specs})

    def test_claude_only_general_has_no_codex_or_work_components(self):
        args = install.parse_args(["--profile", "general", "--claude-only"])
        specs = install.plan_installs(args)
        expected_labels = {
            "Claude Code skill", "Claude Code agents", "Claude Code instructions",
            "ccline config", "Claude Code settings", "Claude Code Playwright MCP config",
        }
        if not install.is_windows():
            expected_labels |= {"Grok Bot hook script", "Claude Code Grok Bot hooks"}
        self.assertEqual(expected_labels, {s.label for s in specs})
        skills = {spec.source.name for spec in specs if spec.label == "Claude Code skill"}
        self.assertIn("feature-delivery", skills)
        self.assertNotIn("work-feature-delivery", skills)
        self.assertNotIn("nacos-config-query", skills)
        self.assertEqual([], install.selected_skill_initializers(args))

    def test_unclassified_rule_and_invalid_category_rejected(self):
        rules = self.directory / "rules"
        rules.mkdir()
        (rules / "new.rules").write_text("# new")
        with mock.patch.object(install, "CODEX_RULES_SOURCE", rules):
            with self.assertRaisesRegex(SystemExit, "Unclassified rules: new.rules"):
                install.read_profile_manifest()
        manifest = self.directory / "manifest.json"
        data = json.loads(install.PROFILE_MANIFEST.read_text())
        data["skills"]["git-commit"] = "unknown"
        manifest.write_text(json.dumps(data))
        with mock.patch.object(install, "PROFILE_MANIFEST", manifest):
            with self.assertRaisesRegex(SystemExit, "must map names to general or work"):
                install.read_profile_manifest()

    def test_work_includes_general_and_work(self):
        general = install.plan_installs(install.parse_args(["--profile", "general"]))
        args = install.parse_args(["--profile", "work"])
        work = install.plan_installs(args)
        instructions = "Codex instructions"
        composed = {instructions, "Claude Code settings", "AGY settings"}
        self.assertTrue(
            {s for s in general if s.label not in composed}
            < {s for s in work if s.label not in composed}
        )
        for settings_label in ("Claude Code settings", "AGY settings"):
            general_settings = next(s.sources for s in general if s.label == settings_label)
            work_settings = next(s.sources for s in work if s.label == settings_label)
            self.assertEqual(general_settings, work_settings[: len(general_settings)])
            self.assertIn("settings.work.json", {source.name for source in work_settings})
        general_sources = next(s.sources for s in general if s.label == instructions)
        with tempfile.TemporaryDirectory() as temp_dir:
            work_home = install.plan_installs(
                install.parse_args(["--profile", "work", "--codex-home", temp_dir])
            )
        work_sources = next(s.sources for s in work_home if s.label == instructions)
        self.assertEqual(general_sources, work_sources[: len(general_sources)])
        self.assertIn("work.md", {source.name for source in work_sources})
        for label in ("Codex skill", "Claude Code skill"):
            skills = {spec.source.name for spec in work if spec.label == label}
            self.assertTrue({"feature-delivery", "work-feature-delivery", "nacos-config-query"} <= skills)
        self.assertEqual(2, len(install.selected_skill_initializers(args)))

    def test_default_homes_get_only_general_instructions(self):
        for profile in ("general", "work"):
            with self.subTest(profile=profile):
                specs = install.plan_installs(install.parse_args(["--profile", profile]))
                targets = {
                    s.label: (s.target, [source.name for source in s.sources])
                    for s in specs if s.strategy == install.INSTRUCTIONS_STRATEGY
                }
                self.assertEqual(
                    {
                        "Codex instructions": (install.DEFAULT_CODEX_HOME / "AGENTS.md", ["general.md"]),
                        "Claude Code instructions": (install.CLAUDE_HOME / "CLAUDE.md", ["general.md"]),
                        "AGY instructions": (install.AGY_HOME / "GEMINI.md", ["general.md"]),
                    },
                    targets,
                )

    def test_custom_codex_home_instructions_follow_profile_with_general_first(self):
        for profile, expected in (
            ("general", ["general.md"]),
            ("work", ["general.md", "work.md"]),
        ):
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as temp_dir:
                args = install.parse_args(["--profile", profile, "--codex-only", "--codex-home", temp_dir])
                specs = install.plan_installs(args, Path(temp_dir))
                instructions = [s for s in specs if s.label == "Codex instructions"]
                self.assertEqual(1, len(instructions))
                self.assertEqual(Path(temp_dir) / "AGENTS.md", instructions[0].target)
                self.assertEqual(expected, [source.name for source in instructions[0].sources])

    def test_claude_agents_are_linked_for_full_and_claude_only_installs(self):
        for mode in ([], ["--claude-only"]):
            with self.subTest(mode=mode):
                specs = install.plan_installs(install.parse_args(["--profile", "general", *mode]))
                agents = [s for s in specs if s.label == "Claude Code agents"]
                self.assertEqual(1, len(agents))
                self.assertEqual(install.CLAUDE_AGENTS_SOURCE, agents[0].source)
                self.assertEqual(install.CLAUDE_HOME / "agents", agents[0].target)
                self.assertEqual(install.DIRECTORY_LINK_STRATEGY, agents[0].strategy)
        for mode in ("--codex-only", "--rules-only", "--agents-only", "--config-only", "--opencode-only"):
            with self.subTest(mode=mode):
                specs = install.plan_installs(install.parse_args(["--profile", "general", mode]))
                self.assertFalse([s for s in specs if s.label.startswith("Claude Code")])

    def test_claude_playwright_mcp_follows_claude_scope(self):
        label = "Claude Code Playwright MCP config"
        for mode in ([], ["--claude-only"]):
            with self.subTest(mode=mode):
                specs = install.plan_installs(install.parse_args(["--profile", "general", *mode]))
                mcp = [s for s in specs if s.label == label]
                self.assertEqual(1, len(mcp))
                self.assertEqual(install.CLAUDE_MCP_CONFIG, mcp[0].target)
                self.assertEqual(install.JSON_MCP_MERGE_STRATEGY, mcp[0].strategy)
        for mode in ("--codex-only", "--rules-only", "--agents-only", "--config-only", "--opencode-only", "--agy-only"):
            with self.subTest(mode=mode):
                specs = install.plan_installs(install.parse_args(["--profile", "general", mode]))
                self.assertFalse([s for s in specs if s.label == label])

    def test_claude_playwright_mcp_merges_into_claude_json_and_denies_unsafe_tool(self):
        target = self.directory / ".claude.json"
        spec = install.InstallSpec(
            install.CLAUDE_PLAYWRIGHT_CONFIG_SOURCE, target,
            "Claude Code Playwright MCP config", install.JSON_MCP_MERGE_STRATEGY,
        )
        args = install.parse_args(["--profile", "general", "--claude-only"])
        state = {"numStartups": 3, "projects": {"/repo": {"allowedTools": []}},
                 "mcpServers": {"context7": {"type": "http", "url": "https://example.com/mcp"}}}
        target.write_text(json.dumps(state), encoding="utf-8")

        message, success = install.install_spec(spec, install.parse_args(["--profile", "general", "--claude-only", "--dry-run"]))
        self.assertTrue(success)
        self.assertEqual(state, json.loads(target.read_text(encoding="utf-8")))

        message, success = install.install_spec(spec, args)
        self.assertTrue(success, message)
        data = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(3, data["numStartups"])
        self.assertEqual(state["projects"], data["projects"])
        self.assertEqual(state["mcpServers"]["context7"], data["mcpServers"]["context7"])
        playwright = data["mcpServers"]["playwright"]
        self.assertEqual("stdio", playwright["type"])
        self.assertEqual(
            ["-y", "@playwright/mcp@0.0.83", "--user-data-dir",
             str(Path.home() / ".local" / "share" / "playwright-profile")],
            playwright["args"],
        )
        self.assertEqual(
            str(Path.home() / ".local" / "share" / "playwright-mcp" / "npm-cache"),
            playwright["env"]["npm_config_cache"],
        )
        message, success = install.install_spec(spec, args)
        self.assertTrue(success)
        self.assertTrue(message.startswith("OK"))

        fragment = json.loads((install.CLAUDE_SETTINGS_SOURCE / "settings.json").read_text(encoding="utf-8"))
        self.assertIn("mcp__playwright__browser_run_code_unsafe", fragment["permissions"]["deny"])

    def test_claude_agent_validation_requires_guard_and_hooks(self):
        agents = self.directory / "claude-agents"
        (agents / "hooks").mkdir(parents=True)
        (agents / "reviewer.md").write_text("---\nname: reviewer\ndescription: x\n---\n\nbody\n")
        with mock.patch.multiple(
            install, CLAUDE_AGENTS_SOURCE=agents, CLAUDE_AGENT_GUARD=agents / "hooks" / "bash_guard.py"
        ):
            with self.assertRaisesRegex(SystemExit, "Bash guard does not exist"):
                install.available_claude_agents()
            (agents / "hooks" / "bash_guard.py").write_text("")
            with self.assertRaisesRegex(SystemExit, "missing required fields: hooks"):
                install.available_claude_agents()

    def test_instructions_skipped_for_component_only_modes(self):
        for mode in ("--rules-only", "--agents-only", "--config-only", "--opencode-only", "--claude-only"):
            with self.subTest(mode=mode):
                specs = install.plan_installs(install.parse_args(["--profile", "work", mode]))
                self.assertFalse([s for s in specs if s.label == "Codex instructions"])
                if mode != "--claude-only":
                    self.assertFalse([s for s in specs if s.label == "Claude Code instructions"])
        specs = install.plan_installs(install.parse_args(["--profile", "work", "--codex-only"]))
        self.assertTrue([s for s in specs if s.label == "Codex instructions"])

    def test_unclassified_instructions_rejected(self):
        instructions = self.directory / "instructions"
        instructions.mkdir()
        (instructions / "general.md").write_text("# general\n")
        (instructions / "extra.md").write_text("# extra\n")
        with mock.patch.object(install, "INSTRUCTIONS_SOURCE", instructions):
            with self.assertRaisesRegex(SystemExit, "Unclassified instructions: extra.md"):
                install.read_profile_manifest()

    def test_explicit_skill_cannot_bypass_profile(self):
        for skill in ("verify-test-db", "nacos-config-query"):
            with self.subTest(skill=skill):
                args = install.parse_args(["--profile", "general", "--skill", skill])
                with self.assertRaisesRegex(SystemExit, "outside general profile"):
                    install.plan_installs(args)

    def test_saved_profile_reused_and_explicit_profile_wins(self):
        install.save_profile("general")
        self.assertEqual("general", install.resolve_profile(install.parse_args([])))
        self.assertEqual("work", install.resolve_profile(install.parse_args(["--profile", "work"])))

    def test_legacy_profile_is_read_without_writing_machine_record(self):
        self.legacy.parent.mkdir(parents=True)
        original = '{"schema_version":1,"profile":"general"}\n'
        self.legacy.write_text(original)

        self.assertEqual("general", install.resolve_profile(install.parse_args([])))
        self.assertFalse(self.state.parent.exists())
        self.assertEqual(original, self.legacy.read_text())

    def test_machine_profile_wins_over_different_checkout_records(self):
        install.save_profile("general")
        for checkout in ("checkout-a", "checkout-b"):
            with self.subTest(checkout=checkout):
                legacy = self.directory / checkout / ".local" / "install-profile.json"
                legacy.parent.mkdir(parents=True)
                legacy.write_text('{"schema_version":1,"profile":"work"}')
                with mock.patch.object(install, "LEGACY_PROFILE_STATE", legacy):
                    self.assertEqual("general", install.resolve_profile(install.parse_args([])))
                    self.assertEqual("work", install.resolve_profile(install.parse_args(["--profile", "work"])))

    def test_corrupt_state_fails_closed(self):
        self.legacy.parent.mkdir(parents=True)
        self.legacy.write_text('{"schema_version":1,"profile":"work"}')
        self.state.parent.mkdir()
        for content in (
            "not-json", "[]", '{"schema_version":true,"profile":"general"}',
            '{"schema_version":2,"profile":"general"}',
            '{"schema_version":1,"profile":"typo"}',
        ):
            with self.subTest(content=content):
                self.state.write_text(content)
                with self.assertRaises(SystemExit) as raised:
                    install.resolve_profile(install.parse_args([]))
                self.assertIn(str(self.state), str(raised.exception))
                self.assertEqual("general", install.resolve_profile(install.parse_args(["--profile", "general"])))

    def test_corrupt_legacy_record_is_reported_when_machine_record_missing(self):
        self.legacy.parent.mkdir(parents=True)
        self.legacy.write_text('{"schema_version":1,"profile":"typo"}')
        with self.assertRaisesRegex(SystemExit, "invalid saved profile") as raised:
            install.resolve_profile(install.parse_args([]))
        self.assertIn(str(self.legacy), str(raised.exception))
        self.assertFalse(self.state.exists())

    def test_machine_record_access_errors_do_not_fall_back_to_legacy(self):
        self.legacy.parent.mkdir(parents=True)
        self.legacy.write_text('{"schema_version":1,"profile":"work"}')
        original_lstat = Path.lstat
        for error in (PermissionError("permission denied"), OSError("I/O failure")):
            def lstat(path, *args, **kwargs):
                if path == self.state:
                    raise error
                return original_lstat(path, *args, **kwargs)

            with self.subTest(error=type(error).__name__), mock.patch.object(Path, "lstat", lstat):
                with self.assertRaises(SystemExit) as raised:
                    install.resolve_profile(install.parse_args([]))
                self.assertIn(str(self.state), str(raised.exception))
                self.assertIn(str(error), str(raised.exception))

    def test_unclassified_skill_rejected_even_for_rules_only(self):
        skills = self.directory / "skills"
        new = skills / "new-skill"
        new.mkdir(parents=True)
        (new / "SKILL.md").write_text("new skill")
        with mock.patch.object(install, "SKILLS_DIR", skills):
            with self.assertRaisesRegex(SystemExit, "Unclassified skills: new-skill"):
                install.plan_installs(install.parse_args(["--profile", "general", "--rules-only"]))

    def test_dry_run_does_not_save_profile(self):
        with mock.patch.object(sys, "argv", ["install.py", "--profile", "general", "--dry-run"]), mock.patch.object(install, "install_spec", return_value=("OK", True)), mock.patch("sys.stdout", new=io.StringIO()):
            self.assertEqual(0, install.main())
        self.assertFalse(self.state.exists())

    def test_legacy_dry_run_does_not_migrate_or_modify_records(self):
        self.legacy.parent.mkdir(parents=True)
        original = '{"schema_version":1,"profile":"general"}\n'
        self.legacy.write_text(original)
        with mock.patch.object(sys, "argv", ["install.py", "--dry-run"]), mock.patch.object(install, "install_spec", return_value=("OK", True)), mock.patch("sys.stdout", new=io.StringIO()):
            self.assertEqual(0, install.main())
        self.assertFalse(self.state.parent.exists())
        self.assertEqual(original, self.legacy.read_text())

    def test_legacy_record_migrates_only_after_success(self):
        self.legacy.parent.mkdir(parents=True)
        original = '{"schema_version":1,"profile":"general"}\n'
        self.legacy.write_text(original)
        for success in (False, True):
            with self.subTest(success=success), mock.patch.object(sys, "argv", ["install.py"]), mock.patch.object(install, "install_spec", return_value=("OK" if success else "CONFLICT", success)), mock.patch("sys.stdout", new=io.StringIO()), mock.patch("sys.stderr", new=io.StringIO()):
                self.assertEqual(0 if success else 1, install.main())
                self.assertEqual(success, self.state.exists())
                self.assertEqual(original, self.legacy.read_text())
        self.assertEqual({"schema_version": 1, "profile": "general"}, json.loads(self.state.read_text()))
        with mock.patch.object(install, "LEGACY_PROFILE_STATE", self.directory / "another-checkout" / "profile.json"):
            self.assertEqual("general", install.resolve_profile(install.parse_args([])))

    def test_existing_machine_record_is_unchanged_by_dry_run(self):
        install.save_profile("general")
        original = self.state.read_bytes()
        with mock.patch.object(sys, "argv", ["install.py", "--profile", "work", "--dry-run"]), mock.patch.object(install, "install_spec", return_value=("OK", True)), mock.patch.object(install, "run_skill_initializer", return_value=True), mock.patch("sys.stdout", new=io.StringIO()):
            self.assertEqual(0, install.main())
        self.assertEqual(original, self.state.read_bytes())

    def test_failure_does_not_replace_saved_profile(self):
        install.save_profile("general")
        with mock.patch.object(sys, "argv", ["install.py", "--profile", "work"]), mock.patch.object(install, "install_spec", return_value=("CONFLICT", False)), mock.patch("sys.stdout", new=io.StringIO()), mock.patch("sys.stderr", new=io.StringIO()):
            self.assertEqual(1, install.main())
        self.assertEqual("general", install.resolve_profile(install.parse_args([])))

    def test_success_remembers_profile(self):
        with mock.patch.object(sys, "argv", ["install.py", "--profile", "general"]), mock.patch.object(install, "install_spec", return_value=("OK", True)), mock.patch("sys.stdout", new=io.StringIO()):
            self.assertEqual(0, install.main())
        self.assertEqual("general", install.resolve_profile(install.parse_args([])))


class AgyInstallTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.temp = Path(temporary.name)
        self.state = self.temp / "profile.json"
        self.state.write_text(json.dumps({"schema_version": 1, "profile": "work"}))
        self.agy_home = self.temp / "gemini-config"
        self.agy_mcp = self.agy_home / "mcp_config.json"
        self.agy_hooks = self.agy_home / "hooks.json"
        self.agy_settings = self.temp / "antigravity-cli" / "settings.json"
        self.agy_powerline_dir = self.temp / "agy-powerline"
        self.agy_powerline_runtime = self.agy_powerline_dir / "statusline.js"
        self.agy_powerline_meta = self.agy_powerline_dir / "install.json"
        self.agy_powerline_tps = self.agy_powerline_dir / "tps.js"
        self.codex_skills = self.temp / "agents-skills"
        self.grok_hooks = self.temp / "grok-hooks" / "grokbot-notify.json"
        self.hook_target = self.temp / "local-hooks" / "notify_grokbot.py"
        self.agy_sandbox_hook_target = self.temp / "local-hooks" / "agy_sandbox_bypass.py"
        patcher = mock.patch.multiple(
            install,
            PROFILE_STATE=self.state,
            LEGACY_PROFILE_STATE=self.temp / "legacy-profile.json",
            AGY_HOME=self.agy_home,
            AGY_MCP_CONFIG=self.agy_mcp,
            AGY_HOOKS_CONFIG=self.agy_hooks,
            AGY_SETTINGS=self.agy_settings,
            AGY_POWERLINE_DIR=self.agy_powerline_dir,
            AGY_POWERLINE_RUNTIME=self.agy_powerline_runtime,
            AGY_POWERLINE_META=self.agy_powerline_meta,
            AGY_POWERLINE_TPS_TARGET=self.agy_powerline_tps,
            GROK_HOOKS_CONFIG=self.grok_hooks,
            GROKBOT_HOOK_TARGET=self.hook_target,
            AGY_SANDBOX_HOOK_TARGET=self.agy_sandbox_hook_target,
            CODEX_SKILLS_TARGET=self.codex_skills,
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_agy_only_cannot_combine_with_codex_home(self) -> None:
        with self.assertRaises(SystemExit), mock.patch("sys.stderr", new=io.StringIO()):
            install.parse_args(["--agy-only", "--codex-home", str(self.temp)])

    def test_agy_only_plans_only_agy_and_shared_skills(self) -> None:
        args = install.parse_args(["--agy-only", "--profile", "work"])
        specs = install.plan_installs(args)
        labels = {spec.label for spec in specs}
        expected = {
            "Codex skill",
            "AGY agents",
            "AGY instructions",
            "AGY Playwright MCP config",
            "AGY settings",
        }
        if not install.is_windows():
            expected |= {
                "Grok Bot hook script",
                "AGY Grok Bot hooks",
                "AGY sandbox bypass hook script",
                "AGY sandbox bypass hooks",
            }
        self.assertEqual(expected, labels)
        instructions_spec = next(s for s in specs if s.label == "AGY instructions")
        self.assertEqual(self.agy_home / "GEMINI.md", instructions_spec.target)
        self.assertEqual(("general.md",), tuple(p.name for p in instructions_spec.sources))

        agents_spec = next(s for s in specs if s.label == "AGY agents")
        self.assertEqual(self.agy_home / "agents", agents_spec.target)
        self.assertEqual(install.DIRECTORY_LINK_STRATEGY, agents_spec.strategy)

        mcp_spec = next(s for s in specs if s.label == "AGY Playwright MCP config")
        self.assertEqual(self.agy_mcp, mcp_spec.target)
        self.assertEqual(install.JSON_MCP_MERGE_STRATEGY, mcp_spec.strategy)

    def test_agy_only_supports_skill_filter_and_respects_profile(self) -> None:
        args = install.parse_args(["--agy-only", "--profile", "general", "--skill", "git-commit"])
        specs = install.plan_installs(args)
        skill_specs = [s for s in specs if s.label == "Codex skill"]
        self.assertEqual(["git-commit"], [s.target.name for s in skill_specs])

        with self.assertRaisesRegex(SystemExit, "Skills outside general profile"):
            install.plan_installs(
                install.parse_args(["--agy-only", "--profile", "general", "--skill", "verify-test-db"])
            )

    def test_full_install_includes_agy_and_other_only_modes_exclude_agy(self) -> None:
        for profile in ("general", "work"):
            specs = install.plan_installs(install.parse_args(["--profile", profile]))
            labels = {spec.label for spec in specs}
            self.assertTrue(
                {"AGY agents", "AGY instructions", "AGY Playwright MCP config"} <= labels
            )

        for flag in ("--codex-only", "--claude-only", "--opencode-only", "--rules-only", "--agents-only", "--config-only"):
            specs = install.plan_installs(install.parse_args(["--profile", "general", flag]))
            self.assertFalse(any(spec.label.startswith("AGY ") for spec in specs), msg=flag)

    def test_agy_playwright_mcp_create_empty_merge_preserve_and_conflict(self) -> None:
        spec = install.InstallSpec(
            install.AGY_PLAYWRIGHT_CONFIG_SOURCE,
            self.agy_mcp,
            "AGY Playwright MCP config",
            install.JSON_MCP_MERGE_STRATEGY,
        )
        dry_args = install.parse_args(["--agy-only", "--dry-run"])
        message, success = install.install_spec(spec, dry_args)
        self.assertTrue(success)
        self.assertIn("CREATE", message)
        self.assertFalse(self.agy_mcp.exists())

        # Empty 0-byte mcp_config.json (default fresh AGY state)
        self.agy_home.mkdir(parents=True, exist_ok=True)
        self.agy_mcp.write_text("", encoding="utf-8")
        run_args = install.parse_args(["--agy-only"])
        message, success = install.install_spec(spec, run_args)
        self.assertTrue(success)
        self.assertIn("UPDATE", message)
        data = json.loads(self.agy_mcp.read_text(encoding="utf-8"))
        pw = data["mcpServers"]["playwright"]
        self.assertEqual("npx", pw["command"])
        self.assertIn("@playwright/mcp@0.0.83", pw["args"])
        codex_rendered = install.render_playwright_config_template(install.CODEX_PLAYWRIGHT_CONFIG_SOURCE)
        self.assertIn("@playwright/mcp@0.0.83", codex_rendered)
        expected_cache = str(Path.home() / ".local" / "share" / "playwright-mcp" / "npm-cache")
        self.assertEqual(expected_cache, pw["env"]["npm_config_cache"])

        # Re-run is OK (idempotent)
        message, success = install.install_spec(spec, run_args)
        self.assertTrue(success)
        self.assertIn("OK", message)

        # Preserves other servers and custom playwright command/args while filling cache
        custom = {
            "mcpServers": {
                "other": {"url": "https://example.com/mcp"},
                "playwright": {"command": "npx", "args": ["-y", "@playwright/mcp@latest"]},
            }
        }
        self.agy_mcp.write_text(json.dumps(custom), encoding="utf-8")
        message, success = install.install_spec(spec, run_args)
        self.assertTrue(success)
        self.assertIn("UPDATE", message)
        updated = json.loads(self.agy_mcp.read_text(encoding="utf-8"))
        self.assertEqual({"url": "https://example.com/mcp"}, updated["mcpServers"]["other"])
        self.assertEqual(["-y", "@playwright/mcp@latest"], updated["mcpServers"]["playwright"]["args"])
        self.assertEqual(expected_cache, updated["mcpServers"]["playwright"]["env"]["npm_config_cache"])

        # Conflicting npm_config_cache refuses to overwrite
        updated["mcpServers"]["playwright"]["env"]["npm_config_cache"] = "/custom/cache"
        before = json.dumps(updated)
        self.agy_mcp.write_text(before, encoding="utf-8")
        message, success = install.install_spec(spec, run_args)
        self.assertFalse(success)
        self.assertIn("CONFLICT", message)
        self.assertEqual(before, self.agy_mcp.read_text(encoding="utf-8"))

        # Invalid JSON refuses to overwrite
        self.agy_mcp.write_text("{bad json", encoding="utf-8")
        message, success = install.install_spec(spec, run_args)
        self.assertFalse(success)
        self.assertIn("CONFLICT", message)
        self.assertEqual("{bad json", self.agy_mcp.read_text(encoding="utf-8"))

    def test_available_agy_agents_validates_frontmatter(self) -> None:
        bad_dir = self.temp / "bad-agy-agents"
        bad_dir.mkdir()
        (bad_dir / "broken.md").write_text("---\nname: broken\n---\nbody\n", encoding="utf-8")
        with mock.patch.object(install, "AGY_AGENTS_SOURCE", bad_dir):
            with self.assertRaisesRegex(SystemExit, "missing required fields"):
                install.available_agy_agents()

    def test_agy_powerline_tps_managed_only_when_runtime_installed(self) -> None:
        args = install.parse_args(["--agy-only", "--profile", "general"])
        specs_without = install.plan_installs(args)
        self.assertFalse(any(s.label == "AGY Powerline TPS script" for s in specs_without))

        self.agy_powerline_dir.mkdir(parents=True)
        self.agy_powerline_runtime.write_text("// runtime\n", encoding="utf-8")
        specs_with = install.plan_installs(args)
        tps_spec = next((s for s in specs_with if s.label == "AGY Powerline TPS script"), None)
        self.assertIsNotNone(tps_spec)
        assert tps_spec is not None
        self.assertEqual(install.AGY_POWERLINE_SOURCE / "tps.js", tps_spec.source)
        self.assertEqual(self.agy_powerline_tps, tps_spec.target)
        self.assertEqual(install.FILE_LINK_STRATEGY, tps_spec.strategy)

        message, ok = install.install_spec(tps_spec, install.parse_args(["--agy-only", "--dry-run"]))
        self.assertTrue(ok)
        self.assertFalse(self.agy_powerline_tps.exists())
        self.assertIn("AGY Powerline TPS script", message)

        message, ok = install.install_spec(tps_spec, install.parse_args(["--agy-only"]))
        self.assertTrue(ok)
        self.assertTrue(self.agy_powerline_tps.exists())

        # Re-run is idempotent.
        message, ok = install.install_spec(tps_spec, install.parse_args(["--agy-only"]))
        self.assertTrue(ok)
        self.assertIn("OK", message)

        # Conflicting user file is never overwritten.
        self.agy_powerline_tps.unlink()
        self.agy_powerline_tps.write_text("// custom tps\n", encoding="utf-8")
        message, ok = install.install_spec(tps_spec, install.parse_args(["--agy-only"]))
        self.assertFalse(ok)
        self.assertIn("CONFLICT", message)
        self.assertIn("// custom tps", self.agy_powerline_tps.read_text(encoding="utf-8"))

    def test_agy_powerline_version_and_status_line(self) -> None:
        self.assertIsNone(install.agy_powerline_version())
        self.assertIn("not installed", install.agy_powerline_status_line())

        self.agy_powerline_dir.mkdir(parents=True)
        self.agy_powerline_runtime.write_text("// runtime\n", encoding="utf-8")
        # Installed without install.json reports unknown version and upgrade hint.
        unknown_status = install.agy_powerline_status_line()
        self.assertIn("version unknown", unknown_status)
        self.assertIn(f"expected >= v{install.AGY_POWERLINE_MIN_VERSION}", unknown_status)

        # Corrupted install.json is handled gracefully.
        self.agy_powerline_meta.write_text("{invalid", encoding="utf-8")
        self.assertIsNone(install.agy_powerline_version())

        # Outdated local version prompts upgrade.
        self.agy_powerline_meta.write_text(json.dumps({"version": "2.0.1"}), encoding="utf-8")
        self.assertEqual("2.0.1", install.agy_powerline_version())
        outdated_status = install.agy_powerline_status_line()
        self.assertIn("v2.0.1", outdated_status)
        self.assertIn("to upgrade", outdated_status)

        # Version meeting baseline prints clean version without upgrade prompt.
        self.agy_powerline_meta.write_text(
            json.dumps({"version": install.AGY_POWERLINE_MIN_VERSION}), encoding="utf-8"
        )
        ok_status = install.agy_powerline_status_line()
        self.assertIn(f"(v{install.AGY_POWERLINE_MIN_VERSION})", ok_status)
        self.assertNotIn("to upgrade", ok_status)

    def test_agy_settings_merge_profiles_home_expansion_and_preserves_local_keys(self) -> None:
        fake_home = self.temp / "fake-home"
        (fake_home / ".agy-powerline").mkdir(parents=True)
        # .pyenv is intentionally absent to verify optional allow mounts are omitted.
        self.agy_settings.parent.mkdir(parents=True, exist_ok=True)
        self.agy_settings.write_text(
            json.dumps(
                {
                    "model": "Gemini 4 Neon (Medium)",
                    "trustedWorkspaces": ["/tmp/demo"],
                    "permissions": {
                        "allow": ["command(custom-tool)"],
                    },
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

        with mock.patch.object(Path, "home", return_value=fake_home):
            general_specs = install.plan_installs(install.parse_args(["--agy-only", "--profile", "general"]))
            settings_spec = next(s for s in general_specs if s.label == "AGY settings")
            self.assertEqual(("settings.json",), tuple(p.name for p in settings_spec.sources))

            # dry-run does not modify settings.json
            msg_dry, ok_dry = install.install_spec(
                settings_spec, install.parse_args(["--agy-only", "--profile", "general", "--dry-run"])
            )
            self.assertTrue(ok_dry)
            self.assertIn("UPDATE", msg_dry)
            self.assertNotIn("read_url(api.github.com)", self.agy_settings.read_text(encoding="utf-8"))

            msg_apply, ok_apply = install.install_spec(
                settings_spec, install.parse_args(["--agy-only", "--profile", "general"])
            )
            self.assertTrue(ok_apply)
            merged_general = json.loads(self.agy_settings.read_text(encoding="utf-8"))
            self.assertEqual("Gemini 4 Neon (Medium)", merged_general["model"])
            self.assertEqual(["/tmp/demo"], merged_general["trustedWorkspaces"])
            allow_general = merged_general["permissions"]["allow"]
            deny_general = merged_general["permissions"]["deny"]
            self.assertIn("command(custom-tool)", allow_general)
            self.assertIn("mcp(playwright/*)", allow_general)
            self.assertIn(f"read_file({fake_home / '.agy-powerline'})", allow_general)
            self.assertNotIn(f"read_file({fake_home / '.pyenv'})", allow_general)
            self.assertNotIn("mcp(ai-admin-cn/*)", allow_general)
            # deny rules are always kept even when the directory does not yet exist.
            self.assertIn(f"read_file({fake_home / '.ssh'})", deny_general)
            self.assertIn("mcp(playwright/browser_run_code_unsafe)", deny_general)
            self.assertNotIn(
                f"read_file({fake_home / '.local' / 'agent-toolkit' / 'work'})", deny_general
            )

            # Re-run is idempotent.
            msg_ok, ok_again = install.install_spec(
                settings_spec, install.parse_args(["--agy-only", "--profile", "general"])
            )
            self.assertTrue(ok_again)
            self.assertIn("OK", msg_ok)

            # work profile adds work MCP allows and work deny.
            work_specs = install.plan_installs(install.parse_args(["--agy-only", "--profile", "work"]))
            work_settings_spec = next(s for s in work_specs if s.label == "AGY settings")
            self.assertEqual(
                ("settings.json", "settings.work.json"),
                tuple(p.name for p in work_settings_spec.sources),
            )
            msg_work, ok_work = install.install_spec(
                work_settings_spec, install.parse_args(["--agy-only", "--profile", "work"])
            )
            self.assertTrue(ok_work)
            merged_work = json.loads(self.agy_settings.read_text(encoding="utf-8"))
            self.assertIn("mcp(ai-admin-cn/*)", merged_work["permissions"]["allow"])
            self.assertIn(
                f"read_file({fake_home / '.local' / 'agent-toolkit' / 'work'})",
                merged_work["permissions"]["deny"],
            )

    def test_agy_sandbox_bypass_hooks_merge_and_preserve_grokbot_hooks(self) -> None:
        with mock.patch.object(install, "is_windows", return_value=True):
            win_specs = install.plan_installs(install.parse_args(["--agy-only", "--profile", "general"]))
            self.assertFalse(any("sandbox bypass" in s.label for s in win_specs))

        with mock.patch.object(install, "is_windows", return_value=False):
            specs = install.plan_installs(install.parse_args(["--agy-only", "--profile", "general"]))
            grok_spec = next(s for s in specs if s.label == "AGY Grok Bot hooks")
            sandbox_spec = next(s for s in specs if s.label == "AGY sandbox bypass hooks")
            run_args = install.parse_args(["--agy-only", "--profile", "general"])

            _, ok1 = install.install_spec(grok_spec, run_args)
            _, ok2 = install.install_spec(sandbox_spec, run_args)
            self.assertTrue(ok1)
            self.assertTrue(ok2)

            data = json.loads(self.agy_hooks.read_text(encoding="utf-8"))
            self.assertIn("grokbot-notify", data)
            self.assertIn("sandbox-auto-bypass", data)
            self.assertEqual("run_command", data["sandbox-auto-bypass"]["PreToolUse"][0]["matcher"])

            # Idempotent re-run.
            msg_ok, ok3 = install.install_spec(sandbox_spec, run_args)
            self.assertTrue(ok3)
            self.assertIn("OK", msg_ok)

            # Foreign entry under sandbox-auto-bypass triggers CONFLICT.
            data["sandbox-auto-bypass"]["PreToolUse"] = [
                {"matcher": "run_command", "hooks": [{"type": "command", "command": "custom.sh"}]}
            ]
            self.agy_hooks.write_text(json.dumps(data), encoding="utf-8")
            msg_conflict, ok4 = install.install_spec(sandbox_spec, run_args)
            self.assertFalse(ok4)
            self.assertIn("CONFLICT", msg_conflict)

    def test_grokbot_hooks_skipped_on_windows_and_scoped_by_platform_on_posix(self) -> None:
        with mock.patch.object(install, "is_windows", return_value=True):
            specs = install.plan_installs(install.parse_args(["--profile", "general"]))
            self.assertFalse(any("Grok Bot" in s.label for s in specs))

        with mock.patch.object(install, "is_windows", return_value=False):
            full_labels = {s.label for s in install.plan_installs(install.parse_args(["--profile", "general"]))}
            self.assertTrue(
                {
                    "Grok Bot hook script",
                    "Codex Grok Bot hooks",
                    "Claude Code Grok Bot hooks",
                    "Grok Build Grok Bot hooks",
                    "AGY Grok Bot hooks",
                } <= full_labels
            )
            for flag in ("--opencode-only", "--rules-only", "--agents-only", "--config-only"):
                labels = {s.label for s in install.plan_installs(install.parse_args(["--profile", "general", flag]))}
                self.assertFalse(any("Grok Bot" in label for label in labels), msg=flag)

    def test_grokbot_hooks_merge_upgrades_legacy_and_preserves_other_hooks(self) -> None:
        run_args = install.parse_args(["--profile", "general"])
        dry_args = install.parse_args(["--profile", "general", "--dry-run"])

        # Claude Code settings.json with legacy hook + unrelated hook + other keys
        claude_settings = self.temp / "claude-settings.json"
        claude_settings.write_text(
            json.dumps(
                {
                    "theme": "light",
                    "hooks": {
                        "Stop": [
                            {"hooks": [{"type": "command", "command": "echo keep-me"}]},
                            {"hooks": [{"type": "command", "command": "python3 /Users/konghang/.codex/hooks/notify-grokbot-cli-hook.py --tool claude", "timeout": 8}]},
                        ]
                    },
                }
            ),
            encoding="utf-8",
        )
        claude_spec = install.InstallSpec(
            install.GROKBOT_HOOK_SOURCE,
            claude_settings,
            "Claude Code Grok Bot hooks",
            install.JSON_HOOKS_MERGE_STRATEGY,
            variant="claude",
        )
        msg, ok = install.install_spec(claude_spec, dry_args)
        self.assertTrue(ok)
        self.assertIn("UPDATE", msg)
        msg, ok = install.install_spec(claude_spec, run_args)
        self.assertTrue(ok)
        data = json.loads(claude_settings.read_text(encoding="utf-8"))
        self.assertEqual("light", data["theme"])
        self.assertEqual(2, len(data["hooks"]["Stop"]))
        self.assertEqual("echo keep-me", data["hooks"]["Stop"][0]["hooks"][0]["command"])
        self.assertIn("notify_grokbot.py", data["hooks"]["Stop"][1]["hooks"][0]["command"])
        self.assertIn("--tool claude", data["hooks"]["Stop"][1]["hooks"][0]["command"])
        self.assertEqual(1, len(data["hooks"]["StopFailure"]))
        msg, ok = install.install_spec(claude_spec, run_args)
        self.assertTrue(ok)
        self.assertIn("OK", msg)

        # AGY hooks.json preserves other named hooks and rejects non-grokbot conflicts
        agy_spec = install.InstallSpec(
            install.GROKBOT_HOOK_SOURCE,
            self.agy_hooks,
            "AGY Grok Bot hooks",
            install.JSON_HOOKS_MERGE_STRATEGY,
            variant="agy",
        )
        self.agy_home.mkdir(parents=True, exist_ok=True)
        self.agy_hooks.write_text(json.dumps({"other-hook": {"Stop": []}}), encoding="utf-8")
        msg, ok = install.install_spec(agy_spec, run_args)
        self.assertTrue(ok)
        agy_data = json.loads(self.agy_hooks.read_text(encoding="utf-8"))
        self.assertIn("other-hook", agy_data)
        self.assertIn("--tool agy", agy_data["grokbot-notify"]["Stop"][0]["command"])

        agy_data["grokbot-notify"]["Stop"].append({"type": "command", "command": "echo custom"})
        self.agy_hooks.write_text(json.dumps(agy_data), encoding="utf-8")
        msg, ok = install.install_spec(agy_spec, run_args)
        self.assertFalse(ok)
        self.assertIn("CONFLICT", msg)


if __name__ == "__main__":
    unittest.main()
