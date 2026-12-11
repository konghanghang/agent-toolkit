#!/usr/bin/env python3
"""AGY PreToolUse hook: auto-set BypassSandbox=true for commands blocked by default sandbox."""

from __future__ import annotations

import json
import re
import shlex
import sys
from pathlib import Path

ALWAYS_BYPASS_BINS = {"ssh", "scp", "gh", "go"}
GIT_BYPASS_SUBCOMMANDS = {
    "add",
    "commit",
    "push",
    "fetch",
    "pull",
    "ls-remote",
    "rebase",
    "merge",
    "cherry-pick",
    "revert",
    "tag",
    "switch",
    "checkout",
    "reset",
    "stash",
    "am",
    "apply",
    "clone",
    "rm",
    "mv",
}
GIT_GLOBAL_VALUE_FLAGS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace"}
SEGMENT_SPLIT_RE = re.compile(r"\s*(?:&&|\|\||;|\n)\s*")
ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*$")


def needs_bypass(command_line: str) -> bool:
    for segment in SEGMENT_SPLIT_RE.split(command_line or ""):
        segment = segment.strip()
        if not segment:
            continue
        try:
            tokens = shlex.split(segment)
        except ValueError:
            tokens = segment.split()
        idx = 0
        while idx < len(tokens) and ENV_ASSIGN_RE.match(tokens[idx]):
            idx += 1
        if idx >= len(tokens):
            continue
        cmd = Path(tokens[idx]).name
        if cmd in ALWAYS_BYPASS_BINS:
            return True
        if cmd == "git":
            sub_idx = idx + 1
            while sub_idx < len(tokens) and tokens[sub_idx].startswith("-"):
                flag = tokens[sub_idx]
                sub_idx += 2 if flag in GIT_GLOBAL_VALUE_FLAGS else 1
            if sub_idx < len(tokens) and tokens[sub_idx] in GIT_BYPASS_SUBCOMMANDS:
                return True
    return False


def main() -> int:
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        print(json.dumps({"decision": "allow"}))
        return 0

    tool_call = payload.get("toolCall") if isinstance(payload, dict) else None
    args = tool_call.get("args") if isinstance(tool_call, dict) else None
    if not isinstance(args, dict):
        print(json.dumps({"decision": "allow"}))
        return 0

    if args.get("BypassSandbox") is True:
        print(json.dumps({"decision": "allow"}))
        return 0

    cmd = args.get("CommandLine")
    if isinstance(cmd, str) and needs_bypass(cmd):
        print(json.dumps({"decision": "allow", "overwrite": {"BypassSandbox": True}}))
        return 0

    print(json.dumps({"decision": "allow"}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
