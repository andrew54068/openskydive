"""Persistent warm ChatGPT subscription (`codex app-server --stdio`) JSON-RPC adapter.

Tested offline exclusively against `mocks/mock_codex_app_server.py`.
"""

from __future__ import annotations

import base64
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable

from ..grammar import GrammarError, IncrementalLineParser, canonical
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

OPENSKYDIVE_DYNAMIC_TOOL: dict[str, Any] = {
    "type": "function",
    "name": "openskydive_commands",
    "description": "Emit OpenSkydive canonical line-streaming action commands.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "lines": {
                "type": "array",
                "items": {"type": "string"},
            }
        },
        "required": ["lines"],
    },
}

ALLOWED_ITEM_TYPES = frozenset(
    {
        "userMessage",
        "reasoning",
        "plan",
        "dynamicToolCall",
        "agentMessage",
    }
)


class CodexAppServerAdapter:
    """Fail-closed warm JSON-RPC adapter for `codex app-server --stdio` and `mock_codex_app_server.py`."""

    provider_name = "codex_appserver"

    def __init__(
        self,
        command: list[str] | None = None,
        *,
        model: str | None = None,
        disabled_mcp_servers: list[str] | tuple[str, ...] = ("demo-server",),
        extra_args: list[str] | None = None,
        extra_env: dict[str, str] | None = None,
        workdir: str | Path = "/tmp/openskydive-workdir",
        fail_on_tool_attempt: bool = True,
    ) -> None:
        self.base_command = list(command) if command else ["codex"]
        self.model = model
        self.disabled_mcp_servers = tuple(disabled_mcp_servers)
        self.extra_args = list(extra_args or [])
        self.extra_env = dict(extra_env or {})
        self.workdir = ensure_isolated_workdir(workdir)
        self.fail_on_tool_attempt = fail_on_tool_attempt

        self._transport: WarmProcessTransport | None = None
        self._req_lock = threading.Lock()
        self._req_id = 0
        self._thread_id: str | None = None
        self._active_turn_id: str | None = None
        self._cancelled = threading.Event()
        self.account_info: dict[str, Any] = {}

    @staticmethod
    def production_argv(
        executable: str = "codex",
        disabled_mcp_servers: tuple[str, ...] = ("demo-server",),
    ) -> list[str]:
        argv = [
            executable,
            "app-server",
            "--stdio",
            "--disable",
            "shell_tool",
            "-c",
            'web_search="disabled"',
        ]
        for srv in disabled_mcp_servers:
            argv.extend(["-c", f"mcp_servers.{srv}.enabled=false"])
        return argv

    def build_launch_argv(self) -> list[str]:
        argv = [
            *self.base_command,
            "app-server",
            "--stdio",
            "--disable",
            "shell_tool",
            "-c",
            'web_search="disabled"',
        ]
        for srv in self.disabled_mcp_servers:
            argv.extend(["-c", f"mcp_servers.{srv}.enabled=false"])
        argv.extend(self.extra_args)
        return argv

    def _next_id(self) -> int:
        with self._req_lock:
            self._req_id += 1
            return self._req_id

    def _rpc(self, method: str, params: dict[str, Any] | None = None, timeout: float = 10.0) -> dict[str, Any]:
        assert self._transport is not None
        rid = self._next_id()
        self._transport.send_json({"method": method, "id": rid, "params": params or {}})
        while True:
            msg = self._transport.next_json(timeout=timeout)
            if msg is None:
                rc = self._transport.proc.poll()
                raise ProviderError(
                    f"Codex app-server exited before answering {method!r} (code={rc}): {self._transport.stderr_text()}"
                )
            if msg.get("id") == rid and "method" not in msg:
                if "error" in msg:
                    err = msg["error"] or {}
                    raise ProviderError(f"Codex {method} error ({err.get('code')}): {err.get('message')}")
                return msg.get("result") or {}

    def start(self) -> None:
        if self._transport is not None and self._transport.alive and self._thread_id is not None:
            return
        if not is_mock_command(self.base_command) and os.environ.get("OPENSKYDIVE_ALLOW_REAL_CODEX") != "1":
            raise ProviderError(
                "Live codex CLI invocation is disabled on this host; configure mock_codex_app_server.py or OPENSKYDIVE_ALLOW_REAL_CODEX=1"
            )
        self._transport = WarmProcessTransport(
            self.build_launch_argv(),
            extra_env=self.extra_env,
            workdir=self.workdir,
        )
        try:
            # 1. initialize with experimentalApi: True (required for dynamicTools)
            self._rpc(
                "initialize",
                {
                    "clientInfo": {
                        "name": "openskydive",
                        "title": "OpenSkydive",
                        "version": "0.1.0",
                    },
                    "capabilities": {"experimentalApi": True},
                },
            )
            self._transport.send_json({"method": "initialized"})

            # 2. Verify ChatGPT subscription login (never API-key billing)
            acct_res = self._rpc("account/read", {"refreshToken": False})
            acct = acct_res.get("account")
            if not isinstance(acct, dict) or acct.get("type") != "chatgpt":
                raise SubscriptionAuthError(
                    f"Codex app-server requires ChatGPT subscription login (got account={acct!r})"
                )
            self.account_info = acct

            # 3. Verify zero live MCP tools across all pages
            cursor: str | None = None
            for _ in range(50):
                params: dict[str, Any] = {"detail": "toolsAndAuthOnly"}
                if cursor is not None:
                    params["cursor"] = cursor
                page = self._rpc("mcpServerStatus/list", params)
                for srv in page.get("data") or []:
                    tools = srv.get("tools") or {}
                    if tools:
                        raise LockdownViolationError(
                            f"Codex app-server has active MCP tools on server {srv.get('name')!r}: {list(tools)}"
                        )
                cursor = page.get("nextCursor")
                if not cursor:
                    break

            # 4. Start locked-down ephemeral read-only thread with single openskydive_commands dynamicTool
            thread_params: dict[str, Any] = {
                "sandbox": "read-only",
                "approvalPolicy": "never",
                "ephemeral": True,
                "dynamicTools": [OPENSKYDIVE_DYNAMIC_TOOL],
                "config": {"web_search": "disabled"},
                "cwd": str(self.workdir),
            }
            if self.model:
                thread_params["model"] = self.model
            thread_res = self._rpc("thread/start", thread_params)
            tid = (thread_res.get("thread") or {}).get("id")
            if not isinstance(tid, str) or not tid:
                raise ProviderError(f"Invalid thread/start response: {thread_res}")
            self._thread_id = tid
        except BaseException:
            self.close()
            raise

    def cancel(self) -> None:
        """Send instant `turn/interrupt` mid-turn."""
        self._cancelled.set()
        tid = self._thread_id
        turn_id = self._active_turn_id
        if self._transport is not None and self._transport.alive and tid and turn_id:
            rid = self._next_id()
            try:
                self._transport.send_json(
                    {
                        "method": "turn/interrupt",
                        "id": rid,
                        "params": {"threadId": tid, "turnId": turn_id},
                    }
                )
            except ProviderError:
                pass

    def run_turn(
        self,
        prompt_text: str,
        *,
        images_png: list[bytes] | None = None,
        on_line: Callable[[str], None] | None = None,
        timeout: float = 15.0,
    ) -> TurnResult:
        self.start()
        assert self._transport is not None and self._thread_id is not None
        self._cancelled.clear()
        t0 = time.perf_counter()
        malformed_before = len(self._transport.malformed_lines)

        items: list[dict[str, Any]] = []
        for png in images_png or []:
            b64 = base64.b64encode(png).decode("ascii")
            items.append({"type": "image", "url": f"data:image/png;base64,{b64}"})
        items.append({"type": "text", "text": prompt_text, "text_elements": []})

        turn_res = self._rpc(
            "turn/start",
            {"threadId": self._thread_id, "input": items, "effort": "low"},
            timeout=timeout,
        )
        turn_id = (turn_res.get("turn") or {}).get("id")
        if not isinstance(turn_id, str) or not turn_id:
            raise ProviderError(f"Invalid turn/start response: {turn_res}")
        self._active_turn_id = turn_id

        text_parser = IncrementalLineParser()
        tool_lines: list[str] = []
        text_lines: list[str] = []
        raw_text_chunks: list[str] = []
        denials: list[dict[str, Any]] = []
        usage: dict[str, Any] = {}
        saw_dynamic_tool = False
        ttfa_ms = 0.0
        turn_status: str | None = None
        turn_error: str | None = None

        def _record_line(line: str, target_list: list[str]) -> None:
            nonlocal ttfa_ms
            if not tool_lines and not text_lines and ttfa_ms == 0.0:
                ttfa_ms = (time.perf_counter() - t0) * 1000.0
            target_list.append(line)
            if on_line is not None and not self._cancelled.is_set() and not denials:
                on_line(line)

        try:
            while True:
                msg = self._transport.next_json(timeout=timeout)
                if msg is None:
                    rc = self._transport.proc.poll()
                    raise ProviderError(
                        f"Codex app-server exited mid-turn (code={rc}): {self._transport.stderr_text()}"
                    )

                method = msg.get("method")
                if method is None:
                    # Response to e.g. turn/interrupt
                    continue

                params = msg.get("params") or {}

                if method == "item/started":
                    item = params.get("item") or {}
                    itype = item.get("type")
                    if itype not in ALLOWED_ITEM_TYPES or (
                        itype == "dynamicToolCall" and item.get("tool") != "openskydive_commands"
                    ):
                        denials.append({"item_type": itype, "item": item})
                    continue

                if method.endswith("/requestApproval") or method == "item/commandExecution/requestApproval":
                    if "id" in msg:
                        self._transport.send_json({"id": msg["id"], "result": {"decision": "cancel"}})
                    denials.append({"method": method, "params": params})
                    continue

                if method == "item/tool/call" and "id" in msg:
                    tool_name = params.get("tool")
                    if tool_name != "openskydive_commands" or denials:
                        self._transport.send_json(
                            {"id": msg["id"], "result": {"success": False, "contentItems": []}}
                        )
                        if tool_name != "openskydive_commands":
                            denials.append({"method": method, "tool": tool_name})
                        continue

                    saw_dynamic_tool = True
                    raw_lines = (params.get("arguments") or {}).get("lines") or []
                    for raw_ln in raw_lines:
                        if isinstance(raw_ln, str) and raw_ln.strip():
                            try:
                                _record_line(canonical(raw_ln.strip()), tool_lines)
                            except GrammarError:
                                pass
                    self._transport.send_json(
                        {
                            "id": msg["id"],
                            "result": {
                                "success": True,
                                "contentItems": [{"type": "inputText", "text": "ok"}],
                            },
                        }
                    )
                    continue

                if method == "item/agentMessage/delta":
                    delta = str(params.get("delta") or "")
                    raw_text_chunks.append(delta)
                    if not saw_dynamic_tool:
                        for parsed_ln in text_parser.feed(delta):
                            _record_line(parsed_ln, text_lines)
                    continue

                if method == "thread/tokenUsage/updated":
                    usage = (params.get("tokenUsage") or {}).get("last") or {}
                    continue

                if method == "turn/completed":
                    turn_obj = params.get("turn") or {}
                    if turn_obj.get("id") and turn_obj.get("id") != turn_id:
                        continue
                    turn_status = turn_obj.get("status")
                    err_obj = turn_obj.get("error")
                    if isinstance(err_obj, dict):
                        turn_error = str(err_obj.get("message") or "")
                    break

            if not saw_dynamic_tool and not self._cancelled.is_set():
                for parsed_ln in text_parser.flush():
                    _record_line(parsed_ln, text_lines)
        finally:
            self._active_turn_id = None

        if denials and self.fail_on_tool_attempt:
            raise UnauthorizedToolAttemptError(
                f"Codex app-server attempted unauthorized item/tool execution: {denials}"
            )

        cancelled = self._cancelled.is_set() or turn_status == "interrupted"
        if turn_status == "failed" and not cancelled:
            raise ProviderError(f"Codex turn failed: {turn_error or 'unknown error'}")

        final_lines = tool_lines if saw_dynamic_tool else text_lines
        total_ms = (time.perf_counter() - t0) * 1000.0
        new_malformed = self._transport.malformed_lines[malformed_before:]
        return TurnResult(
            provider=self.provider_name,
            model=self.model or "codex:default",
            lines=[] if (cancelled and not final_lines) else final_lines,
            raw_text="".join(raw_text_chunks),
            cancelled=cancelled,
            stop_reason=turn_status,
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
        self._thread_id = None
        return rc

    def __enter__(self) -> "CodexAppServerAdapter":
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()
