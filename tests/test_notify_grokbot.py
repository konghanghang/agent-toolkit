from __future__ import annotations

import importlib.util
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "agent_toolkit_notify_grokbot",
    ROOT / "hooks" / "notify_grokbot.py",
)
assert SPEC is not None and SPEC.loader is not None
notify = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(notify)


class _DummyResp:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return b"ok"


class NotifyGrokBotTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.temp = Path(temporary.name)
        self.work = self.temp / "foo"
        self.work.mkdir()
        self.primary_env = self.temp / "primary.env"
        self.legacy_env = self.temp / "legacy.env"
        self.debounce = self.temp / "debounce.json"
        self.log_file = self.temp / "hook.log"
        self.legacy_env.write_text(
            "WEBHOOK_URL=https://example.invalid/hook\nWEBHOOK_KEY=secret-key\n",
            encoding="utf-8",
        )
        patcher = mock.patch.multiple(
            notify,
            PRIMARY_ENV_FILE=self.primary_env,
            LEGACY_ENV_FILE=self.legacy_env,
            DEBOUNCE_FILE=self.debounce,
            LOG_FILE=self.log_file,
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _run_hook(
        self,
        tool_name: str,
        payload: dict,
        *,
        session: str = "side-demo",
        pane_cwd: str | None = None,
        tmux_env: dict[str, str] | None = None,
    ):
        sent = []

        def fake_urlopen(req, timeout=3):
            sent.append((req.full_url, json.loads(req.data.decode("utf-8"))))
            return _DummyResp()

        if tmux_env is None:
            tmux_env = {"TMUX": "test-socket,1,0", "TMUX_PANE": "%1"}
        pane_cwd = str(self.work) if pane_cwd is None else pane_cwd

        def fake_run(args):
            if args == ["tmux", "display-message", "-p", "-t", "%1", "#S"]:
                return f"{session}\n"
            if args == ["tmux", "display-message", "-p", "-t", "%1", "#{pane_current_path}"]:
                return f"{pane_cwd}\n"
            self.fail(f"意外的 tmux 调用 {args!r}")

        stdout = io.StringIO()
        with (
            mock.patch.dict(os.environ, tmux_env, clear=True),
            mock.patch.object(notify, "find_binary", return_value="tmux"),
            mock.patch.object(notify, "run_cmd", side_effect=fake_run),
            mock.patch.object(notify.urllib.request, "urlopen", side_effect=fake_urlopen),
            mock.patch("sys.stdin", io.StringIO(json.dumps(payload))),
            mock.patch("sys.stdout", stdout),
        ):
            rc = notify.main(["--tool", tool_name])
        return rc, stdout.getvalue(), sent

    def test_agy_stop_outputs_json_and_sends_webhook(self) -> None:
        rc, out, sent = self._run_hook(
            "agy",
            {
                "hookEventName": "Stop",
                "conversationId": "conv-123",
                "executionNum": 2,
                "terminationReason": "NO_TOOL_CALL",
                "modelName": "gemini-pro",
                "cwd": str(self.work),
                "continuationActive": False,
            },
        )
        self.assertEqual(0, rc)
        self.assertEqual("{}\n", out)
        self.assertEqual(1, len(sent))
        url, body = sent[0]
        self.assertEqual("https://example.invalid/hook", url)
        self.assertEqual("agy-hook", body["source"])
        self.assertEqual("agy", body["tool"])
        self.assertEqual("Stop", body["hook_event"])
        self.assertEqual("conv-123", body["session_id"])
        self.assertEqual("NO_TOOL_CALL", body["reason"])
        self.assertEqual("gemini-pro", body["model"])

    def test_agy_skips_continuation_active_but_still_outputs_json(self) -> None:
        rc, out, sent = self._run_hook(
            "agy",
            {
                "hookEventName": "Stop",
                "conversationId": "c1",
                "cwd": str(self.work),
                "continuationActive": True,
            },
        )
        self.assertEqual(0, rc)
        self.assertEqual("{}\n", out)
        self.assertEqual([], sent)

    def test_claude_skips_grok_compat_payload_and_reads_transcript(self) -> None:
        rc, out, sent = self._run_hook(
            "claude",
            {"hookEventName": "Stop", "sessionId": "s1", "cwd": str(self.work)},
        )
        self.assertEqual(0, rc)
        self.assertEqual("", out)
        self.assertEqual([], sent)

        transcript = self.temp / "transcript.jsonl"
        transcript.write_text(
            json.dumps({"message": {"role": "assistant", "content": [{"type": "text", "text": "done"}]}}) + "\n",
            encoding="utf-8",
        )
        rc, out, sent = self._run_hook(
            "claude",
            {
                "hook_event_name": "Stop",
                "session_id": "s2",
                "cwd": str(self.work),
                "transcript_path": str(transcript),
            },
        )
        self.assertEqual(0, rc)
        self.assertEqual("", out)
        self.assertEqual(1, len(sent))
        self.assertEqual("done", sent[0][1]["last_assistant_message"])

    def test_grok_skips_subagent_and_shutdown(self) -> None:
        payload = {"hookEventName": "Stop", "cwd": str(self.work)}
        _, _, sent1 = self._run_hook("grok", {**payload, "subagentType": "worker"})
        _, _, sent2 = self._run_hook("grok", {**payload, "reason": "shutdown"})
        self.assertEqual([], sent1)
        self.assertEqual([], sent2)

    def test_non_bot_session_is_skipped(self) -> None:
        _, _, sent = self._run_hook(
            "codex", {"hook_event_name": "Stop", "cwd": str(self.work)}, session="main"
        )
        self.assertEqual([], sent)
        self.assertIn("skip reason=not_bot_session", self.log_file.read_text())

    def test_duplicate_turn_is_debounced(self) -> None:
        payload = {"hook_event_name": "Stop", "session_id": "s1", "turn_id": "t1", "cwd": str(self.work)}
        _, out1, sent1 = self._run_hook("codex", payload)
        _, out2, sent2 = self._run_hook("codex", payload)
        self.assertEqual("{}\n", out1)
        self.assertEqual("{}\n", out2)
        self.assertEqual(1, len(sent1))
        self.assertEqual(0, len(sent2))

    def test_primary_env_overrides_legacy_env(self) -> None:
        self.primary_env.write_text(
            "WEBHOOK_URL=https://primary.invalid/hook\nWEBHOOK_KEY=primary-key\n",
            encoding="utf-8",
        )
        _, _, sent = self._run_hook(
            "agy", {"hookEventName": "Stop", "conversationId": "c-primary", "cwd": str(self.work)}
        )
        self.assertEqual("https://primary.invalid/hook", sent[0][0])

    def test_missing_tmux_environment_is_skipped(self) -> None:
        payload = {"hook_event_name": "Stop", "cwd": str(self.work)}
        for env in ({"TMUX": "test-socket,1,0"}, {"TMUX_PANE": "%1"}):
            with self.subTest(env=env):
                _, _, sent = self._run_hook("codex", payload, tmux_env=env)
                self.assertEqual([], sent)

    def test_unresolved_tmux_session_is_skipped(self) -> None:
        _, _, sent = self._run_hook(
            "codex", {"hook_event_name": "Stop", "cwd": str(self.work)}, session=""
        )
        self.assertEqual([], sent)

    def test_cwd_under_pane_path_sends_webhook(self) -> None:
        child = self.work / "nested"
        child.mkdir()
        _, _, sent = self._run_hook(
            "grok", {"hookEventName": "Stop", "cwd": str(child)}, session="nf-demo"
        )
        self.assertEqual(1, len(sent))
        self.assertEqual("nf-demo", sent[0][1]["session"])
        self.assertEqual(str(child), sent[0][1]["cwd"])

    def test_cwd_outside_pane_path_is_skipped(self) -> None:
        other = self.temp / "other"
        other.mkdir()
        _, _, sent = self._run_hook("codex", {"hook_event_name": "Stop", "cwd": str(other)})
        self.assertEqual([], sent)
        self.assertIn("skip reason=tmux_pane_cwd_mismatch", self.log_file.read_text())

    def test_unresolved_pane_path_is_skipped(self) -> None:
        _, _, sent = self._run_hook(
            "codex", {"hook_event_name": "Stop", "cwd": str(self.work)}, pane_cwd=""
        )
        self.assertEqual([], sent)
        self.assertIn("skip reason=tmux_pane_cwd_mismatch", self.log_file.read_text())

    def test_cwd_sharing_only_path_prefix_is_skipped(self) -> None:
        sibling = self.temp / "foobar"
        sibling.mkdir()
        _, _, sent = self._run_hook("codex", {"hook_event_name": "Stop", "cwd": str(sibling)})
        self.assertEqual([], sent)
        self.assertIn("skip reason=tmux_pane_cwd_mismatch", self.log_file.read_text())

    def test_cwd_symlink_outside_pane_path_is_skipped(self) -> None:
        outside = self.temp / "other"
        outside.mkdir()
        link = self.work / "link"
        link.symlink_to(outside, target_is_directory=True)
        _, _, sent = self._run_hook("codex", {"hook_event_name": "Stop", "cwd": str(link)})
        self.assertEqual([], sent)
        self.assertIn("skip reason=tmux_pane_cwd_mismatch", self.log_file.read_text())

    def test_pane_path_is_resolved_before_cwd_comparison(self) -> None:
        link = self.temp / "link"
        link.symlink_to(self.work, target_is_directory=True)
        _, _, sent = self._run_hook(
            "codex", {"hook_event_name": "Stop", "cwd": str(self.work)}, pane_cwd=str(link)
        )
        self.assertEqual(1, len(sent))

    def test_missing_or_empty_cwd_is_skipped_for_every_tool(self) -> None:
        for tool, event_key in (
            ("codex", "hook_event_name"),
            ("claude", "hook_event_name"),
            ("grok", "hookEventName"),
            ("agy", "hookEventName"),
        ):
            for cwd_field in ({}, {"cwd": ""}):
                with self.subTest(tool=tool, cwd_field=cwd_field):
                    self.log_file.unlink(missing_ok=True)
                    _, _, sent = self._run_hook(tool, {event_key: "Stop", **cwd_field})
                    self.assertEqual([], sent)
                    self.assertIn(
                        f"tool={tool} event=Stop session=- skip reason=no_cwd", self.log_file.read_text()
                    )


if __name__ == "__main__":
    unittest.main()
