"""Persistent warm Google Antigravity `stream-json` adapter supporting both real `agy` wire events
(`init`, `step_update`, `result`) and `mocks/mock_agy_stream_json.py` events (`system`/`init`,
`stream_event`, `result`), plus mid-utterance `frame_id` preemption."""

from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable

from ..grammar import IncrementalLineParser
from .base import (
    ProviderError,
    SubscriptionAuthError,
    TurnResult,
    UnauthorizedToolAttemptError,
    WarmProcessTransport,
    is_mock_command,
)
from .env_guard import ensure_isolated_workdir

_FRAME_RE = re.compile(r"(?:frame_id=|\[frame:)([A-Za-z0-9_.-]+)")


def extract_frame_id(text: str) -> str | None:
    m = _FRAME_RE.search(text or "")
    return m.group(1) if m else None


class AgyStreamAdapter:
    """Warm NDJSON adapter for `agy --input-format stream-json --output-format stream-json`."""

    provider_name = "agy_stream"

    def __init__(
        self,
        command: list[str] | None = None,
        *,
        model: str = "gemini-4-hydrogen-low",
        extra_args: list[str] | None = None,
        extra_env: dict[str, str] | None = None,
        workdir: str | Path = "/tmp/openskydive-workdir",
        fail_on_tool_attempt: bool = True,
    ) -> None:
        self.base_command = list(command) if command else ["agy"]
        self.model = model
        self.extra_args = list(extra_args or [])
        self.extra_env = dict(extra_env or {})
        self.workdir = ensure_isolated_workdir(workdir)
        self.fail_on_tool_attempt = fail_on_tool_attempt

        self._transport: WarmProcessTransport | None = None
        self._ctrl_seq = 0
        self._state_lock = threading.Lock()
        self._latest_frame_id: str | None = None
        self._preempt_prompt: str | None = None
        self._cancelled = threading.Event()
        self.session_meta: dict[str, Any] = {}

    @staticmethod
    def production_argv(executable: str = "agy", model: str = "gemini-4-hydrogen-low") -> list[str]:
        # Note: never combine `*-low` model IDs with `--effort` on `agy`
        return [
            executable,
            "--model",
            model,
            "--disable-slash-commands",
            "--mode",
            "plan",
            "--settings",
            json.dumps({"permissions": {"deny": ["*"]}}, separators=(",", ":")),
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
        ]

    def build_launch_argv(self) -> list[str]:
        if is_mock_command(self.base_command):
            argv = [
                *self.base_command,
                "--disable-slash-commands",
                "--mode",
                "plan",
                "--settings",
                json.dumps({"permissions": {"deny": ["*"]}}, separators=(",", ":")),
                "--input-format",
                "stream-json",
                "--output-format",
                "stream-json",
            ]
            if self.model:
                argv.extend(["--model", self.model])
            argv.extend(self.extra_args)
            return argv
        return [*self.production_argv(self.base_command[0], self.model), *self.extra_args]

    def start(self) -> None:
        if self._transport is not None and self._transport.alive:
            return
        self._transport = WarmProcessTransport(
            self.build_launch_argv(),
            extra_env=self.extra_env,
            workdir=self.workdir,
        )

    @staticmethod
    def format_user_envelope(prompt_text: str) -> dict[str, Any]:
        """Real `agy` and Wave-1 spec user envelope (`event: "user"`)."""
        return {
            "event": "user",
            "message": {
                "role": "user",
                "content": [{"type": "text", "text": prompt_text}],
            },
        }

    def preempt_with_frame(self, new_prompt_text: str, frame_id: str | None = None) -> None:
        """Cancel the stale in-flight stream-json worker and schedule `new_prompt_text` on a fresh worker.

        Per `research/wire-protocols.md` §3.1, `agy -p --input-format stream-json` has no in-stream
        interrupt (sending `control_request` exits 2), so mid-utterance screen-flip cancellation kills
        the stale worker immediately and respawns a clean session with the fresh frame.
        """
        fid = frame_id or extract_frame_id(new_prompt_text)
        with self._state_lock:
            self._latest_frame_id = fid
            self._preempt_prompt = new_prompt_text
        self.close()

    def cancel(self) -> None:
        self._cancelled.set()
        self.close()

    def _is_stale_frame(self, turn_frame_id: str | None) -> bool:
        with self._state_lock:
            latest = self._latest_frame_id
        return bool(turn_frame_id is not None and latest is not None and turn_frame_id != latest)

    def _read_single_turn(
        self,
        *,
        expected_frame_id: str | None,
        on_line: Callable[[str], None] | None,
        parse_grammar: bool,
        on_first_delta: Callable[[], None] | None,
        timeout: float,
    ) -> TurnResult:
        assert self._transport is not None
        t0 = time.perf_counter()
        malformed_before = len(self._transport.malformed_lines)
        parser = IncrementalLineParser()
        raw_line_buf = ""
        emitted_lines: list[str] = []
        raw_chunks: list[str] = []
        denials: list[dict[str, Any]] = []
        usage: dict[str, Any] = {}
        ttfa_ms = 0.0
        saw_first_delta = False

        def _deliver(items: list[str]) -> None:
            nonlocal ttfa_ms
            if self._cancelled.is_set() or self._is_stale_frame(expected_frame_id):
                return
            for item in items:
                if not emitted_lines and ttfa_ms == 0.0:
                    ttfa_ms = (time.perf_counter() - t0) * 1000.0
                emitted_lines.append(item)
                if on_line is not None and not denials:
                    on_line(item)

        def _consume_delta(delta: str) -> None:
            nonlocal raw_line_buf, saw_first_delta
            if not delta:
                return
            raw_chunks.append(delta)
            if not saw_first_delta:
                saw_first_delta = True
                if on_first_delta is not None:
                    on_first_delta()
            if self._is_stale_frame(expected_frame_id):
                return
            if parse_grammar:
                _deliver(parser.feed(delta))
            else:
                raw_line_buf += delta
                ready: list[str] = []
                while "\n" in raw_line_buf:
                    ln, raw_line_buf = raw_line_buf.split("\n", 1)
                    ln = ln.strip()
                    if ln:
                        ready.append(ln)
                _deliver(ready)

        while True:
            tx = self._transport
            msg = tx.next_json(timeout=timeout) if tx is not None else None
            if msg is None:
                if self._is_stale_frame(expected_frame_id):
                    total_ms = (time.perf_counter() - t0) * 1000.0
                    with self._state_lock:
                        sup_by = self._latest_frame_id
                    return TurnResult(
                        provider=self.provider_name,
                        model=self.model,
                        lines=[],
                        raw_text="",
                        cancelled=False,
                        superseded=True,
                        frame_id=expected_frame_id,
                        superseded_by_frame_id=sup_by,
                        stop_reason="superseded",
                        ttfa_ms=round(ttfa_ms or total_ms, 3),
                        total_ms=round(total_ms, 3),
                    )
                if self._cancelled.is_set():
                    total_ms = (time.perf_counter() - t0) * 1000.0
                    return TurnResult(
                        provider=self.provider_name,
                        model=self.model,
                        lines=[],
                        raw_text="",
                        cancelled=True,
                        frame_id=expected_frame_id,
                        stop_reason="cancelled",
                        ttfa_ms=round(ttfa_ms or total_ms, 3),
                        total_ms=round(total_ms, 3),
                    )
                rc = tx.proc.poll() if tx is not None else -1
                err_txt = tx.stderr_text() if tx is not None else "transport closed"
                raise ProviderError(
                    f"agy stream-json worker exited mid-turn (code={rc}): {err_txt}"
                )

            mtype = msg.get("type")
            mevent = msg.get("event")

            # 1. Init messages (mock `type == "system"` or real `event == "init"`)
            if (mtype == "system" and msg.get("subtype") == "init") or mevent == "init":
                self.session_meta = dict(msg)
                continue

            if mtype == "control_response":
                continue

            # 2. Real `agy` streaming delta (`{"event": "step_update", "step_update": {"text_delta": ...}}`)
            if mevent == "step_update" and isinstance(msg.get("step_update"), dict):
                su = msg["step_update"]
                if su.get("step_type") in (None, "agent_response") and isinstance(
                    su.get("text_delta"), str
                ):
                    _consume_delta(su["text_delta"])
                continue

            # 3. Mock `stream_event` delta
            if mtype == "stream_event" and isinstance(msg.get("event"), dict):
                ev = msg["event"]
                if ev.get("type") == "content_block_delta":
                    delta_obj = ev.get("delta") or {}
                    if delta_obj.get("type") == "text_delta":
                        _consume_delta(str(delta_obj.get("text") or ""))
                continue

            # 4. Full assistant message fallback (if partial messages were disabled)
            if mtype == "assistant" and isinstance(msg.get("message"), dict):
                blocks = msg["message"].get("content") or []
                for blk in blocks:
                    if isinstance(blk, dict) and blk.get("type") == "tool_use":
                        denials.append(
                            {
                                "tool_name": blk.get("name"),
                                "tool_use_id": blk.get("id"),
                                "tool_input": blk.get("input"),
                            }
                        )
                    elif (
                        isinstance(blk, dict)
                        and blk.get("type") == "text"
                        and not raw_chunks
                        and isinstance(blk.get("text"), str)
                    ):
                        _consume_delta(blk["text"])
                continue

            # 5. Turn completion (`type == "result"` or `event == "result"`)
            if mtype == "result" or mevent == "result":
                res_body = msg.get("result")
                if isinstance(res_body, dict):
                    # Real agy `{"event": "result", "result": {"status": "SUCCESS", "response": ...}}`
                    status = str(res_body.get("status") or "SUCCESS")
                    is_error = status.upper() not in ("SUCCESS", "OK")
                    result_text = str(res_body.get("response") or res_body.get("text") or "")
                    stop_reason = res_body.get("stop_reason") or status.lower()
                    usage = res_body.get("usage") or {}
                    frame_id = res_body.get("frame_id", expected_frame_id)
                    superseded_by = res_body.get("superseded_by_frame_id")
                else:
                    is_error = bool(msg.get("is_error"))
                    result_text = str(res_body or "")
                    stop_reason = msg.get("stop_reason")
                    usage = msg.get("usage") or {}
                    for d in msg.get("permission_denials") or []:
                        if d not in denials:
                            denials.append(d)
                    frame_id = msg.get("frame_id", expected_frame_id)
                    superseded_by = msg.get("superseded_by_frame_id")

                superseded = stop_reason == "superseded" or self._is_stale_frame(frame_id)
                cancelled = self._cancelled.is_set() or stop_reason == "interrupted"

                if not superseded and not cancelled:
                    if not raw_chunks and result_text and not is_error:
                        _consume_delta(result_text)
                    if parse_grammar:
                        _deliver(parser.flush())
                    elif raw_line_buf.strip():
                        _deliver([raw_line_buf.strip()])
                        raw_line_buf = ""

                if is_error and not superseded and not cancelled:
                    if "/login" in result_text or "Invalid API key" in result_text:
                        raise SubscriptionAuthError(result_text)
                    raise ProviderError(f"agy stream-json turn error: {result_text}")

                if denials and self.fail_on_tool_attempt:
                    raise UnauthorizedToolAttemptError(
                        f"agy stream-json unauthorized tool attempt denied: {denials}"
                    )

                total_ms = (time.perf_counter() - t0) * 1000.0
                new_malformed = self._transport.malformed_lines[malformed_before:]
                return TurnResult(
                    provider=self.provider_name,
                    model=self.model,
                    lines=[] if superseded else emitted_lines,
                    raw_text="".join(raw_chunks) or result_text,
                    cancelled=cancelled,
                    superseded=superseded,
                    frame_id=frame_id,
                    superseded_by_frame_id=superseded_by,
                    stop_reason=stop_reason,
                    ttfa_ms=round(ttfa_ms or total_ms, 3),
                    total_ms=round(total_ms, 3),
                    permission_denials=denials,
                    malformed_lines=new_malformed,
                    usage=usage,
                )

    def run_turn(
        self,
        prompt_text: str,
        *,
        on_line: Callable[[str], None] | None = None,
        parse_grammar: bool = True,
        on_first_delta: Callable[[], None] | None = None,
        follow_preemption: bool = True,
        timeout: float = 15.0,
    ) -> TurnResult:
        """Send one prompt turn and stream lines. If preempted mid-turn by a newer `frame_id`,
        kills the stale worker, discards stale lines, and runs the fresh turn on a respawned worker."""
        self._cancelled.clear()
        fid = extract_frame_id(prompt_text)
        with self._state_lock:
            self._latest_frame_id = fid
            self._preempt_prompt = None

        current_prompt = prompt_text
        while True:
            self.start()
            assert self._transport is not None
            self._transport.send_json(self.format_user_envelope(current_prompt))
            result = self._read_single_turn(
                expected_frame_id=fid,
                on_line=on_line,
                parse_grammar=parse_grammar,
                on_first_delta=on_first_delta,
                timeout=timeout,
            )
            on_first_delta = None
            if result.superseded and follow_preemption:
                with self._state_lock:
                    next_prompt = self._preempt_prompt
                    self._preempt_prompt = None
                    fid = result.superseded_by_frame_id or self._latest_frame_id
                if next_prompt:
                    current_prompt = next_prompt
                    continue
            return result

    def arbitrate(self, review_prompt: str, timeout: float = 10.0) -> list[str]:
        """Run an arbiter turn (`claude-sonnet-5-5-low` or fallback) returning verdict lines."""
        res = self.run_turn(review_prompt, parse_grammar=False, timeout=timeout)
        return res.lines

    def close(self) -> int:
        if self._transport is None:
            return 0
        rc = self._transport.close()
        self._transport = None
        return rc

    def __enter__(self) -> "AgyStreamAdapter":
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()
