from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLKIT_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = TOOLKIT_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import install  # noqa: E402
import install_agy_powerline  # noqa: E402

SAMPLE_RUNTIME = (
    "function resolveContextView() {\n"
    "  if (contextSize > 0 && limit < contextSize) {\n"
    "    return {\n"
    "      size: limit,\n"
    "      pct: 50,\n"
    "      exceeds200k: false,\n"
    "    };\n"
    "  }\n"
    "  return {\n"
    "    size: contextSize,\n"
    "    pct: session?.contextPct ?? 0,\n"
    "    exceeds200k: Boolean(session?.exceeds200k),\n"
    "  };\n"
    "}\n"
    "function resolveQuotaView() {\n"
    "  return {\n"
    "    text: `${pct.toFixed(1)}% ${word}`,\n"
    "  };\n"
    "}\n"
    "  function quotaPct(quota) {\n"
    "    const { view, blinkSeq, color } = quotaState(quota);\n"
    "    const eta = forecast(quota);\n"
    "    return (\n"
    "      blinkSeq +\n"
    "      fg(palette.text) +\n"
    "      tag() +\n"
    "      fg(color) +\n"
    "      `${view.text}${paceDelta(quota)}` +\n"
    "      (eta ? fg(palette.text) + eta : \"\") +\n"
    "      RESET\n"
    "    );\n"
    "  }\n"
    "    gitBranch: ({ branch, dirty, opStr, syncPart }) =>\n"
    "      fg(palette.git) +\n"
    "      tag() +\n"
    "      \"(\" +\n"
    "      branch +\n"
    "      (dirty ? `${fg(palette.gitDirty)}*` : \"\") +\n"
    "      (opStr ? `${fg(palette.gitDirty)} ${opStr}` : \"\") +\n"
    "      (syncPart ? `${fg(palette.git)}${syncPart}` : \"\") +\n"
    "      fg(palette.git) +\n"
    "      \")\" +\n"
    "      RESET,\n"
)


class InstallAgyPowerlineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.temp = Path(self.temp_dir.name)
        self.powerline_dir = self.temp / "agy-powerline"
        self.runtime_target = self.powerline_dir / "statusline.js"
        self.meta_target = self.powerline_dir / "install.json"
        self.config_target = self.powerline_dir / "statusline.config.json"
        self.tps_target = self.powerline_dir / "tps.js"
        self.backup_dir = self.temp / "backups"
        patcher = mock.patch.multiple(
            install,
            AGY_POWERLINE_DIR=self.powerline_dir,
            AGY_POWERLINE_RUNTIME=self.runtime_target,
            AGY_POWERLINE_META=self.meta_target,
            AGY_POWERLINE_CONFIG_TARGET=self.config_target,
            AGY_POWERLINE_TPS_TARGET=self.tps_target,
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        env_patcher = mock.patch.dict(
            os.environ, {"AGENT_TOOLKIT_BACKUP_DIR": str(self.backup_dir)}
        )
        env_patcher.start()
        self.addCleanup(env_patcher.stop)

    def test_parse_semver_handles_prefix_and_invalid(self) -> None:
        self.assertEqual((26, 14, 0), install_agy_powerline.parse_semver("v26.14.0\n"))
        self.assertEqual((1, 5, 16), install_agy_powerline.parse_semver("1.5.16"))
        self.assertIsNone(install_agy_powerline.parse_semver("unknown"))

    def test_check_prerequisites_requires_node_22_13_and_mentions_fnm(self) -> None:
        with mock.patch.object(
            install_agy_powerline, "probe_tool_version", side_effect=[(22, 13, 0), (1, 5, 16)]
        ):
            errors, _, _ = install_agy_powerline.check_prerequisites()
            self.assertEqual([], errors)

        with mock.patch.object(
            install_agy_powerline, "probe_tool_version", side_effect=[(20, 19, 4), (1, 0, 9)]
        ):
            errors, _, _ = install_agy_powerline.check_prerequisites()
            self.assertEqual(2, len(errors))
            self.assertIn("node 20.19.4", errors[0])
            self.assertIn("22.13.0", errors[0])
            self.assertIn("fnm", errors[0])
            self.assertIn("agy 1.0.9", errors[1])

        with mock.patch.object(
            install_agy_powerline, "probe_tool_version", side_effect=[None, None]
        ):
            errors, _, _ = install_agy_powerline.check_prerequisites()
            self.assertEqual(2, len(errors))
            self.assertIn("fnm", errors[0])
            self.assertIn("agy not found", errors[1])

    def test_resolve_node_binary_prefers_fnm_over_nvm(self) -> None:
        fake_home = self.temp / "home"
        fnm_node = fake_home / ".local" / "share" / "fnm" / "aliases" / "default" / "bin" / "node"
        nvm_node = fake_home / ".nvm" / "versions" / "node" / "v22.15.0" / "bin" / "node"
        fnm_node.parent.mkdir(parents=True)
        nvm_node.parent.mkdir(parents=True)
        fnm_node.write_text("", encoding="utf-8")
        nvm_node.write_text("", encoding="utf-8")

        with (
            mock.patch.object(install, "is_windows", return_value=False),
            mock.patch.object(install_agy_powerline.shutil, "which", return_value=None),
        ):
            found = install_agy_powerline.resolve_node_binary(home=fake_home)
        self.assertEqual(fnm_node, found)

        env = install_agy_powerline.build_runtime_env(found)
        self.assertEqual(str(fnm_node.parent), env["PATH"].split(os.pathsep)[0])

    def test_blocks_inside_active_agy_session_unless_overridden(self) -> None:
        clean_env = {
            k: v
            for k, v in os.environ.items()
            if k not in install_agy_powerline.AGY_SESSION_ENV_VARS
        }
        clean_env["AGY_SESSION_ID"] = "sess-1"
        with mock.patch.dict(os.environ, clean_env, clear=True):
            stderr = io.StringIO()
            with mock.patch("sys.stderr", stderr):
                rc = install_agy_powerline.main(["--dry-run"])
            self.assertEqual(1, rc)
            self.assertIn("AGY_SESSION_ID", stderr.getvalue())

            stdout = io.StringIO()
            with (
                mock.patch.object(
                    install_agy_powerline,
                    "check_prerequisites",
                    return_value=([], {}, Path("/mock/bin/node")),
                ),
                mock.patch("sys.stdout", stdout),
            ):
                rc = install_agy_powerline.main(["--dry-run", "--allow-inside-agy"])
            self.assertEqual(0, rc)
            self.assertIn("dry-run", stdout.getvalue())

    def test_dry_run_does_not_run_npm_or_write_files(self) -> None:
        stdout = io.StringIO()
        with (
            mock.patch.object(install_agy_powerline, "running_inside_agy_session", return_value=None),
            mock.patch.object(
                install_agy_powerline,
                "check_prerequisites",
                return_value=([], {}, Path("/mock/bin/node")),
            ),
            mock.patch.object(install_agy_powerline.subprocess, "run") as run_mock,
            mock.patch("sys.stdout", stdout),
        ):
            rc = install_agy_powerline.main(["--dry-run"])
        self.assertEqual(0, rc)
        run_mock.assert_not_called()
        self.assertFalse(self.config_target.exists())
        self.assertFalse(self.tps_target.exists())
        output = stdout.getvalue()
        npm_name = "npm.cmd" if install.is_windows() else "npm"
        cli_name = "agy-powerline.cmd" if install.is_windows() else "agy-powerline"
        self.assertIn("agy-powerline upstream installer", output)
        self.assertIn(f"{npm_name} install -g agy-powerline@latest", output)
        self.assertIn(f"{cli_name} init --yes", output)

    def test_patch_runtime_statusline_is_idempotent(self) -> None:
        self.powerline_dir.mkdir(parents=True)
        self.runtime_target.write_text(SAMPLE_RUNTIME, encoding="utf-8")

        msg_dry, ok_dry = install_agy_powerline.patch_runtime_statusline(self.runtime_target, dry_run=True)
        self.assertTrue(ok_dry)
        self.assertIn("would apply", msg_dry)
        self.assertIn("${word}", self.runtime_target.read_text(encoding="utf-8"))

        msg_apply, ok_apply = install_agy_powerline.patch_runtime_statusline(self.runtime_target, dry_run=False)
        self.assertTrue(ok_apply)
        self.assertIn("remove-rem-suffix", msg_apply)
        self.assertIn("disable-over-200k", msg_apply)
        self.assertIn("strip-git-branch-parens", msg_apply)
        self.assertIn("compact-inline-reset", msg_apply)
        patched = self.runtime_target.read_text(encoding="utf-8")
        self.assertNotIn("${word}", patched)
        self.assertIn("exceeds200k: false,", patched)
        self.assertNotIn('"("\n', patched)
        self.assertNotIn('      "(" +\n', patched)
        self.assertIn("fg(palette.text) +\n      tag() +\n      fg(palette.git) +\n      branch +", patched)
        self.assertIn("widget.showReset", patched)

        msg_again, ok_again = install_agy_powerline.patch_runtime_statusline(self.runtime_target, dry_run=False)
        self.assertTrue(ok_again)
        self.assertIn("already applied", msg_again)

    def test_skip_upstream_syncs_and_protects_custom_config(self) -> None:
        self.powerline_dir.mkdir(parents=True)
        self.runtime_target.write_text(SAMPLE_RUNTIME, encoding="utf-8")
        mock_node = Path("/mock/bin/node")

        with (
            mock.patch.object(
                install_agy_powerline, "resolve_node_binary", return_value=mock_node
            ),
            mock.patch("sys.stdout", io.StringIO()),
        ):
            rc = install_agy_powerline.main(["--skip-upstream"])
        self.assertEqual(0, rc)
        self.assertTrue(self.tps_target.exists())
        self.assertTrue(self.config_target.exists())

        loaded = json.loads(self.config_target.read_text(encoding="utf-8"))
        self.assertEqual("classic", loaded["layout"])
        widget_ids = [w["id"] for w in loaded["widgets"]]
        self.assertEqual(
            [
                "model",
                "project",
                "git",
                "contextPct",
                "fiveHourPct",
                "weeklyPct",
                "exec",
                "tokensToday",
                "tasks",
            ],
            widget_ids,
        )
        exec_widget = next(w for w in loaded["widgets"] if w["id"] == "exec")
        self.assertIn(str(mock_node), exec_widget["cmd"])
        self.assertIn(str(self.tps_target), exec_widget["cmd"])

        # Custom config triggers CONFLICT unless --force is passed.
        self.config_target.write_text('{"layout":"pills"}\n', encoding="utf-8")
        stdout_conflict = io.StringIO()
        with (
            mock.patch.object(
                install_agy_powerline, "resolve_node_binary", return_value=Path("/mock/bin/node")
            ),
            mock.patch("sys.stdout", stdout_conflict),
        ):
            rc2 = install_agy_powerline.main(["--skip-upstream"])
        self.assertEqual(1, rc2)
        self.assertIn("CONFLICT", stdout_conflict.getvalue())
        self.assertIn('"pills"', self.config_target.read_text(encoding="utf-8"))

        # --force backs up and overwrites.
        with (
            mock.patch.object(
                install_agy_powerline, "resolve_node_binary", return_value=Path("/mock/bin/node")
            ),
            mock.patch("sys.stdout", io.StringIO()),
        ):
            rc3 = install_agy_powerline.main(["--skip-upstream", "--force"])
        self.assertEqual(0, rc3)
        self.assertEqual("classic", json.loads(self.config_target.read_text(encoding="utf-8"))["layout"])
        self.assertTrue((self.backup_dir / "agy-powerline").is_dir())

    def test_upstream_installer_runs_global_npm_and_init_then_syncs_files(self) -> None:
        fake_node = self.temp / "fnm" / "bin" / "node"
        fake_npm = self.temp / "fnm" / "bin" / "npm"
        fake_cli = self.temp / "fnm" / "bin" / "agy-powerline"
        fake_node.parent.mkdir(parents=True)
        fake_node.write_text("", encoding="utf-8")
        fake_npm.write_text("", encoding="utf-8")

        def fake_run(cmd, env=None):
            if cmd[0] == str(fake_npm):
                fake_cli.write_text("", encoding="utf-8")
                return mock.Mock(returncode=0)
            self.powerline_dir.mkdir(parents=True, exist_ok=True)
            self.runtime_target.write_text(SAMPLE_RUNTIME, encoding="utf-8")
            self.meta_target.write_text(json.dumps({"version": "2.1.2"}), encoding="utf-8")
            self.config_target.write_text('{"layout":"pills"}\n', encoding="utf-8")
            return mock.Mock(returncode=0)

        stdout = io.StringIO()
        with (
            mock.patch.object(install_agy_powerline, "running_inside_agy_session", return_value=None),
            mock.patch.object(install, "is_windows", return_value=False),
            mock.patch.object(
                install_agy_powerline,
                "check_prerequisites",
                return_value=([], {"PATH": str(fake_node.parent)}, fake_node),
            ),
            mock.patch.object(install_agy_powerline.subprocess, "run", side_effect=fake_run) as run_mock,
            mock.patch("sys.stdout", stdout),
        ):
            rc = install_agy_powerline.main([])

        self.assertEqual(0, rc)
        self.assertEqual(2, run_mock.call_count)
        self.assertEqual(
            [str(fake_npm), "install", "-g", "agy-powerline@latest"],
            run_mock.call_args_list[0][0][0],
        )
        self.assertEqual(
            [str(fake_cli), "init", "--yes"],
            run_mock.call_args_list[1][0][0],
        )
        self.assertTrue(self.tps_target.exists())
        self.assertEqual("classic", json.loads(self.config_target.read_text(encoding="utf-8"))["layout"])
        self.assertIn("exceeds200k: false,", self.runtime_target.read_text(encoding="utf-8"))
        self.assertIn("complete (v2.1.2)", stdout.getvalue())

    def test_check_reports_update_available_up_to_date_and_offline_error(self) -> None:
        # Allowed even inside an active AGY session because --check is read-only.
        with mock.patch.dict(os.environ, {"AGY_SESSION_ID": "sess-1"}):
            stdout_not_installed = io.StringIO()
            with (
                mock.patch.object(
                    install_agy_powerline,
                    "fetch_upstream_latest_version",
                    return_value=("2.1.2", None),
                ),
                mock.patch("sys.stdout", stdout_not_installed),
            ):
                rc = install_agy_powerline.main(["--check"])
            self.assertEqual(0, rc)
            self.assertIn("Local:    not installed", stdout_not_installed.getvalue())
            self.assertIn("Upstream: v2.1.2", stdout_not_installed.getvalue())

            self.powerline_dir.mkdir(parents=True)
            self.runtime_target.write_text(SAMPLE_RUNTIME, encoding="utf-8")
            self.meta_target.write_text(json.dumps({"version": "2.0.1"}), encoding="utf-8")

            stdout_outdated = io.StringIO()
            with (
                mock.patch.object(
                    install_agy_powerline,
                    "fetch_upstream_latest_version",
                    return_value=("2.1.2", None),
                ),
                mock.patch("sys.stdout", stdout_outdated),
            ):
                rc = install_agy_powerline.main(["--check"])
            self.assertEqual(0, rc)
            self.assertIn("Local:    v2.0.1", stdout_outdated.getvalue())
            self.assertIn("update available (v2.1.2", stdout_outdated.getvalue())

            self.meta_target.write_text(json.dumps({"version": "2.1.2"}), encoding="utf-8")
            stdout_current = io.StringIO()
            with (
                mock.patch.object(
                    install_agy_powerline,
                    "fetch_upstream_latest_version",
                    return_value=("2.1.2", None),
                ),
                mock.patch("sys.stdout", stdout_current),
            ):
                rc = install_agy_powerline.main(["--check"])
            self.assertEqual(0, rc)
            self.assertIn("Status:   up to date", stdout_current.getvalue())

            stdout_offline = io.StringIO()
            with (
                mock.patch.object(
                    install_agy_powerline,
                    "fetch_upstream_latest_version",
                    return_value=(None, "network down"),
                ),
                mock.patch("sys.stdout", stdout_offline),
            ):
                rc = install_agy_powerline.main(["--check"])
            self.assertEqual(1, rc)
            self.assertIn("unavailable (network down)", stdout_offline.getvalue())
            self.assertIn("meets toolkit baseline", stdout_offline.getvalue())


if __name__ == "__main__":
    unittest.main()
