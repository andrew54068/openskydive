"""Tests for `env_guard`, `QuotaGovernor`, and all 4 subscription IPC adapters against `mocks/`."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from openskydive.grounding import RGBAImage
from openskydive.providers import (
    STRIPPED_API_KEYS,
    AgyAcpAdapter,
    AgyStreamAdapter,
    ClaudeStreamAdapter,
    CodexAppServerAdapter,
    LockdownViolationError,
    QuotaGovernor,
    SubscriptionAuthError,
    UnauthorizedToolAttemptError,
    UntrustedExecutableError,
    mock_python_cmd,
    parse_agy_usage,
    sanitized_worker_env,
    verify_trusted_executable,
)

MOCKS_DIR = ROOT / "mocks"
MOCK_AGY = MOCKS_DIR / "mock_agy_stream_json.py"
MOCK_CLAUDE = MOCKS_DIR / "mock_claude_stream_json.py"
MOCK_CODEX = MOCKS_DIR / "mock_codex_app_server.py"


class EnvGuardAndQuotaTests(unittest.TestCase):
    def test_sanitized_worker_env_strips_all_paid_keys_and_relative_path(self) -> None:
        dirty = {k: f"secret-{k}" for k in STRIPPED_API_KEYS}
        dirty["PATH"] = ".:relative/bin:/usr/bin:/bin"
        dirty["HOME"] = "/Users/example"

        clean = sanitized_worker_env(dirty)
        for k in STRIPPED_API_KEYS:
            self.assertNotIn(k, clean)
        self.assertEqual(clean["PATH"], "/usr/bin:/bin")

        with self.assertRaises(ValueError):
            sanitized_worker_env(dirty, extra={"OPENAI_API_KEY": "sk-reinjected"})

    def test_verify_trusted_executable_checks_ownership_and_permissions(self) -> None:
        # sys.executable is trusted
        trusted_py = verify_trusted_executable(sys.executable)
        self.assertTrue(trusted_py.is_absolute())

        # Relative paths are rejected
        with self.assertRaises(UntrustedExecutableError):
            verify_trusted_executable("./bin/openskydive")

        # World-writable binaries are rejected
        with tempfile.TemporaryDirectory(prefix="openskydive-", dir="/tmp") as tmp:
            bad_bin = Path(tmp) / "evil.sh"
            bad_bin.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
            os.chmod(bad_bin, 0o777)
            with self.assertRaises(UntrustedExecutableError):
                verify_trusted_executable(bad_bin)

            os.chmod(bad_bin, 0o755)
            ok_bin = verify_trusted_executable(bad_bin)
            self.assertEqual(ok_bin, bad_bin.resolve())

    def test_quota_governor_disables_agy_claude_below_10_percent(self) -> None:
        low_usage = """
Antigravity Subscription Usage
Gemini Models
  5-hour window: 88% remaining
Claude and GPT models
  5-hour window: 9.5% remaining
"""
        snap = parse_agy_usage(low_usage)
        self.assertEqual(snap.gemini_5h_remaining_pct, 88.0)
        self.assertEqual(snap.claude_gpt_5h_remaining_pct, 9.5)
        self.assertFalse(snap.claude_burst_allowed(10.0))

        gov = QuotaGovernor(min_claude_5h_pct=10.0)
        gov.update_from_usage_text(low_usage)
        self.assertFalse(gov.allow_agy_claude())
        self.assertEqual(
            gov.select_lane("agy:claude-sonnet-5-5-low", gemini_fallback="agy:gemini-4-carbon-low"),
            "agy:gemini-4-carbon-low",
        )
        # Non-agy lanes are unaffected
        self.assertEqual(gov.select_lane("claude:sonnet"), "claude:sonnet")

        # "% used" format: 85% used -> 15% remaining -> allowed
        gov.update_from_usage_text("Claude and GPT models: 85% used (5h)")
        self.assertTrue(gov.allow_agy_claude())
        self.assertEqual(gov.select_lane("agy:claude-sonnet-5-5-low"), "agy:claude-sonnet-5-5-low")


class SubscriptionAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.png = RGBAImage(32, 32, bg=(40, 120, 210, 255)).to_png_bytes()

    def test_agy_acp_multimodal_streaming_cancel_and_permission_refusal(self) -> None:
        prod = AgyAcpAdapter.production_argv("/Users/dawson/.local/bin/agy")
        self.assertIn("--include-default-customizations=false", prod)

        streamed: list[str] = []
        with AgyAcpAdapter(
            mock_python_cmd(MOCK_AGY),
            extra_args=["--malformed-line", "--chunk-chars", "4"],
        ) as acp:
            res = acp.run_turn("open a new tab", images_png=[self.png], on_line=streamed.append)
            self.assertEqual(res.lines, ["press cmd+t", 'done "opened a new tab"'])
            self.assertEqual(streamed, res.lines)
            self.assertEqual(len(res.malformed_lines), 2)

        # Mid-turn cancel via session/cancel
        with AgyAcpAdapter(
            mock_python_cmd(MOCK_AGY),
            extra_args=["--hang-turn", "--fault-turn", "1"],
        ) as hung:
            out: list = []
            th = threading.Thread(target=lambda: out.append(hung.run_turn("scroll down")), daemon=True)
            th.start()
            time.sleep(0.08)
            hung.cancel()
            th.join(timeout=3.0)
            self.assertTrue(out[0].cancelled)
            # Warm session remains healthy for turn 2
            res2 = hung.run_turn("scroll up")
            self.assertEqual(res2.lines[0], "scroll up 400")

        # Unauthorized tool permission request is actively rejected and fails closed
        with AgyAcpAdapter(
            mock_python_cmd(MOCK_AGY),
            extra_args=["--unauthorized-tool-attempt"],
        ) as bad:
            with self.assertRaises(UnauthorizedToolAttemptError):
                bad.run_turn("scroll down")

        # Auth error raises SubscriptionAuthError
        with AgyAcpAdapter(mock_python_cmd(MOCK_AGY), extra_args=["--auth-error"]) as unauth:
            with self.assertRaises(SubscriptionAuthError):
                unauth.run_turn("scroll down")

    def test_agy_stream_planner_arbiter_and_screen_flip_preemption(self) -> None:
        prod = AgyStreamAdapter.production_argv("agy", "gemini-4-hydrogen-low")
        self.assertIn("--mode", prod)
        self.assertIn("plan", prod)
        self.assertNotIn("--effort", prod)

        fx = json.loads((MOCKS_DIR / "fixtures" / "screen_flip.json").read_text(encoding="utf-8"))
        frame_a, frame_b = fx["frames"]

        def _fmt(f: dict, utt: str) -> str:
            rows = [f'#{eid} {role} "{lbl}"' for eid, role, lbl in f["elements"]]
            return "\n".join([f'frame_id={f["frame_id"]}', *rows, utt])

        dispatched: list[str] = []
        with AgyStreamAdapter(
            mock_python_cmd(MOCK_AGY),
            model="gemini-4-hydrogen-low",
            extra_args=["--delay-ms", "20", "--chunk-chars", "3"],
        ) as planner:
            res = planner.run_turn(
                _fmt(frame_a, fx["utterance"]),
                on_line=dispatched.append,
                on_first_delta=lambda: planner.preempt_with_frame(
                    _fmt(frame_b, fx["utterance"]), frame_id="frame-B"
                ),
            )
            self.assertEqual(res.frame_id, "frame-B")
            self.assertEqual(dispatched, ["click #b7", 'done "clicked"'])

        with AgyStreamAdapter(
            mock_python_cmd(MOCK_AGY),
            model="claude-sonnet-5-5-low",
        ) as arbiter:
            verdicts = arbiter.arbitrate(_fmt(frame_b, "\n".join(dispatched)))
            self.assertEqual(verdicts, fx["expected"]["arbiter_verdict_for_fresh_lines"])

    def test_claude_stream_forbids_bare_streams_chunks_interrupts_and_denies_tools(self) -> None:
        prod_argv = ClaudeStreamAdapter.production_argv("claude", "sonnet")
        self.assertNotIn("--bare", prod_argv)
        self.assertIn("--strict-mcp-config", prod_argv)
        self.assertIn("--disable-slash-commands", prod_argv)
        self.assertIn("--no-chrome", prod_argv)

        with self.assertRaises(LockdownViolationError):
            ClaudeStreamAdapter(mock_python_cmd(MOCK_CLAUDE), extra_args=["--bare"])

        with ClaudeStreamAdapter(
            mock_python_cmd(MOCK_CLAUDE),
            extra_args=["--chunk-chars", "4", "--malformed-line"],
        ) as cl:
            streamed: list[str] = []
            res = cl.run_turn(
                'frame_id=f1\n#e9 AXButton "Checkout"\nclick checkout',
                images_png=[self.png],
                on_line=streamed.append,
            )
            self.assertEqual(streamed, ["click #e9", 'done "clicked"'])
            self.assertEqual(len(res.malformed_lines), 2)

        # Mid-turn interrupt control_request + warm reuse
        with ClaudeStreamAdapter(
            mock_python_cmd(MOCK_CLAUDE),
            extra_args=["--hang-turn", "--fault-turn", "1"],
        ) as hung:
            out: list = []
            th = threading.Thread(target=lambda: out.append(hung.run_turn("scroll down")), daemon=True)
            th.start()
            time.sleep(0.08)
            hung.cancel()
            th.join(timeout=3.0)
            self.assertTrue(out[0].cancelled)
            res_after = hung.run_turn("open a new tab")
            self.assertEqual(res_after.lines[0], "press cmd+t")

        # Fail-closed on unauthorized Bash tool attempt
        with ClaudeStreamAdapter(
            mock_python_cmd(MOCK_CLAUDE),
            extra_args=["--unauthorized-tool-attempt"],
        ) as bad:
            with self.assertRaises(UnauthorizedToolAttemptError):
                bad.run_turn("scroll down")

    def test_codex_appserver_handshake_lockdown_streaming_interrupt_and_denials(self) -> None:
        # Signed-out or API-key accounts must fail closed
        for bad_flag in ("--signed-out", "--api-key-account"):
            with self.assertRaises(SubscriptionAuthError):
                with CodexAppServerAdapter(mock_python_cmd(MOCK_CODEX), extra_args=[bad_flag]) as cx:
                    cx.run_turn("scroll down")

        # Live MCP tools must fail closed
        with self.assertRaises(LockdownViolationError):
            with CodexAppServerAdapter(
                mock_python_cmd(MOCK_CODEX),
                extra_args=["--mcp-still-on"],
            ) as cx:
                cx.run_turn("scroll down")

        # DynamicToolCall streaming + text-mode fallback
        with CodexAppServerAdapter(mock_python_cmd(MOCK_CODEX)) as cx:
            res = cx.run_turn("please scroll down", images_png=[self.png])
            self.assertEqual(res.lines, ["scroll down 400", 'done "scrolled down"'])

        with CodexAppServerAdapter(
            mock_python_cmd(MOCK_CODEX),
            extra_args=["--text-mode", "--malformed-line"],
        ) as cx_txt:
            res_txt = cx_txt.run_turn("open a new tab")
            self.assertEqual(res_txt.lines, ["press cmd+t", 'done "opened a new tab"'])
            self.assertEqual(len(res_txt.malformed_lines), 2)

        # Mid-turn turn/interrupt
        with CodexAppServerAdapter(
            mock_python_cmd(MOCK_CODEX),
            extra_args=["--hang-turn", "--fault-turn", "1"],
        ) as cx_hung:
            cx_hung.start()
            out: list = []
            th = threading.Thread(target=lambda: out.append(cx_hung.run_turn("scroll down")), daemon=True)
            th.start()
            time.sleep(0.08)
            cx_hung.cancel()
            th.join(timeout=3.0)
            self.assertTrue(out[0].cancelled)

        # Unauthorized commandExecution approval request is immediately declined & fails closed
        with CodexAppServerAdapter(
            mock_python_cmd(MOCK_CODEX),
            extra_args=["--unauthorized-tool-attempt"],
        ) as cx_bad:
            with self.assertRaises(UnauthorizedToolAttemptError):
                cx_bad.run_turn("scroll down")


if __name__ == "__main__":
    unittest.main()
