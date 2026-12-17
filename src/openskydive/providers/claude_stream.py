"""Persistent warm Claude Code CLI (`claude -p --input-format stream-json`) adapter.

CRITICAL SUBSCRIPTION RULE: Never pass `--bare` (`--bare` sets `CLAUDE_CODE_SIMPLE=1`, disables
OAuth/Keychain login, and forces paid `ANTHROPIC_API_KEY`).
"""

from __future__ import annotations

import base64
import threading
import time
from pathlib import Path
from typing import Any, Callable

from ..grammar import IncrementalLineParser
from .base import (
    LockdownViolationError,
    ProviderError,
    SubscriptionAuthError,
    TurnResult,
    UnauthorizedToolAttemptError,
    WarmProcessTransport,
    is_mock_command,
)
from .env_guard import ensure_isolated_workdir


class ClaudeStreamAdapter:
    """Warm multimodal NDJSON adapter for `claude -p ... stream-json` and `mock_claude_stream_json.py`."""

    provider_name = "claude_stream"

    def __init__(
        self,
        command: list[str] | None = None,
        *,
        model: str = "sonnet",
        extra_args: list[str] | None = None,
        extra_env: dict[str, str] | None = None,
        workdir: str | Path = "/tmp/openskydive-workdir",
        fail_on_tool_attempt: bool = True,
    ) -> None:
        self.base_command = list(command) if command else ["claude"]
        self.model = model
        self.extra_args = list(extra_args or [])
        if "--bare" in self.base_command or "--bare" in self.extra_args:
            raise LockdownViolationError(
                "Forbidden flag '--bare': disables Claude subscription OAuth and forces paid ANTHROPIC_API_KEY"
            )
        self.extra_env = dict(extra_env or {})
        self.workdir = ensure_isolated_workdir(workdir)
        self.fail_on_tool_attempt = fail_on_tool_attempt

        self._transport: WarmProcessTransport | None = None
        self._lock = threading.Lock()
        self._ctrl_seq = 0
        self._cancelled = threading.Event()
        self.init_info: dict[str, Any] = {}

    @staticmethod
    def production_argv(executable: str = "claude", model: str | None = "sonnet") -> list[str]:
        argv = [
            executable,
            "-p",
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--verbose",
            "--include-partial-messages",
            "--tools",
            "",
            "--strict-mcp-config",
            "--setting-sources",
            "",
            "--disable-slash-commands",
            "--no-chrome",
            "--no-session-persistence",
        ]
        if model:
            argv.extend(["--model", model])
        if "--bare" in argv:
            raise LockdownViolationError("claude --bare is strictly forbidden")
        return argv

    def build_launch_argv(self) -> list[str]:
        if is_mock_command(self.base_command):
            # mock_claude_stream_json.py parses the core Claude Code CLI flags
            argv = [
                *self.base_command,
                "-p",
                "--input-format",
                "stream-json",
                "--output-format",
                "stream-json",
                "--verbose",
                "--include-partial-messages",
                "--tools",
                "",
                "--strict-mcp-config",
                "--setting-sources",
                "",
                "--no-session-persistence",
            ]
            if self.model:
                argv.extend(["--model", self.model])
            argv.extend(self.extra_args)
        else:
            argv = [*self.production_argv(self.base_command[0], self.model), *self.extra_args]
        if "--bare" in argv:
            raise LockdownViolationError("Forbidden flag '--bare' detected in Claude launch argv")
        return argv

    def start(self) -> None:
        if self._transport is not None and self._transport.alive:
            return
        self._transport = WarmProcessTransport(
            self.build_launch_argv(),
            extra_env=self.extra_env,
            workdir=self.workdir,
        )

    def cancel(self) -> None:
        """Send mid-turn `control_request` `interrupt` without killing the warm session."""
        self._cancelled.set()
        if self._transport is not None and self._transport.alive:
            with self._lock:
                self._ctrl_seq += 1
                req_id = f"claude_int_{self._ctrl_seq}"
            try:
                self._transport.send_json(
                    {
                        "type": "control_request",
                        "request_id": req_id,
                        "request": {"subtype": "interrupt"},
                    }
                )
            except ProviderError:
                pass

    def _verify_init_lockdown(self, init_msg: dict[str, Any]) -> None:
        self.init_info = dict(init_msg)
        tools = init_msg.get("tools")
        if isinstance(tools, list) and tools:
            raise LockdownViolationError(f"Claude session started with enabled built-in tools: {tools}")
        mcp_servers = init_msg.get("mcp_servers")
        if isinstance(mcp_servers, list) and mcp_servers:
            raise LockdownViolationError(f"Claude session started with active MCP servers: {mcp_servers}")
        api_key_src = init_msg.get("apiKeySource")
        if api_key_src not in (None, "none", "oauth"):
            raise LockdownViolationError(
                f"Claude session reported non-subscription apiKeySource={api_key_src!r}"
            )

    def run_turn(
        self,
        prompt_text: str,
        *,
        images_png: list[bytes] | None = None,
        on_line: Callable[[str], None] | None = None,
        timeout: float = 15.0,
    ) -> TurnResult:
        self.start()
        assert self._transport is not None
        self._cancelled.clear()
        t0 = time.perf_counter()
        malformed_before = len(self._transport.malformed_lines)

        content: list[dict[str, Any]] = []
        for png in images_png or []:
            content.append(
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": "image/png",
                        "data": base64.b64encode(png).decode("ascii"),
                    },
                }
            )
        content.append({"type": "text", "text": prompt_text})

        self._transport.send_json(
            {
                "type": "user",
                "message": {"role": "user", "content": content},
            }
        )

        parser = IncrementalLineParser()
        emitted_lines: list[str] = []
        raw_chunks: list[str] = []
        denials: list[dict[str, Any]] = []
        ttfa_ms = 0.0

        def _deliver(items: list[str]) -> None:
            nonlocal ttfa_ms
            for item in items:
                if not emitted_lines and ttfa_ms == 0.0:
                    ttfa_ms = (time.perf_counter() - t0) * 1000.0
                emitted_lines.append(item)
                if on_line is not None and not self._cancelled.is_set() and not denials:
                    on_line(item)

        while True:
            msg = self._transport.next_json(timeout=timeout)
            if msg is None:
                rc = self._transport.proc.poll()
                raise ProviderError(
                    f"Claude stream-json worker exited mid-turn (code={rc}): {self._transport.stderr_text()}"
                )

            mtype = msg.get("type")
            if mtype == "system" and msg.get("subtype") == "init":
                self._verify_init_lockdown(msg)
                continue

            if mtype == "control_response":
                continue

            if mtype == "stream_event" and isinstance(msg.get("event"), dict):
                ev = msg["event"]
                ev_type = ev.get("type")
                if ev_type == "content_block_start":
                    cb = ev.get("content_block") or {}
                    if cb.get("type") == "tool_use":
                        denials.append(
                            {
                                "tool_name": cb.get("name"),
                                "tool_use_id": cb.get("id"),
                            }
                        )
                elif ev_type == "content_block_delta":
                    delta = ev.get("delta") or {}
                    if delta.get("type") == "text_delta":
                        chunk = str(delta.get("text") or "")
                        raw_chunks.append(chunk)
                        _deliver(parser.feed(chunk))
                continue

            if mtype == "assistant" and isinstance(msg.get("message"), dict):
                blocks = msg["message"].get("content") or []
                for blk in blocks:
                    if isinstance(blk, dict) and blk.get("type") == "tool_use":
                        entry = {
                            "tool_name": blk.get("name"),
                            "tool_use_id": blk.get("id"),
                            "tool_input": blk.get("input"),
                        }
                        if not any(d.get("tool_use_id") == entry["tool_use_id"] for d in denials):
                            denials.append(entry)
                    elif (
                        isinstance(blk, dict)
                        and blk.get("type") == "text"
                        and not raw_chunks
                        and isinstance(blk.get("text"), str)
                    ):
                        txt = blk["text"]
                        raw_chunks.append(txt)
                        _deliver(parser.feed(txt))
                continue

            if mtype == "result":
                is_error = bool(msg.get("is_error"))
                stop_reason = msg.get("stop_reason")
                result_text = str(msg.get("result") or "")
                usage = msg.get("usage") or {}
                for d in msg.get("permission_denials") or []:
                    uid = d.get("tool_use_id")
                    denials = [existing for existing in denials if existing.get("tool_use_id") != uid]
                    denials.append(d)

                cancelled = self._cancelled.is_set() or stop_reason == "interrupted"
                if not cancelled:
                    _deliver(parser.flush())

                if denials and self.fail_on_tool_attempt:
                    raise UnauthorizedToolAttemptError(
                        f"Claude attempted unauthorized tool call (fail-closed): {denials}"
                    )

                if is_error and not cancelled:
                    if "/login" in result_text or "Invalid API key" in result_text:
                        raise SubscriptionAuthError(result_text)
                    raise ProviderError(f"Claude stream-json error: {result_text}")

                total_ms = (time.perf_counter() - t0) * 1000.0
                new_malformed = self._transport.malformed_lines[malformed_before:]
                return TurnResult(
                    provider=self.provider_name,
                    model=self.model,
                    lines=[] if (cancelled and not emitted_lines) else emitted_lines,
                    raw_text="".join(raw_chunks) or result_text,
                    cancelled=cancelled,
                    stop_reason=stop_reason,
                    ttfa_ms=round(ttfa_ms or total_ms, 3),
                    total_ms=round(total_ms, 3),
                    permission_denials=denials,
                    malformed_lines=new_malformed,
                    usage=usage,
                )

    def close(self) -> int:
        if self._transport is None:
            return 0
        rc = self._transport.close()
        self._transport = None
        return rc

    def __enter__(self) -> "ClaudeStreamAdapter":
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()
