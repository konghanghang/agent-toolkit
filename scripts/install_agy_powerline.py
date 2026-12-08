#!/usr/bin/env python3
"""Optional installer for wassim-azi/agy-powerline statusline and its managed compact config."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional

TOOLKIT_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = TOOLKIT_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import install  # noqa: E402

AGY_POWERLINE_PACKAGE = "agy-powerline@latest"
AGY_POWERLINE_NPM_LATEST_URL = "https://registry.npmjs.org/agy-powerline/latest"
# Node.js >= 22.13.0 提供内置 node:sqlite，供 tokensToday 与精确 tps.js 使用。
MIN_NODE_VERSION = (22, 13, 0)
MIN_AGY_VERSION = (1, 1, 0)
VERSION_PATTERN = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")
# 识别是否正运行在活跃的 AGY 会话内，避免在会话中直接改写 settings.json。
AGY_SESSION_ENV_VARS = (
    "ANTIGRAVITY_CLI_SESSION",
    "ANTIGRAVITY_CONVERSATION_ID",
    "AGY_SESSION_ID",
)

# 针对 agy-powerline 运行时 statusline.js 的四处紧凑化补丁（幂等）。
RUNTIME_PATCHES: tuple[tuple[str, str, str], ...] = (
    (
        "remove-rem-suffix",
        "    text: `${pct.toFixed(1)}% ${word}`,",
        "    text: `${pct.toFixed(1)}%`,",
    ),
    (
        "disable-over-200k",
        (
            "  return {\n"
            "    size: contextSize,\n"
            "    pct: session?.contextPct ?? 0,\n"
            "    exceeds200k: Boolean(session?.exceeds200k),\n"
            "  };"
        ),
        (
            "  return {\n"
            "    size: contextSize,\n"
            "    pct: session?.contextPct ?? 0,\n"
            "    exceeds200k: false,\n"
            "  };"
        ),
    ),
    (
        "strip-git-branch-parens",
        (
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
            "      RESET,"
        ),
        (
            "    gitBranch: ({ branch, dirty, opStr, syncPart }) =>\n"
            "      fg(palette.text) +\n"
            "      tag() +\n"
            "      fg(palette.git) +\n"
            "      branch +\n"
            "      (dirty ? `${fg(palette.gitDirty)}*` : \"\") +\n"
            "      (opStr ? `${fg(palette.gitDirty)} ${opStr}` : \"\") +\n"
            "      (syncPart ? `${fg(palette.git)}${syncPart}` : \"\") +\n"
            "      RESET,"
        ),
    ),
    (
        "compact-inline-reset",
        (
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
            "  }"
        ),
        (
            "  function quotaPct(quota) {\n"
            "    const { view, blinkSeq, color } = quotaState(quota);\n"
            "    const eta = forecast(quota);\n"
            "    const sec = Number(quota?.resetSeconds);\n"
            "    const resetText =\n"
            "      Number.isFinite(sec) && sec > 0\n"
            "        ? sec >= 86400\n"
            "          ? `${Math.round(sec / 86400)}d`\n"
            "          : sec >= 3600\n"
            "            ? `${Math.round(sec / 3600)}h`\n"
            "            : `${Math.max(1, Math.round(sec / 60))}m`\n"
            "        : quota?.reset\n"
            "          ? quota.reset.replace(/\\bhr\\b/, \"h\")\n"
            "          : \"\";\n"
            "    const reset = widget.showReset && resetText ? `${DIM} (${resetText})${RESET}` : \"\";\n"
            "    return (\n"
            "      blinkSeq +\n"
            "      fg(palette.text) +\n"
            "      tag() +\n"
            "      fg(color) +\n"
            "      `${view.text}${paceDelta(quota)}` +\n"
            "      (eta ? fg(palette.text) + eta : \"\") +\n"
            "      reset +\n"
            "      RESET\n"
            "    );\n"
            "  }"
        ),
    ),
)


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Install optional wassim-azi/agy-powerline statusline for Antigravity CLI (agy), "
            "sync managed compact config and node:sqlite tps.js."
        )
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Check local installed version against toolkit baseline and npm latest without modifying files",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print prerequisite checks and planned actions without downloading or writing",
    )
    parser.add_argument(
        "--skip-upstream",
        action="store_true",
        help="Skip global `npm install -g agy-powerline@latest` and `agy-powerline init --yes`, only sync managed config and tps.js",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Backup and overwrite an existing custom statusline.config.json even with --skip-upstream",
    )
    parser.add_argument(
        "--replace-managed",
        action="store_true",
        help="Replace an existing managed tps.js link pointing to a legacy toolkit root",
    )
    parser.add_argument(
        "--allow-inside-agy",
        action="store_true",
        help="Allow running even when an active AGY session environment variable is detected",
    )
    return parser.parse_args(argv)


def parse_semver(text: str) -> Optional[tuple[int, int, int]]:
    match = VERSION_PATTERN.search(text or "")
    if not match:
        return None
    return tuple(int(part) for part in match.groups())  # type: ignore[return-value]


def format_semver(version: tuple[int, int, int]) -> str:
    return ".".join(str(part) for part in version)


def probe_tool_version(
    command: list[str], env: Optional[dict[str, str]] = None
) -> Optional[tuple[int, int, int]]:
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=10,
            env=env,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    combined = f"{result.stdout}\n{result.stderr}"
    return parse_semver(combined)


def _nvm_node_candidates(home: Path) -> list[Path]:
    versions_dir = home / ".nvm" / "versions" / "node"
    if not versions_dir.is_dir():
        return []
    candidates: list[tuple[tuple[int, int, int], Path]] = []
    for entry in versions_dir.iterdir():
        node_bin = entry / "bin" / "node"
        ver = parse_semver(entry.name)
        if ver is not None and node_bin.is_file():
            candidates.append((ver, node_bin))
    candidates.sort(key=lambda item: item[0], reverse=True)
    return [path for _, path in candidates]


def resolve_node_binary(home: Optional[Path] = None) -> Optional[Path]:
    """Locate node from PATH first, then fnm and other common version managers."""
    found = shutil.which("node")
    if found:
        return Path(found)

    user_home = home or Path.home()
    if install.is_windows():
        local_app_data = Path(os.environ.get("LOCALAPPDATA", str(user_home / "AppData" / "Local")))
        candidates = [
            local_app_data / "fnm" / "aliases" / "default" / "node.exe",
            user_home / ".fnm" / "aliases" / "default" / "node.exe",
            user_home / ".volta" / "bin" / "node.exe",
            Path(os.environ.get("NVM_SYMLINK", "")) / "node.exe",
            Path("C:/Program Files/nodejs/node.exe"),
        ]
    else:
        candidates = [
            user_home / ".local" / "share" / "fnm" / "aliases" / "default" / "bin" / "node",
            user_home / "Library" / "Application Support" / "fnm" / "aliases" / "default" / "bin" / "node",
            user_home / ".fnm" / "aliases" / "default" / "bin" / "node",
            user_home / ".volta" / "bin" / "node",
            user_home / ".local" / "share" / "mise" / "shims" / "node",
            user_home / ".asdf" / "shims" / "node",
            *_nvm_node_candidates(user_home),
            Path("/opt/homebrew/bin/node"),
            Path("/usr/local/bin/node"),
        ]

    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def build_runtime_env(node_binary: Optional[Path]) -> dict[str, str]:
    env = os.environ.copy()
    if node_binary is None:
        return env
    node_dir = str(node_binary.parent)
    current_path = env.get("PATH", "")
    path_parts = current_path.split(os.pathsep) if current_path else []
    if node_dir not in path_parts:
        env["PATH"] = f"{node_dir}{os.pathsep}{current_path}" if current_path else node_dir
    return env


def running_inside_agy_session() -> Optional[str]:
    for key in AGY_SESSION_ENV_VARS:
        if os.environ.get(key):
            return key
    return None


def check_prerequisites() -> tuple[list[str], dict[str, str], Optional[Path]]:
    errors: list[str] = []
    node_binary = resolve_node_binary()
    env = build_runtime_env(node_binary)
    node_cmd = [str(node_binary), "--version"] if node_binary else ["node", "--version"]
    node_ver = probe_tool_version(node_cmd, env=env)
    if node_ver is None:
        errors.append(
            "node not found; Node.js >= 22.13.0 is required for agy-powerline stats and tps.js "
            "(recommended: install via fnm)"
        )
    elif node_ver < MIN_NODE_VERSION:
        errors.append(
            f"node {format_semver(node_ver)} found; expected >= {format_semver(MIN_NODE_VERSION)} "
            "(required for node:sqlite; recommended: manage Node versions with fnm)"
        )

    agy_ver = probe_tool_version(["agy", "--version"], env=env)
    if agy_ver is None:
        errors.append("agy not found; Antigravity CLI >= 1.1.0 is required for agy-powerline")
    elif agy_ver < MIN_AGY_VERSION:
        errors.append(
            f"agy {format_semver(agy_ver)} found; expected >= {format_semver(MIN_AGY_VERSION)}"
        )
    return errors, env, node_binary


def upstream_install_command(node_binary: Optional[Path]) -> list[str]:
    npm_name = "npm.cmd" if install.is_windows() else "npm"
    if node_binary is not None:
        sibling = node_binary.parent / npm_name
        if sibling.is_file():
            return [str(sibling), "install", "-g", AGY_POWERLINE_PACKAGE]
    return [npm_name, "install", "-g", AGY_POWERLINE_PACKAGE]


def upstream_init_command(node_binary: Optional[Path]) -> list[str]:
    cli_name = "agy-powerline.cmd" if install.is_windows() else "agy-powerline"
    if node_binary is not None:
        sibling = node_binary.parent / cli_name
        if sibling.is_file():
            return [str(sibling), "init", "--yes"]
    return [cli_name, "init", "--yes"]


def run_upstream_installer(
    dry_run: bool,
    env: Optional[dict[str, str]] = None,
    node_binary: Optional[Path] = None,
) -> tuple[str, bool]:
    install_cmd = upstream_install_command(node_binary)
    init_cmd = upstream_init_command(node_binary)
    if dry_run:
        return (
            f"RUN      agy-powerline upstream installer: {' '.join(install_cmd)} && {' '.join(init_cmd)}",
            True,
        )

    try:
        install_result = subprocess.run(install_cmd, env=env)
    except OSError as error:
        return (
            f"ERROR    agy-powerline global install: failed to run {install_cmd[0]} ({error})",
            False,
        )

    if install_result.returncode != 0:
        return (
            f"ERROR    agy-powerline global install: exited with code {install_result.returncode}",
            False,
        )

    # npm install -g 完成后再解析一次，确保命中刚安装的同级 agy-powerline 二进制。
    init_cmd = upstream_init_command(node_binary)
    try:
        init_result = subprocess.run(init_cmd, env=env)
    except OSError as error:
        return (
            f"ERROR    agy-powerline upstream installer: failed to run {init_cmd[0]} ({error})",
            False,
        )

    if init_result.returncode != 0:
        return (
            f"ERROR    agy-powerline upstream installer: exited with code {init_result.returncode}",
            False,
        )
    return f"INSTALL  agy-powerline upstream installer: {AGY_POWERLINE_PACKAGE}", True


def patch_runtime_statusline(runtime_path: Path, dry_run: bool) -> tuple[str, bool]:
    if not runtime_path.is_file():
        if dry_run:
            return f"PATCH    AGY Powerline runtime: {runtime_path} (after upstream install)", True
        return f"WARN     AGY Powerline runtime missing ({runtime_path}); skipped compact patches", True

    content = runtime_path.read_text(encoding="utf-8")
    applied: list[str] = []
    missing: list[str] = []

    for name, target, replacement in RUNTIME_PATCHES:
        if target in content:
            content = content.replace(target, replacement, 1)
            applied.append(name)
        elif replacement in content:
            continue
        else:
            missing.append(name)

    if not applied and not missing:
        return f"OK       AGY Powerline runtime patches: already applied ({runtime_path})", True

    if dry_run:
        note = ", ".join(applied) if applied else "none"
        warn = f" (unmatched: {', '.join(missing)})" if missing else ""
        return f"PATCH    AGY Powerline runtime: would apply [{note}]{warn}", True

    if applied:
        runtime_path.write_text(content, encoding="utf-8")

    warn = f" (unmatched: {', '.join(missing)})" if missing else ""
    action = "PATCH" if applied else "WARN "
    summary = ", ".join(applied) if applied else "no matching snippets"
    return f"{action}    AGY Powerline runtime patches: {summary}{warn}", True


def format_tps_command(node_binary: Optional[Path], tps_target: Path) -> str:
    node_str = str(node_binary) if node_binary is not None else "node"
    if install.is_windows():
        return f'"{node_str}" "{tps_target}"'
    return f"'{node_str}' '{tps_target}'"


def render_managed_config(node_binary: Optional[Path]) -> tuple[Optional[str], Optional[str]]:
    template_path = install.AGY_POWERLINE_SOURCE / "statusline.config.json.template"
    if not template_path.is_file():
        return None, f"ERROR    AGY Powerline config: template missing ({template_path})"
    template = template_path.read_text(encoding="utf-8")
    tps_cmd = format_tps_command(node_binary, install.AGY_POWERLINE_TPS_TARGET)
    # JSON 字符串内需转义反斜杠与双引号（兼容 Windows 路径）。
    escaped_cmd = tps_cmd.replace("\\", "\\\\").replace('"', '\\"')
    return template.replace("__TPS_CMD__", escaped_cmd), None


def sync_managed_tps(args: argparse.Namespace) -> tuple[str, bool]:
    source = install.AGY_POWERLINE_SOURCE / "tps.js"
    if not source.is_file():
        return f"ERROR    AGY Powerline TPS script: source file missing ({source})", False
    spec = install.InstallSpec(
        source,
        install.AGY_POWERLINE_TPS_TARGET,
        "AGY Powerline TPS script",
        install.FILE_LINK_STRATEGY,
        backup_group="agy-powerline",
    )
    install_args = argparse.Namespace(
        dry_run=args.dry_run,
        replace_managed=args.replace_managed,
    )
    return install.install_file_link(spec, install_args)


def sync_managed_config(
    args: argparse.Namespace, node_binary: Optional[Path]
) -> tuple[str, bool]:
    rendered, err = render_managed_config(node_binary)
    if err is not None or rendered is None:
        return err or "ERROR    AGY Powerline config: render failed", False

    target = install.AGY_POWERLINE_CONFIG_TARGET
    if target.is_file():
        try:
            existing = target.read_text(encoding="utf-8")
        except OSError as error:
            return f"ERROR    AGY Powerline config: unable to read {target} ({error})", False
        if existing == rendered:
            return f"OK       AGY Powerline config: {target}", True
        if args.skip_upstream and not args.force:
            return (
                f"CONFLICT AGY Powerline config: existing file differs at {target} "
                "(pass --force to backup and overwrite)",
                False,
            )

    if args.dry_run:
        return f"WRITE    AGY Powerline config: {target}", True

    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        backup = install.backup_replaced_path(target, group="agy-powerline")
        target.write_text(rendered, encoding="utf-8")
        return f"WRITE    AGY Powerline config: {target} (previous backed up to {backup})", True

    target.write_text(rendered, encoding="utf-8")
    return f"WRITE    AGY Powerline config: {target}", True


def fetch_upstream_latest_version(timeout: int = 10) -> tuple[Optional[str], Optional[str]]:
    request = urllib.request.Request(
        AGY_POWERLINE_NPM_LATEST_URL,
        headers={"Accept": "application/json", "User-Agent": "agent-toolkit"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (OSError, urllib.error.URLError, ValueError) as error:
        return None, str(error)
    if not isinstance(payload, dict):
        return None, "unexpected npm registry response"
    raw = payload.get("version")
    parsed = parse_semver(raw) if isinstance(raw, str) else None
    if parsed is None:
        return None, "missing valid version in npm registry response"
    return format_semver(parsed), None


def run_version_check() -> int:
    installed = install.agy_powerline_installed()
    local_version = install.agy_powerline_version() if installed else None
    local_tuple = parse_semver(local_version) if local_version else None
    baseline_version = install.AGY_POWERLINE_MIN_VERSION
    baseline_tuple = parse_semver(baseline_version)
    upstream_version, upstream_error = fetch_upstream_latest_version()
    upstream_tuple = parse_semver(upstream_version) if upstream_version else None

    if not installed:
        local_display = "not installed"
    elif local_version:
        local_display = f"v{local_version}"
    else:
        local_display = "installed (version unknown)"

    print(f"Local:    {local_display}")
    print(f"Toolkit:  v{baseline_version} (baseline)")
    if upstream_version:
        print(f"Upstream: v{upstream_version} (npm latest)")
    else:
        print(f"Upstream: unavailable ({upstream_error})")

    if not installed:
        print(f"Status:   not installed (run `{install.AGY_POWERLINE_INSTALL_COMMAND}` to install)")
        return 0 if upstream_error is None else 1

    needs_baseline = local_tuple is None or (baseline_tuple is not None and local_tuple < baseline_tuple)
    needs_upstream = (
        upstream_tuple is not None and (local_tuple is None or local_tuple < upstream_tuple)
    )

    if needs_upstream:
        print(
            f"Status:   update available (v{upstream_version}; run `{install.AGY_POWERLINE_INSTALL_COMMAND}`)"
        )
        return 0
    if needs_baseline:
        print(
            f"Status:   behind toolkit baseline (expected >= v{baseline_version}; "
            f"run `{install.AGY_POWERLINE_INSTALL_COMMAND}`)"
        )
        return 0 if upstream_error is None else 1
    if upstream_error is not None:
        print("Status:   meets toolkit baseline (upstream check failed)")
        return 1

    print("Status:   up to date")
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)

    if args.check:
        return run_version_check()

    if not args.skip_upstream and not args.allow_inside_agy:
        env_key = running_inside_agy_session()
        if env_key:
            print(
                f"ERROR: detected active AGY session ({env_key}); run this script from a normal "
                "terminal shell outside agy (or pass --allow-inside-agy to override).",
                file=sys.stderr,
            )
            return 1

    node_binary = resolve_node_binary()
    if not args.skip_upstream:
        errors, runtime_env, node_binary = check_prerequisites()
        if errors:
            for err in errors:
                print(f"ERROR: {err}", file=sys.stderr)
            return 1

        message, ok = run_upstream_installer(
            args.dry_run, env=runtime_env, node_binary=node_binary
        )
        print(message)
        if not ok:
            return 1

    patch_message, patch_ok = patch_runtime_statusline(
        install.AGY_POWERLINE_RUNTIME, args.dry_run
    )
    print(patch_message)
    if not patch_ok:
        return 1

    tps_message, tps_ok = sync_managed_tps(args)
    print(tps_message)
    if not tps_ok:
        return 1

    config_message, config_ok = sync_managed_config(args, node_binary)
    print(config_message)
    if not config_ok:
        return 1

    mode = "dry-run" if args.dry_run else "complete"
    installed_version = None if args.dry_run else install.agy_powerline_version()
    version_suffix = f" (v{installed_version})" if installed_version else ""
    print(
        f"\nAGY Powerline installation {mode}{version_suffix}. Open a fresh `agy` session to verify the status line."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
