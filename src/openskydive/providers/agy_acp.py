"""Persistent warm Google Antigravity ACP (`agy acp --stdio`) JSON-RPC 2.0 adapter."""

from __future__ import annotations

import base64
import json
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


class AgyAcpAdapter:
    """Warm multimodal JSON-RPC 2.0 client for `agy acp` and `mocks/mock_agy_stream_json.py acp`."""

    provider_name = "agy_acp"

    def __init__(
        self,
        command: list[str] | None = None,
        *,
        model: str = "gemini-4-hydrogen-low",
        extra_args: list[str] | None = None,
        extra_env: dict[str, str] | None = None,
        workdir: str | Path = "/tmp/openskydive-workdir",
        app_data_dir: str | Path = "/tmp/openskydive-agy-appdata",
        fail_on_tool_attempt: bool = True,
    ) -> None:
        self.base_command = list(command) if command else ["agy"]
        self.model = model
        self.extra_args = list(extra_args or [])
        self.extra_env = dict(extra_env or {})
        self.workdir = ensure_isolated_workdir(workdir)
        self.app_data_dir = Path(app_data_dir)
        self.fail_on_tool_attempt = fail_on_tool_attempt

        self._transport: WarmProcessTransport | None = None
        self._req_lock = threading.Lock()
        self._req_id = 0
        self._active_session_id: str | None = None
        self._cancelled = threading.Event()
        self.agent_capabilities: dict[str, Any] = {}

    @staticmethod
    def production_argv(
        executable: str = "agy",
        app_data_dir: str | Path | None = None,
    ) -> list[str]:
        argv = [
            executable,
            "acp",
            "--stdio",
            "--include-default-customizations=false",
        ]
        if app_data_dir is not None:
            argv.extend(["--app-data-dir", str(app_data_dir)])
        return argv

    def _prepare_isolated_appdata(self) -> None:
        self.app_data_dir.mkdir(parents=True, exist_ok=True)
        settings_path = self.app_data_dir / "settings.json"
        settings_path.write_text(
            json.dumps({"permissions": {"deny": ["*"]}}, indent=2) + "\n",
            encoding="utf-8",
        )

    def build_launch_argv(self) -> list[str]:
        if is_mock_command(self.base_command):
            argv = [
                *self.base_command,
                "acp",
                "--stdio",
                "--include-default-customizations=false",
            ]
            if self.model:
                argv.extend(["--model", self.model])
            argv.extend(self.extra_args)
            return argv
        self._prepare_isolated_appdata()
        return [*self.production_argv(self.base_command[0], self.app_data_dir), *self.extra_args]

    def _next_id(self) -> int:
        with self._req_lock:
            self._req_id += 1
            return self._req_id

    def start(self) -> None:
        if self._transport is not None and self._transport.alive:
            return
        self._transport = WarmProcessTransport(
            self.build_launch_argv(),
            extra_env=self.extra_env,
            workdir=self.workdir,
        )
        try:
            init_res = self._rpc(
                "initialize",
                {
                    "protocolVersion": 1,
                    "clientCapabilities": {
                        "fs": {"readTextFile": False, "writeTextFile": False},
                        "terminal": False,
                    },
                },
            )
            self.agent_capabilities = init_res.get("agentCapabilities") or {}
        except BaseException:
            self.close()
            raise

    def _rpc(self, method: str, params: dict[str, Any], timeout: float = 10.0) -> dict[str, Any]:
        assert self._transport is not None
        rid = self._next_id()
        self._transport.send_json({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        while True:
            msg = self._transport.next_json(timeout=timeout)
            if msg is None:
                raise ProviderError(
                    f"ACP server closed before answering {method!r}: {self._transport.stderr_text()}"
                )
            if msg.get("id") == rid and "method" not in msg:
                if "error" in msg:
                    err = msg["error"] or {}
                    code = err.get("code")
                    text = str(err.get("message") or err)
                    if code == -32000 or "login" in text.lower() or "auth" in text.lower():
                        raise SubscriptionAuthError(text)
                    raise ProviderError(f"ACP {method} error ({code}): {text}")
                return msg.get("result") or {}

    def _try_optional_rpc(self, method: str, params: dict[str, Any]) -> None:
        assert self._transport is not None
        rid = self._next_id()
        self._transport.send_json({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        while True:
            msg = self._transport.next_json(timeout=5.0)
            if msg is None:
                raise ProviderError(f"ACP server closed during {method}")
            if msg.get("id") == rid and "method" not in msg:
                if "error" in msg:
                    code = (msg["error"] or {}).get("code")
                    # AcpMock only implements core ACP methods and returns -32601 for set_mode/set_model
                    if code == -32601:
                        return
                    raise LockdownViolationError(f"ACP {method} rejected: {msg['error']}")
                return

    def open_session(self, model: str | None = None) -> str:
        self.start()
        res = self._rpc(
            "session/new",
            {
                "cwd": str(self.workdir),
                "mcpServers": [],
            },
        )
        sid = res.get("sessionId")
        if not isinstance(sid, str) or not sid:
            raise ProviderError(f"ACP session/new returned invalid sessionId: {res}")
        self._try_optional_rpc("session/set_mode", {"sessionId": sid, "modeId": "plan"})
        chosen_model = model or self.model
        if chosen_model:
            self._try_optional_rpc("session/set_model", {"sessionId": sid, "modelId": chosen_model})
        return sid

    def cancel(self) -> None:
        """Send instant `session/cancel` notification for barge-in or human takeover."""
        self._cancelled.set()
        sid = self._active_session_id
        if self._transport is not None and self._transport.alive and sid:
            try:
                self._transport.send_json(
                    {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": sid}}
                )
            except ProviderError:
                pass

    def _select_reject_option(self, options: list[dict[str, Any]]) -> str:
        for opt in options:
            kind = str(opt.get("kind") or "").lower()
            oid = str(opt.get("optionId") or "")
            if "reject" in kind or "deny" in kind or oid.startswith(("reject", "deny")):
                return oid
        return "reject-once"

    def run_turn(
        self,
        prompt_text: str,
        *,
        images_png: list[bytes] | None = None,
        model: str | None = None,
        on_line: Callable[[str], None] | None = None,
        parse_grammar: bool = True,
        timeout: float = 15.0,
    ) -> TurnResult:
        self.start()
        assert self._transport is not None
        self._cancelled.clear()
        t0 = time.perf_counter()
        malformed_before = len(self._transport.malformed_lines)

        sid = self.open_session(model=model)
        self._active_session_id = sid

        blocks: list[dict[str, Any]] = []
        for png in images_png or []:
            blocks.append(
                {
                    "type": "image",
                    "mimeType": "image/png",
                    "data": base64.b64encode(png).decode("ascii"),
                }
            )
        blocks.append({"type": "text", "text": prompt_text})

        rid = self._next_id()
        self._transport.send_json(
            {
                "jsonrpc": "2.0",
                "id": rid,
                "method": "session/prompt",
                "params": {"sessionId": sid, "prompt": blocks},
            }
        )

        parser = IncrementalLineParser()
        raw_line_buf = ""
        emitted_lines: list[str] = []
        raw_chunks: list[str] = []
        denials: list[dict[str, Any]] = []
        ttfa_ms = 0.0
        stop_reason: str | None = None

        def _handle_new_lines(items: list[str]) -> None:
            nonlocal ttfa_ms
            for item in items:
                if not emitted_lines and ttfa_ms == 0.0:
                    ttfa_ms = (time.perf_counter() - t0) * 1000.0
                emitted_lines.append(item)
                if on_line is not None and not self._cancelled.is_set() and not denials:
                    on_line(item)

        try:
            while True:
                msg = self._transport.next_json(timeout=timeout)
                if msg is None:
                    rc = self._transport.proc.poll()
                    raise ProviderError(
                        f"ACP worker exited mid-turn (code={rc}): {self._transport.stderr_text()}"
                    )

                method = msg.get("method")
                if method == "session/update":
                    params = msg.get("params") or {}
                    if params.get("sessionId") != sid:
                        continue
                    upd = params.get("update") or {}
                    if upd.get("sessionUpdate") == "agent_message_chunk":
                        chunk = str((upd.get("content") or {}).get("text") or "")
                        raw_chunks.append(chunk)
                        if parse_grammar:
                            _handle_new_lines(parser.feed(chunk))
                        else:
                            raw_line_buf += chunk
                            ready: list[str] = []
                            while "\n" in raw_line_buf:
                                ln, raw_line_buf = raw_line_buf.split("\n", 1)
                                ln = ln.strip()
                                if ln:
                                    ready.append(ln)
                            _handle_new_lines(ready)
                    continue

                if method == "session/request_permission" and "id" in msg:
                    params = msg.get("params") or {}
                    reject_id = self._select_reject_option(params.get("options") or [])
                    self._transport.send_json(
                        {
                            "jsonrpc": "2.0",
                            "id": msg["id"],
                            "result": {
                                "outcome": {"outcome": "selected", "optionId": reject_id}
                            },
                        }
                    )
                    denials.append(
                        {
                            "method": "session/request_permission",
                            "toolCall": params.get("toolCall"),
                            "decision": reject_id,
                        }
                    )
                    continue

                if msg.get("id") == rid and method is None:
                    if "error" in msg:
                        err = msg["error"] or {}
                        code = err.get("code")
                        etext = str(err.get("message") or err)
                        if code == -32000 or "login" in etext.lower() or "auth" in etext.lower():
                            raise SubscriptionAuthError(etext)
                        raise ProviderError(f"ACP session/prompt error ({code}): {etext}")
                    res = msg.get("result") or {}
                    stop_reason = res.get("stopReason")
                    break

            if not self._cancelled.is_set():
                if parse_grammar:
                    _handle_new_lines(parser.flush())
                elif raw_line_buf.strip():
                    _handle_new_lines([raw_line_buf.strip()])
                    raw_line_buf = ""
        finally:
            self._active_session_id = None

        if denials and self.fail_on_tool_attempt:
            raise UnauthorizedToolAttemptError(
                f"Refused unauthorized ACP permission request: {denials}"
            )

        total_ms = (time.perf_counter() - t0) * 1000.0
        cancelled = self._cancelled.is_set() or stop_reason == "cancelled"
        new_malformed = self._transport.malformed_lines[malformed_before:]
        return TurnResult(
            provider=self.provider_name,
            model=model or self.model,
            lines=[] if (cancelled and not emitted_lines) else emitted_lines,
            raw_text="".join(raw_chunks),
            cancelled=cancelled,
            stop_reason=stop_reason,
            ttfa_ms=round(ttfa_ms or total_ms, 3),
            total_ms=round(total_ms, 3),
            permission_denials=denials,
            malformed_lines=new_malformed,
        )

    def close(self) -> int:
        if self._transport is None:
            return 0
        rc = self._transport.close()
        self._transport = None
        return rc

    def __enter__(self) -> "AgyAcpAdapter":
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()
