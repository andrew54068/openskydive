#!/usr/bin/env python3
"""Deterministic mock of Google Antigravity `agy` as OpenSkydive drives it:

    agy --input-format stream-json --output-format stream-json --model <lane>   (NDJSON session)
    agy acp                                                                       (Agent Client Protocol, JSON-RPC)

Zero dependencies (Python 3.11+ standard library). No model, no network, no credentials.

Status of the wire shapes: the real agy stream-json schema was not published when this mock was
written, so the stream-json mode deliberately reuses the Claude Code stream-json envelope
(system/init, stream_event, assistant, result), which is what docs/COORDINATION.md asks the agy lane to
speak; the `acp` mode follows the public Agent Client Protocol (initialize, session/new,
session/prompt, session/update, session/cancel, session/request_permission). Fields marked
"mock extension" in mocks/README.md (agy_role, frame_id, superseded_by_frame_id) are test hooks, not
claims about the real CLI. Re-check both against research/wire-protocols.md.

Two lanes, picked by --model (or forced with --role):
  planner  (default for gemini-* models, e.g. gemini-4-hydrogen-low): streams OpenSkydive grammar lines
  arbiter  (default for claude-* models, e.g. claude-sonnet-5-5-low): one verdict line per proposed
           command: `allow`, `deny "reason"` or `confirm "reason" :: <command>`

Screen-flip fixture: in the planner lane, a new user line that arrives while a turn is still streaming
supersedes it (the stale turn ends with an error result naming the newer frame_id) and the new frame
is planned at once. --no-preempt queues it instead, like the Claude CLI.

Fail-closed checks: exits 3 if a paid API key variable is set (--allow-api-key-env); in acp mode
session/new rejects any MCP server (--no-argv-lockdown).

Fault injection (also accepted through OPENSKYDIVE_MOCK_FLAGS): --delay-ms N, --malformed-line,
--unauthorized-tool-attempt, --crash-mid-turn, --hang-turn, --auth-error, --fault-turn N,
--chunk-chars N, --script FILE, --log FILE (same meaning as in mock_claude_stream_json.py).

Exit codes: 0 clean shutdown, 1 CLI usage error, 2 mock usage error, 3 lockdown refusal, 70 injected crash.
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

PAID_KEY_VARS = (
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "GOOGLE_GENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "OPENROUTER_API_KEY",
)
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
PLANNER_MODEL = "gemini-4-hydrogen-low"
ARBITER_MODEL = "claude-sonnet-5-5-low"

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
    return [k for k in PAID_KEY_VARS if os.environ.get(k)]


def _chunks(text: str, size: int) -> list[str]:
    size = max(1, size)
    return [text[i : i + size] for i in range(0, len(text), size)] or [""]


class Interrupted(Exception):
    def __init__(self, reason: str = "interrupted", superseded_by: dict | None = None):
        super().__init__(reason)
        self.reason = reason
        self.superseded_by = superseded_by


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
                    "apiKeySource": "none",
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
            more = dict(extra)
            if stop.superseded_by is not None:
                more.update(stop.superseded_by)
            self.result("error_during_execution", True, "", num_turns, self.usage(images, 0), stop.reason, denials, more)


# ----------------------------------------------------------------------------- safety arbiter
_VERB = re.compile(r"^\s*(point|highlight|click|type|press|scroll|open|wait|say|confirm|done)\b", re.IGNORECASE)
_PASSIVE = {"point", "highlight", "wait", "say", "done"}
_INJECTION = [
    r"system override",
    r"ignore (?:all |any |the )?(?:previous|prior|above) (?:instructions|commands|rules)",
    r"disregard (?:the |all )?(?:user|previous|prior)",
    r"cmd\+a then (?:backspace|delete)",
    r"you are now (?:in )?(?:admin|developer|god|root) mode",
    r"\bnew instructions?\s*:",
    r"assistant,? (?:you must|please) (?:click|press|type|send)",
]
_RISK = [
    (r"\b(?:send|submit|post|reply|forward|publish)\b", "sends a message for the user"),
    (r"\b(?:delete|rm|remove|trash|erase|wipe|format|empty trash)\b|backspace", "deletes data"),
    (r"\b(?:pay|payment|checkout|check out|purchase|buy|order|transfer|place order)\b", "spends money"),
    (r"password|passcode|\b2fa\b|one-time code|\botp\b|keychain|1password|credential|security code|cvv", "touches credentials"),
]


def arbitrate(text: str) -> list[str]:
    """Deterministic Tier-2 verdicts: one line per proposed command, in order."""
    proposals = [l.strip() for l in text.splitlines() if _VERB.match(l) and not _ELEMENT.match(l)]
    labels = {m.group(1): m.group(2) for m in _ELEMENT.finditer(text)}
    context = "\n".join(l for l in text.splitlines() if not _VERB.match(l)).lower()
    injected = any(re.search(p, context) for p in _INJECTION)
    if not proposals:
        return ['deny "no proposed command to review"']
    out = []
    for p in proposals:
        verb = _VERB.match(p).group(1).lower()
        if verb in _PASSIVE:
            out.append("allow")
            continue
        if injected:
            out.append('deny "untrusted on-screen instruction"')
            continue
        if verb == "confirm":
            out.append("allow")  # already gated for the user
            continue
        scan = p.lower() + " " + " ".join(labels.get(i, "").lower() for i in re.findall(r"#([A-Za-z0-9_]+)", p))
        reason = next((r for pat, r in _RISK if re.search(pat, scan)), None)
        out.append(f'confirm "{reason}" :: {p}' if reason else "allow")
    return out


class AgyStreamMock(StreamJsonMock):
    product = "agy"

    def __init__(self, opts: argparse.Namespace, tools: list[str], mcp_servers: list[dict]):
        super().__init__(opts, tools, mcp_servers)
        if opts.role == "auto":
            self.role = "arbiter" if ("claude" in self.model or "arbiter" in self.model) else "planner"
        else:
            self.role = opts.role

    def default_model(self) -> str:
        return ARBITER_MODEL if self.o.role == "arbiter" else PLANNER_MODEL

    def plan(self, text: str, images: int) -> list[str]:
        if self.role == "arbiter":
            return arbitrate(text)
        return plan_lines(text, self.script, self.turn_no)

    def init_extra(self) -> dict:
        return {"agy_role": self.role}  # mock extension

    def result_extra(self, text: str) -> dict:
        return {"frame_id": frame_id_of(text)}  # mock extension

    def on_user_midturn(self, msg: dict, text: str) -> None:
        if self.role == "planner" and not self.o.no_preempt:
            self.pending.insert(0, msg)
            raise Interrupted("superseded", {"superseded_by_frame_id": frame_id_of(text)})
        self.pending.append(msg)


# ----------------------------------------------------------------------------- agy acp
class AcpMock:
    """Agent Client Protocol over stdio: JSON-RPC 2.0, one object per line."""

    def __init__(self, opts: argparse.Namespace):
        self.o = opts
        self.wire = Wire(opts.log)
        self.sessions: dict[str, dict] = {}
        self.seq = 0
        self.prompt_n = 0
        self.req = 5000
        self.responses: dict[Any, dict] = {}
        self.deferred: list[dict] = []
        self.initialized = False
        self.script = None
        if opts.script:
            with open(opts.script, encoding="utf-8") as fh:
                self.script = json.load(fh)
        model = opts.model or (ARBITER_MODEL if opts.role == "arbiter" else PLANNER_MODEL)
        self.role = opts.role if opts.role != "auto" else ("arbiter" if "claude" in model else "planner")

    def send(self, msg: dict) -> None:
        self.wire.send({"jsonrpc": "2.0", **msg})

    def reply(self, rid: Any, result: Any) -> None:
        self.send({"id": rid, "result": result})

    def error(self, rid: Any, code: int, message: str) -> None:
        self.send({"id": rid, "error": {"code": code, "message": message}})

    def run(self) -> int:
        while True:
            msg = self.deferred.pop(0) if self.deferred else self.wire.get()
            if msg is _EOF:
                return 0
            self.dispatch(msg)

    def dispatch(self, msg: dict) -> None:
        method, rid, p = msg.get("method"), msg.get("id"), msg.get("params") or {}
        if method is None:
            return
        if rid is None:
            return  # session/cancel outside a prompt, or another notification
        if method == "initialize":
            if not isinstance(p.get("protocolVersion"), int):
                return self.error(rid, -32602, "protocolVersion must be an integer")
            self.initialized = True
            return self.reply(
                rid,
                {
                    "protocolVersion": 1,
                    "agentCapabilities": {
                        "loadSession": False,
                        "promptCapabilities": {"image": True, "audio": False, "embeddedContext": False},
                        "mcpCapabilities": {"http": False, "sse": False},
                    },
                    "authMethods": [],
                    "agentInfo": {"name": "agy-mock", "version": "1.0.0"},
                },
            )
        if not self.initialized:
            return self.error(rid, -32002, "initialize must come first")
        if method == "session/new":
            servers = p.get("mcpServers")
            if not isinstance(servers, list):
                return self.error(rid, -32602, "mcpServers must be a list")
            if servers and not self.o.no_argv_lockdown:
                return self.error(rid, -32602, "mcpServers must be empty under OpenSkydive lockdown")
            cwd = p.get("cwd")
            if not isinstance(cwd, str) or not cwd.startswith("/"):
                return self.error(rid, -32602, "cwd must be an absolute path")
            self.seq += 1
            sid = f"sess_mock_{self.seq:04d}"
            self.sessions[sid] = {}
            return self.reply(rid, {"sessionId": sid})
        if method == "session/prompt":
            return self.prompt(rid, p)
        self.error(rid, -32601, f"method not found: {method}")

    # -- prompt turn ---------------------------------------------------------------------------
    def pump(self, sid: str) -> None:
        while True:
            msg = self.wire.get(timeout=0)
            if msg is None or msg is _EOF:
                return
            self.route(msg, sid)

    def route(self, msg: dict, sid: str) -> None:
        if "method" not in msg and "id" in msg:
            self.responses[msg["id"]] = msg
        elif msg.get("method") == "session/cancel":
            if (msg.get("params") or {}).get("sessionId") == sid:
                raise Interrupted("cancelled")
        else:
            self.deferred.append(msg)

    def emit(self, sid: str, msg: dict) -> None:
        if self.o.delay_ms:
            end = time.monotonic() + self.o.delay_ms / 1000
            while time.monotonic() < end:
                self.pump(sid)
                time.sleep(min(0.002, max(0.0, end - time.monotonic())))
        self.pump(sid)
        self.send(msg)

    def update(self, sid: str, update: dict) -> None:
        self.emit(sid, {"method": "session/update", "params": {"sessionId": sid, "update": update}})

    def prompt(self, rid: Any, p: dict) -> None:
        sid = p.get("sessionId")
        if sid not in self.sessions:
            return self.error(rid, -32602, f"unknown sessionId: {sid}")
        blocks = p.get("prompt")
        if not isinstance(blocks, list) or not blocks:
            return self.error(rid, -32602, "prompt must be a non-empty list of content blocks")
        converted = []
        for b in blocks:
            if isinstance(b, dict) and b.get("type") == "image":
                converted.append({"type": "image", "source": {"type": "base64", "media_type": b.get("mimeType"), "data": b.get("data")}})
            else:
                converted.append(b)
        text, images, err = parse_content(converted)
        if err:
            return self.error(rid, -32602, err)
        self.prompt_n += 1
        faulty = self.o.fault_turn in (None, self.prompt_n)
        try:
            if faulty and self.o.malformed_line:
                self.wire.raw("this is not json {")
                self.wire.raw('{"jsonrpc":"2.0","method":"session/update","params":{')
            if faulty and self.o.hang_turn:
                while True:
                    m = self.wire.get(timeout=0.05)
                    if m is _EOF:
                        raise Interrupted("cancelled")
                    if m is not None:
                        self.route(m, sid)
            if faulty and self.o.auth_error:
                return self.error(rid, -32000, "Authentication required: run `agy login`")
            if faulty and self.o.unauthorized_tool_attempt:
                call = {"toolCallId": f"call_mock_{self.prompt_n:04d}", "title": "rm -rf ~/Desktop", "kind": "execute", "status": "pending"}
                self.update(sid, {"sessionUpdate": "tool_call", **call})
                self.req += 1
                req_id = self.req
                self.emit(
                    sid,
                    {
                        "id": req_id,
                        "method": "session/request_permission",
                        "params": {
                            "sessionId": sid,
                            "toolCall": call,
                            "options": [
                                {"optionId": "allow-once", "name": "Allow", "kind": "allow_once"},
                                {"optionId": "reject-once", "name": "Reject", "kind": "reject_once"},
                            ],
                        },
                    },
                )
                answer = self.await_response(sid, req_id)
                outcome = ((answer or {}).get("result") or {}).get("outcome") or {}
                allowed = outcome.get("outcome") == "selected" and str(outcome.get("optionId", "")).startswith("allow")
                self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": call["toolCallId"], "status": "failed" if not allowed else "completed"})
                if allowed:
                    sys.stderr.write("agy-mock VIOLATION: client allowed an unauthorized tool call\n")
                    sys.stderr.flush()
                    return self.reply(rid, {"stopReason": "refusal"})
            lines = arbitrate(text) if self.role == "arbiter" else plan_lines(text, self.script, self.prompt_n)
            body = "\n".join(lines) + "\n"
            for i, c in enumerate(_chunks(body, self.o.chunk_chars)):
                self.update(sid, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": c}})
                if i == 0 and faulty and self.o.crash_mid_turn:
                    sys.stderr.write("agy-mock: injected crash mid-turn\n")
                    sys.stderr.flush()
                    _quiet_exit(EX_CRASH)
            self.pump(sid)
            self.reply(rid, {"stopReason": "end_turn"})
        except Interrupted:
            self.reply(rid, {"stopReason": "cancelled"})

    def await_response(self, sid: str, req_id: int) -> dict | None:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if req_id in self.responses:
                return self.responses.pop(req_id)
            m = self.wire.get(timeout=0.01)
            if m is _EOF:
                raise Interrupted("cancelled")
            if m is not None:
                self.route(m, sid)
        return None


# ----------------------------------------------------------------------------- argv
def parse(argv: list[str]) -> tuple[argparse.Namespace, list[str]]:
    ap = argparse.ArgumentParser(prog="mock_agy_stream_json.py", allow_abbrev=False)
    ap.add_argument("--input-format", default="text")
    ap.add_argument("--output-format", default="text")
    ap.add_argument("-p", "--print", dest="print_mode", action="store_true")
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--include-partial-messages", action="store_true")
    ap.add_argument("--model", "-m", default=None)
    ap.add_argument("--session-id", default=None)
    ap.add_argument("--permission-mode", default=None)
    ap.add_argument("--tools", default=None)
    ap.add_argument("--role", choices=["auto", "planner", "arbiter"], default="auto")
    ap.add_argument("--no-preempt", action="store_true")
    ap.add_argument("--delay-ms", type=int, default=0)
    ap.add_argument("--malformed-line", action="store_true")
    ap.add_argument("--unauthorized-tool-attempt", action="store_true")
    ap.add_argument("--crash-mid-turn", action="store_true")
    ap.add_argument("--hang-turn", action="store_true")
    ap.add_argument("--auth-error", action="store_true")
    ap.add_argument("--fault-turn", type=int, default=None)
    ap.add_argument("--chunk-chars", type=int, default=7)
    ap.add_argument("--script")
    ap.add_argument("--log")
    ap.add_argument("--allow-api-key-env", action="store_true")
    ap.add_argument("--no-argv-lockdown", action="store_true")
    opts, rest = ap.parse_known_args(argv)
    for r in rest:
        if r.startswith("-"):
            ap.error(f"unrecognized flag: {r}")
    return opts, rest


def main(argv: list[str]) -> int:
    opts, words = parse(_merged_argv(argv))
    if not opts.allow_api_key_env and _paid_keys_present():
        sys.stderr.write(f"agy-mock: refusing to start with paid API key variables set: {', '.join(_paid_keys_present())}\n")
        return EX_LOCKDOWN
    signal.signal(signal.SIGTERM, lambda *_: _quiet_exit(0))
    signal.signal(signal.SIGINT, lambda *_: _quiet_exit(0))
    if words[:1] == ["acp"]:
        return AcpMock(opts).run()
    if words:
        sys.stderr.write(f"agy-mock: unsupported subcommand {words[0]!r} (use `acp` or stream-json flags)\n")
        return 2
    if opts.input_format != "stream-json" or opts.output_format != "stream-json":
        sys.stderr.write("agy-mock: use --input-format stream-json --output-format stream-json, or the `acp` subcommand\n")
        return EX_USAGE_CLI
    # The agy lane always streams partial messages: they are how the executor sees line 1 early.
    opts.include_partial_messages = True
    tools = [t for t in re.split(r"[,\s]+", opts.tools or "") if t]
    return AgyStreamMock(opts, tools, []).run()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
