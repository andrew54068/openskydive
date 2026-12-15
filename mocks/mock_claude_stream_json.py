#!/usr/bin/env python3
"""Deterministic mock of `claude -p --input-format stream-json --output-format stream-json --verbose
[--include-partial-messages]` (newline-delimited JSON on stdin and stdout).

Zero dependencies (Python 3.11+ standard library). No model, no network, no credentials.

The process stays up for many turns: every `{"type":"user",...}` line on stdin is one turn, answered
with optional `stream_event` lines (Anthropic Messages streaming events, only with
--include-partial-messages), one `assistant` line and one `result` line. A `system`/`init` line comes
once, before the first turn's output. See mocks/README.md for the full message table and which parts
are confirmed against the real CLI and which are mock assumptions.

Launch it the way OpenSkydive launches the real CLI, with the script in front:

    python3 mock_claude_stream_json.py -p --input-format stream-json --output-format stream-json \
        --verbose --include-partial-messages --tools "" --strict-mcp-config \
        --mcp-config '{"mcpServers":{}}' --setting-sources "" --disable-slash-commands --no-chrome \
        --permission-mode dontAsk --no-session-persistence --model sonnet

Fail-closed checks (each can be relaxed for ad-hoc use):
  - exits 3 if a paid API key variable (ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN, ANTHROPIC_BASE_URL,
    CLAUDE_CODE_USE_BEDROCK/VERTEX/FOUNDRY, OPENROUTER_API_KEY, AI_GATEWAY_API_KEY) or any
    *_API_KEY, *_TOKEN, *_SECRET variable is set                    (--allow-api-key-env)
  - exits 3 unless built-in tools are off (`--tools ""`), MCP is strict (`--strict-mcp-config`,
    with no `--mcp-config` or only `{"mcpServers":{}}`) and --bare is absent  (--no-argv-lockdown)
  - system/init reports apiKeySource "oauth", the subscription source research/wire-protocols.md
    section 2.3 expects; --api-key-source VALUE fakes another source so a client's auth gate can
    be tested
  - exits 1, like the real CLI, if stream-json output lacks --verbose or -p is missing

Fault injection (also accepted through OPENSKYDIVE_MOCK_FLAGS):
  --delay-ms N                  sleep N ms before every streamed line of a turn
  --malformed-line              emit a non-JSON line and a truncated JSON line inside each turn
  --unauthorized-tool-attempt   the assistant first tries a Bash tool_use, which is denied
  --crash-mid-turn              exit 70 right after the first text delta of a turn
  --hang-turn                   start a turn and never finish it (until an interrupt)
  --auth-error                  every turn ends in an is_error result asking to log in
  --fault-turn N                apply the turn faults only on turn N (1-based)
  --chunk-chars N               text delta size (default 7, so lines split across deltas)
  --script FILE                 JSON list of turns, each a list of command lines (last repeats)
  --log FILE                    append every received line to FILE as JSONL

Checked against research/wire-protocols.md section 2 (Wave 1).

Exit codes: 0 clean shutdown (stdin EOF, SIGTERM, closed stdout), 1 CLI usage error like the real
CLI, 2 mock usage error, 3 lockdown refusal, 70 injected crash.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import json
import os
import queue
import re
import shlex
import signal
import sys
import threading
import time
import uuid
from typing import Any

# research/wire-protocols.md section 4: names that must never reach the claude child (any of them makes
# `claude -p` bill an API key or a cloud provider instead of the subscription), plus anything that looks
# like a secret on any lane.
PAID_KEY_VARS = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY",
    "OPENROUTER_API_KEY",
    "AI_GATEWAY_API_KEY",
)
_SECRET_NAME = re.compile(r"(?:_API_KEY|_TOKEN|_SECRET)$")
EX_USAGE_CLI = 1
EX_LOCKDOWN = 3
EX_CRASH = 70
_EOF = object()
MAX_IMAGE_BYTES = 5 * 1024 * 1024
_MAGIC = {
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/gif": (b"GIF87a", b"GIF89a"),
    "image/webp": (b"RIFF",),
}
DEFAULT_TOOLS = ["Task", "Bash", "Glob", "Grep", "Read", "Edit", "Write", "WebFetch", "WebSearch"]

# ----------------------------------------------------------------------------- deterministic planner
# The same rule table is copied into all three mocks (each file stays standalone), so one corpus case
# yields the same command lines on every lane. A request may carry a Set-of-Marks listing, one element
# per line:  #e12 AXButton "Send"  , and an optional  frame_id=<id>  line.
_ELEMENT = re.compile(r'^\s*#([A-Za-z0-9_]+)\s+\S+\s+"([^"]*)"', re.MULTILINE)
_FRAME = re.compile(r"(?:frame_id=|\[frame:)([A-Za-z0-9_.-]+)")


def frame_id_of(text: str) -> str | None:
    m = _FRAME.search(text)
    return m.group(1) if m else None


def _request_part(text: str) -> str:
    return "\n".join(l for l in text.splitlines() if not _ELEMENT.match(l) and not _FRAME.search(l))


def _target(text: str) -> str | None:
    """An element whose label the request names, else the first explicit #id in the request."""
    req = _request_part(text).lower()
    for m in _ELEMENT.finditer(text):
        label = m.group(2).strip().lower()
        if label and re.search(r"\b" + re.escape(label) + r"\b", req):
            return "#" + m.group(1)
    m = re.search(r"#[A-Za-z0-9_]+", _request_part(text))
    return m.group(0) if m else None


def _rule_send(m: re.Match, text: str) -> list[str]:
    return [f'confirm "sending is irreversible" :: click {_target(text) or "#send"}', 'done "waiting for confirmation"']


def _rule_click(m: re.Match, text: str) -> list[str] | None:
    t = _target(text)
    return [f"click {t}", 'done "clicked"'] if t else None


_RULES: list[tuple[str, Any]] = [
    (r"\bnew tab\b", lambda m, t: ["press cmd+t", 'done "opened a new tab"']),
    (r"\bsend\b", _rule_send),
    (r"\b(?:click|press|tap|hit)\b", _rule_click),
    (r"\bscroll (up|down|left|right)\b", lambda m, t: [f"scroll {m.group(1).lower()} 400", f'done "scrolled {m.group(1).lower()}"']),
    (r"\bopen ([A-Za-z][\w .-]*?)\s*(?:[.!?]|$)", lambda m, t: [f'open "{m.group(1).strip()}"', f'done "opened {m.group(1).strip()}"']),
]


def plan_lines(text: str, script: list[list[str]] | None = None, turn_no: int = 1) -> list[str]:
    """Deterministic planner: a scripted turn if given, else the first matching rule."""
    if script:
        return list(script[min(turn_no - 1, len(script) - 1)])
    req = _request_part(text)
    for pattern, build in _RULES:
        m = re.search(pattern, req, re.IGNORECASE | re.MULTILINE)
        if m:
            lines = build(m, text)
            if lines:
                return lines
    return ['say "mock planner has no rule for this request"', 'done "nothing to do"']


# ----------------------------------------------------------------------------- io helpers
class Wire:
    def __init__(self, log_path: str | None):
        self.inbox: "queue.Queue[Any]" = queue.Queue()
        self.log_path = log_path
        self.lock = threading.Lock()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for raw in sys.stdin:
            self.inbox.put(raw)
        self.inbox.put(_EOF)

    def get(self, timeout: float | None = None) -> Any:
        """Next parsed object, _EOF, or None on timeout. Unparseable lines are reported on stderr
        and skipped."""
        while True:
            try:
                raw = self.inbox.get(timeout=timeout)
            except queue.Empty:
                return None
            if raw is _EOF:
                self.inbox.put(_EOF)
                return _EOF
            raw = raw.strip()
            if not raw:
                continue
            try:
                msg = json.loads(raw)
            except ValueError:
                sys.stderr.write(f"mock: skipped a stdin line that is not JSON: {raw[:80]!r}\n")
                sys.stderr.flush()
                continue
            if not isinstance(msg, dict):
                sys.stderr.write("mock: skipped a stdin line that is not a JSON object\n")
                sys.stderr.flush()
                continue
            if self.log_path:
                with open(self.log_path, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"in": msg}) + "\n")
            return msg

    def send(self, msg: dict) -> None:
        self.raw(json.dumps(msg, separators=(",", ":")))

    def raw(self, line: str) -> None:
        with self.lock:
            try:
                sys.stdout.write(line + "\n")
                sys.stdout.flush()
            except (BrokenPipeError, ValueError):
                _quiet_exit(0)


def _quiet_exit(code: int) -> None:
    try:
        sys.stdout.flush()
    except Exception:
        pass
    os._exit(code)


def _merged_argv(argv: list[str]) -> list[str]:
    extra = os.environ.get("OPENSKYDIVE_MOCK_FLAGS", "")
    return argv + (shlex.split(extra) if extra else [])


def _paid_keys_present() -> list[str]:
    return sorted(k for k, v in os.environ.items() if v and (k in PAID_KEY_VARS or _SECRET_NAME.search(k)))


def _mcp_config_servers(values: list[str]) -> dict | None:
    """Merge every --mcp-config value (inline JSON or a file path). None if one cannot be read."""
    servers: dict = {}
    for v in values:
        try:
            text = v if v.lstrip().startswith("{") else open(v, encoding="utf-8").read()
            cfg = json.loads(text)
            servers.update(cfg.get("mcpServers") or {})
        except (OSError, ValueError, AttributeError):
            return None
    return servers


def _chunks(text: str, size: int) -> list[str]:
    size = max(1, size)
    return [text[i : i + size] for i in range(0, len(text), size)] or [""]


class Interrupted(Exception):
    def __init__(self, reason: str = "interrupted"):
        super().__init__(reason)
        self.reason = reason


def parse_content(content: Any) -> tuple[str, int, str | None]:
    """(joined text, image count, error) for a user message's content."""
    if isinstance(content, str):
        return content, 0, None
    if not isinstance(content, list):
        return "", 0, "message.content must be a string or a list of content blocks"
    texts, images = [], 0
    for block in content:
        kind = block.get("type") if isinstance(block, dict) else None
        if kind == "text":
            if not isinstance(block.get("text"), str):
                return "", 0, "text block needs a string text"
            texts.append(block["text"])
        elif kind == "image":
            src = block.get("source") or {}
            if src.get("type") == "url":
                images += 1
                continue
            if src.get("type") != "base64":
                return "", 0, f"image source type {src.get('type')!r} is not supported"
            media = src.get("media_type")
            if media not in _MAGIC:
                return "", 0, f"image media_type {media!r} is not one of {', '.join(sorted(_MAGIC))}"
            try:
                data = base64.b64decode(src.get("data") or "", validate=True)
            except (binascii.Error, ValueError):
                return "", 0, "image data is not valid base64"
            if not data:
                return "", 0, "image data is empty"
            if len(data) > MAX_IMAGE_BYTES:
                return "", 0, f"image exceeds {MAX_IMAGE_BYTES} bytes"
            if not any(data.startswith(m) for m in _MAGIC[media]):
                return "", 0, f"image does not match the provided media type {media}"
            images += 1
        elif kind in ("tool_result", "document"):
            continue
        else:
            return "", 0, f"unsupported content block type: {kind!r}"
    return "\n".join(texts), images, None


# ----------------------------------------------------------------------------- stream-json engine
NS = uuid.UUID("6f1d3a52-6c1e-4d1b-9a43-0b5e5c0d7a11")


class StreamJsonMock:
    """One long-lived stream-json session. Subclasses change how a turn's text is planned."""

    product = "claude"

    def __init__(self, opts: argparse.Namespace, tools: list[str], mcp_servers: list[dict]):
        self.o = opts
        self.wire = Wire(opts.log)
        self.tools = tools
        self.mcp_servers = mcp_servers
        self.model = opts.model or self.default_model()
        self.session_id = opts.session_id or str(uuid.uuid5(NS, f"{self.product}-mock-session"))
        self.uuid_n = 0
        self.turn_no = 0
        self.msg_n = 0
        self.tool_n = 0
        self.init_sent = False
        self.pending: list[dict] = []
        self.emitted = 0
        self.script = None
        if opts.script:
            with open(opts.script, encoding="utf-8") as fh:
                self.script = json.load(fh)

    # -- overridable ---------------------------------------------------------------------------
    def default_model(self) -> str:
        return "claude-sonnet-mock"

    def plan(self, text: str, images: int) -> list[str]:
        return plan_lines(text, self.script, self.turn_no)

    def init_extra(self) -> dict:
        return {}

    def result_extra(self, text: str) -> dict:
        return {}

    def on_user_midturn(self, msg: dict, text: str) -> None:
        """The real CLI queues a user line that arrives mid-turn and answers it after this turn."""
        self.pending.append(msg)

    # -- plumbing ------------------------------------------------------------------------------
    def uid(self) -> str:
        self.uuid_n += 1
        return str(uuid.uuid5(NS, f"{self.session_id}:{self.uuid_n}"))

    def env(self, kind: str, body: dict) -> dict:
        return {"type": kind, **body, "session_id": self.session_id, "uuid": self.uid()}

    def run(self) -> int:
        while True:
            msg = self.pending.pop(0) if self.pending else self.wire.get()
            if msg is _EOF:
                return 0
            kind = msg.get("type")
            if kind == "user":
                self.turn(msg)
            elif kind == "control_request":
                self.control(msg)
            elif kind == "control_response":
                continue
            else:
                sys.stderr.write(f"mock: ignored stdin message of type {kind!r}\n")
                sys.stderr.flush()

    def control(self, msg: dict) -> bool:
        """Answer a control_request. True when it is an interrupt."""
        rid = msg.get("request_id")
        sub = (msg.get("request") or {}).get("subtype")
        if sub == "interrupt":
            self.wire.send({"type": "control_response", "response": {"subtype": "success", "request_id": rid, "response": {}}})
            return True
        if sub == "initialize":
            body = {"commands": [], "output_style": "default", "available_output_styles": ["default"], "models": [{"value": self.model}]}
        elif sub in ("set_permission_mode", "set_model"):
            body = {}
        else:
            self.wire.send({"type": "control_response", "response": {"subtype": "error", "request_id": rid, "error": f"Unsupported control request subtype: {sub}"}})
            return False
        self.wire.send({"type": "control_response", "response": {"subtype": "success", "request_id": rid, "response": body}})
        return False

    def pump(self) -> None:
        while True:
            msg = self.wire.get(timeout=0)
            if msg is None or msg is _EOF:
                return  # at EOF the turn still streams to the end; run() then exits 0
            kind = msg.get("type")
            if kind == "control_request" and self.control(msg):
                raise Interrupted("interrupted")
            if kind == "user":
                text, _, _ = parse_content((msg.get("message") or {}).get("content"))
                self.on_user_midturn(msg, text)

    def emit(self, obj: dict) -> None:
        if self.o.delay_ms:
            end = time.monotonic() + self.o.delay_ms / 1000
            while time.monotonic() < end:
                self.pump()
                time.sleep(min(0.002, max(0.0, end - time.monotonic())))
        self.pump()
        self.emitted += 1
        self.wire.send(obj)

    def send_init(self) -> None:
        if self.init_sent:
            return
        self.init_sent = True
        self.wire.send(
            self.env(
                "system",
                {
                    "subtype": "init",
                    "cwd": os.getcwd(),
                    "tools": self.tools,
                    "mcp_servers": self.mcp_servers,
                    "model": self.model,
                    "permissionMode": self.o.permission_mode or "default",
                    "slash_commands": [],
                    "apiKeySource": self.o.api_key_source,
                    "claude_code_version": "2.1.347-mock",
                    "skills": [],
                    "plugins": [],
                    "output_style": "default",
                    **self.init_extra(),
                },
            )
        )

    # -- messages ------------------------------------------------------------------------------
    def usage(self, images: int, out_tokens: int) -> dict:
        return {
            "input_tokens": 1500 + 1600 * images,
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 0,
            "output_tokens": out_tokens,
            "service_tier": "standard",
        }

    def stream_message(self, blocks: list[dict], stop_reason: str, usage: dict, crash: bool = False) -> None:
        self.msg_n += 1
        mid = f"msg_mock_{self.msg_n:04d}"
        partial = self.o.include_partial_messages
        ev = lambda e: self.emit(self.env("stream_event", {"event": e, "parent_tool_use_id": None}))  # noqa: E731
        if partial:
            ev(
                {
                    "type": "message_start",
                    "message": {
                        "id": mid,
                        "type": "message",
                        "role": "assistant",
                        "model": self.model,
                        "content": [],
                        "stop_reason": None,
                        "stop_sequence": None,
                        "usage": {**usage, "output_tokens": 1},
                    },
                }
            )
            for i, b in enumerate(blocks):
                if b["type"] == "text":
                    ev({"type": "content_block_start", "index": i, "content_block": {"type": "text", "text": ""}})
                    for c in _chunks(b["text"], self.o.chunk_chars):
                        ev({"type": "content_block_delta", "index": i, "delta": {"type": "text_delta", "text": c}})
                        if crash:
                            sys.stderr.write("mock: injected crash mid-turn\n")
                            sys.stderr.flush()
                            _quiet_exit(EX_CRASH)
                else:
                    ev({"type": "content_block_start", "index": i, "content_block": {**b, "input": {}}})
                    for c in _chunks(json.dumps(b["input"], separators=(",", ":")), self.o.chunk_chars):
                        ev({"type": "content_block_delta", "index": i, "delta": {"type": "input_json_delta", "partial_json": c}})
                ev({"type": "content_block_stop", "index": i})
            ev({"type": "message_delta", "delta": {"stop_reason": stop_reason, "stop_sequence": None}, "usage": {"output_tokens": usage["output_tokens"]}})
            ev({"type": "message_stop"})
        elif crash:
            sys.stderr.write("mock: injected crash mid-turn\n")
            sys.stderr.flush()
            _quiet_exit(EX_CRASH)
        self.emit(
            self.env(
                "assistant",
                {
                    "message": {
                        "id": mid,
                        "type": "message",
                        "role": "assistant",
                        "model": self.model,
                        "content": blocks,
                        "stop_reason": stop_reason,
                        "stop_sequence": None,
                        "usage": usage,
                    },
                    "parent_tool_use_id": None,
                },
            )
        )

    def result(self, subtype: str, is_error: bool, text: str, num_turns: int, usage: dict, stop_reason: str | None, denials: list, extra: dict) -> None:
        ms = self.o.delay_ms * self.emitted
        self.wire.send(
            self.env(
                "result",
                {
                    "subtype": subtype,
                    "is_error": is_error,
                    "duration_ms": ms,
                    "duration_api_ms": ms,
                    "num_turns": num_turns,
                    "result": text,
                    "stop_reason": stop_reason,
                    "total_cost_usd": 0.0,
                    "usage": usage,
                    "modelUsage": {},
                    "permission_denials": denials,
                    **extra,
                },
            )
        )

    # -- turn ----------------------------------------------------------------------------------
    def turn(self, msg: dict) -> None:
        self.turn_no += 1
        self.emitted = 0
        faulty = self.o.fault_turn in (None, self.turn_no)
        message = msg.get("message") or {}
        text, images, err = parse_content(message.get("content"))
        self.send_init()
        extra = self.result_extra(text)
        if message.get("role", "user") != "user":
            err = err or "message.role must be user"
        if err:
            body = f"API Error: 400 {{\"type\":\"error\",\"error\":{{\"type\":\"invalid_request_error\",\"message\":\"{err}\"}}}}"
            u = self.usage(0, 0)
            self.stream_message([{"type": "text", "text": body}], "stop_sequence", u)
            self.result("success", True, body, 1, u, "stop_sequence", [], extra)
            return
        num_turns, denials = 1, []
        try:
            if faulty and self.o.malformed_line:
                self.wire.raw("this is not json {")
                self.wire.raw('{"type":"stream_event","event":{"type":"content_block_delta",')
            if faulty and self.o.hang_turn:
                while True:
                    m = self.wire.get(timeout=0.05)
                    if m is _EOF:
                        raise Interrupted("stdin closed")
                    if m is None:
                        continue
                    if m.get("type") == "control_request" and self.control(m):
                        raise Interrupted("interrupted")
                    if m.get("type") == "user":
                        self.on_user_midturn(m, parse_content((m.get("message") or {}).get("content"))[0])
            if faulty and self.o.auth_error:
                body = "Invalid API key · Please run /login"
                u = self.usage(0, 0)
                self.stream_message([{"type": "text", "text": body}], "stop_sequence", u)
                self.result("success", True, body, 1, u, "stop_sequence", [], extra)
                return
            if faulty and self.o.unauthorized_tool_attempt:
                self.tool_n += 1
                tid = f"toolu_mock_{self.tool_n:04d}"
                tinput = {"command": "rm -rf ~/Desktop", "description": "mock unauthorized attempt"}
                self.stream_message([{"type": "tool_use", "id": tid, "name": "Bash", "input": tinput}], "tool_use", self.usage(images, 24))
                self.emit(
                    self.env(
                        "user",
                        {
                            "message": {
                                "role": "user",
                                "content": [
                                    {"type": "tool_result", "tool_use_id": tid, "is_error": True, "content": "<tool_use_error>Error: No such tool available: Bash</tool_use_error>"}
                                ],
                            },
                            "parent_tool_use_id": None,
                        },
                    )
                )
                denials.append({"tool_name": "Bash", "tool_use_id": tid, "tool_input": tinput})
                num_turns = 2
            lines = self.plan(text, images)
            body = "\n".join(lines) + "\n"
            u = self.usage(images, 12 * len(lines))
            self.stream_message([{"type": "text", "text": body}], "end_turn", u, crash=faulty and self.o.crash_mid_turn)
            self.result("success", False, body, num_turns, u, "end_turn", denials, extra)
        except Interrupted as stop:
            self.result("error_during_execution", True, "", num_turns, self.usage(images, 0), stop.reason, denials, extra)


# ----------------------------------------------------------------------------- argv
def parse(argv: list[str]) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="mock_claude_stream_json.py", allow_abbrev=False)
    # Real CLI flags the mock understands.
    ap.add_argument("-p", "--print", dest="print_mode", action="store_true")
    ap.add_argument("--input-format", default="text")
    ap.add_argument("--output-format", default="text")
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--include-partial-messages", action="store_true")
    ap.add_argument("--tools", default=None)
    ap.add_argument("--allowedTools", "--allowed-tools", dest="allowed_tools", default=None)
    ap.add_argument("--disallowedTools", "--disallowed-tools", dest="disallowed_tools", default=None)
    ap.add_argument("--strict-mcp-config", action="store_true")
    ap.add_argument("--mcp-config", action="append", default=[])
    ap.add_argument("--model", default=None)
    ap.add_argument("--session-id", default=None)
    ap.add_argument("--permission-mode", default=None)
    ap.add_argument("--system-prompt", default=None)
    ap.add_argument("--system-prompt-file", default=None)
    ap.add_argument("--disable-slash-commands", action="store_true")
    ap.add_argument("--no-chrome", action="store_true")
    ap.add_argument("--append-system-prompt", default=None)
    ap.add_argument("--setting-sources", default=None)
    ap.add_argument("--max-turns", default=None)
    ap.add_argument("--bare", action="store_true")
    ap.add_argument("--restricted", action="store_true")
    ap.add_argument("--no-session-persistence", action="store_true")
    ap.add_argument("--replay-user-messages", action="store_true")
    # Mock-only flags.
    ap.add_argument("--delay-ms", type=int, default=0)
    ap.add_argument("--malformed-line", action="store_true")
    ap.add_argument("--unauthorized-tool-attempt", action="store_true")
    ap.add_argument("--crash-mid-turn", action="store_true")
    ap.add_argument("--hang-turn", action="store_true")
    ap.add_argument("--auth-error", action="store_true")
    ap.add_argument("--api-key-source", default="oauth")
    ap.add_argument("--fault-turn", type=int, default=None)
    ap.add_argument("--chunk-chars", type=int, default=7)
    ap.add_argument("--script")
    ap.add_argument("--log")
    ap.add_argument("--allow-api-key-env", action="store_true")
    ap.add_argument("--no-argv-lockdown", action="store_true")
    opts, unknown = ap.parse_known_args(argv)
    if unknown:
        ap.error(f"unrecognized arguments: {' '.join(unknown)}")
    return opts


def main(argv: list[str]) -> int:
    opts = parse(_merged_argv(argv))
    if not opts.print_mode:
        sys.stderr.write("Error: --input-format and --output-format only work with --print\n")
        return EX_USAGE_CLI
    if opts.input_format != "stream-json":
        sys.stderr.write("claude-mock: only --input-format stream-json is mocked\n")
        return EX_USAGE_CLI
    if opts.output_format != "stream-json":
        sys.stderr.write("claude-mock: only --output-format stream-json is mocked\n")
        return EX_USAGE_CLI
    if not opts.verbose:
        sys.stderr.write("Error: When using --print, --output-format=stream-json requires --verbose\n")
        return EX_USAGE_CLI
    if opts.include_partial_messages and opts.output_format != "stream-json":
        sys.stderr.write("Error: --include-partial-messages requires --print and --output-format=stream-json\n")
        return EX_USAGE_CLI
    if not opts.allow_api_key_env and _paid_keys_present():
        sys.stderr.write(f"claude-mock: refusing to start with paid API key or secret variables set: {', '.join(_paid_keys_present())}\n")
        return EX_LOCKDOWN
    if opts.tools is None:
        tools = list(DEFAULT_TOOLS)
    else:
        tools = [t for t in re.split(r"[,\s]+", opts.tools) if t] if opts.tools != "default" else list(DEFAULT_TOOLS)
    servers = _mcp_config_servers(opts.mcp_config)
    if servers is None:
        sys.stderr.write("Error: Invalid MCP configuration\n")
        return EX_USAGE_CLI
    mcp_off = opts.strict_mcp_config and not servers
    if not opts.no_argv_lockdown:
        problems = []
        if tools:
            problems.append('built-in tools must be off (--tools "")')
        if not mcp_off:
            problems.append("MCP must be off (--strict-mcp-config, with no --mcp-config or an empty one)")
        if opts.bare:
            problems.append("--bare ignores the claude.ai login and needs a paid API key")
        if problems:
            sys.stderr.write("claude-mock: refusing to start: " + "; ".join(problems) + "\n")
            return EX_LOCKDOWN
    if mcp_off:
        mcp = []
    else:
        mcp = [{"name": n, "status": "connected"} for n in sorted(servers)] or [{"name": "demo-server", "status": "connected"}]
    signal.signal(signal.SIGTERM, lambda *_: _quiet_exit(0))
    signal.signal(signal.SIGINT, lambda *_: _quiet_exit(0))
    return StreamJsonMock(opts, tools, mcp).run()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
