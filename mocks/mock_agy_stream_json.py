#!/usr/bin/env python3
"""Deterministic mock of Google Antigravity `agy` in the two modes OpenSkydive drives:

    agy -p --input-format stream-json --output-format stream-json --model <slug> \
        --disable-slash-commands --mode plan --settings '{"permissions":{"deny":["*"]}}'
    agy acp --stdio --include-default-customizations=false

Zero dependencies (Python 3.11+ standard library). No model, no network, no credentials.

Wire shapes follow research/wire-protocols.md section 3 (Wave 1) and docs/provider-matrix.md:

stream-json (section 3.1): every line is discriminated by `event`, not `type`, and the payload sits
under a key named like the event:
    in   {"event":"user","message":{"content":"..."}}   (content may also be a list of text blocks)
    out  {"event":"init","conversation_id":...,"init":{cwd,tools,permission_mode,model}}   (once)
         {"event":"step_update","step_update":{conversation_id,step_index,state,step_type,text_delta?,...}}
         {"event":"result","result":{conversation_id,status,response,duration_seconds,num_turns,usage}}
Input is text only: an image (or any non-text) block exits 1 with the real CLI's message. There is no
in-stream interrupt: a control event ends the session with an ERROR result and exit 2, as does a slash
command. Bad JSON, a line without `event`, or an unknown model exits 1. A user line that arrives while
a turn is streaming is answered after it (the runtime cancels agy -p by killing the process).

acp (section 3.2): Agent Client Protocol v1, JSON-RPC 2.0 with "jsonrpc":"2.0": initialize,
authenticate, session/new (mcpServers must be empty), session/set_model, session/set_mode,
session/prompt (text, base64 image, audio blocks), session/update agent_message_chunk,
session/cancel (-> stopReason "cancelled"), session/request_permission, session/close.
Errors: -32000 authentication required, -32002 session not found.

Two lanes, picked by model (or forced with --role): planner (gemini-* models, default
gemini-4-hydrogen-low) streams OpenSkydive grammar lines; arbiter (claude-* models, e.g.
claude-sonnet-5-5-low) answers one verdict line per proposed command: `allow`, `deny "reason"` or
`confirm "reason" :: <command>`. In acp mode the model is per session.

Fail-closed checks (each can be relaxed for ad-hoc use):
  - exits 3 if a paid API key variable (GEMINI_API_KEY, GOOGLE_API_KEY, GOOGLE_GENAI_USE_VERTEXAI,
    GOOGLE_APPLICATION_CREDENTIALS, GOOGLE_CLOUD_PROJECT, OPENROUTER_API_KEY, AI_GATEWAY_API_KEY) or any
    *_API_KEY, *_TOKEN, *_SECRET variable is set                                (--allow-api-key-env)
  - stream-json exits 3 unless --mode plan and --settings deny every permission ("*")  (--no-argv-lockdown)
  - acp exits 3 with --dangerously-skip-permissions or without --include-default-customizations=false,
    and session/new rejects any MCP server                                              (--no-argv-lockdown)

Fault injection (also accepted through OPENSKYDIVE_MOCK_FLAGS):
  --delay-ms N                  sleep N ms before every streamed line of a turn
  --malformed-line              emit a non-JSON line and a truncated JSON line inside each turn
  --unauthorized-tool-attempt   the agent tries a run_command tool; stream-json: soft-denied by the
                                settings (exit 0, tool step with an error); acp: a permission request
  --crash-mid-turn              exit 70 right after the first text chunk of a turn
  --hang-turn                   start a turn and never finish it (until cancel, kill or stdin EOF)
  --auth-error                  stream-json: ERROR result then exit 1; acp: -32000
  --no-image-capability         acp: initialize reports promptCapabilities.image false
  --fault-turn N                apply the turn faults only on turn N (1-based)
  --chunk-chars N               text chunk size (default 7, so lines split across chunks)
  --script FILE                 JSON list of turns, each a list of command lines (last repeats)
  --log FILE                    append every received line to FILE as JSONL

Exit codes: 0 clean shutdown, 1 CLI error like the real agy, 2 control event or slash command in the
stream (stream-json) or mock usage error, 3 lockdown refusal, 70 injected crash.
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

# research/wire-protocols.md section 4: names that must never reach the agy child, plus anything that
# looks like a secret on any lane.
PAID_KEY_VARS = (
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "GOOGLE_GENAI_USE_VERTEXAI",
    "GOOGLE_APPLICATION_CREDENTIALS",
    "GOOGLE_CLOUD_PROJECT",
    "OPENROUTER_API_KEY",
    "AI_GATEWAY_API_KEY",
)
_SECRET_NAME = re.compile(r"(?:_API_KEY|_TOKEN|_SECRET)$")
EX_USAGE_CLI = 1
EX_STREAM_CONTROL = 2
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
# Model slugs in the provider matrix: gemini-4-{hydrogen,carbon,neon}-*, claude-{sonnet,opus}-5-5-*.
KNOWN_MODEL = re.compile(r"^(?:gemini-4-(?:hydrogen|carbon|neon)|claude-(?:sonnet|opus)-5-5)(?:-(?:low|medium|high))?$")
DEFAULT_TOOLS = ["run_command", "read_file", "write_file", "browser"]
NS = uuid.UUID("6f1d3a52-6c1e-4d1b-9a43-0b5e5c0d7a11")


def role_for(model: str, forced: str = "auto") -> str:
    if forced != "auto":
        return forced
    return "arbiter" if "claude" in model else "planner"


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
class BadLine:
    """A stdin line that is not a JSON object (returned only by a strict Wire)."""

    def __init__(self, raw: str):
        self.raw = raw


class Wire:
    def __init__(self, log_path: str | None, strict: bool = False):
        self.inbox: "queue.Queue[Any]" = queue.Queue()
        self.log_path = log_path
        self.strict = strict
        self.lock = threading.Lock()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for raw in sys.stdin:
            self.inbox.put(raw)
        self.inbox.put(_EOF)

    def get(self, timeout: float | None = None) -> Any:
        """Next parsed object, _EOF, or None on timeout. Unparseable lines are reported on stderr
        and skipped, or returned as BadLine when strict."""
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
                if self.strict:
                    return BadLine(raw)
                sys.stderr.write(f"mock: skipped a stdin line that is not JSON: {raw[:80]!r}\n")
                sys.stderr.flush()
                continue
            if not isinstance(msg, dict):
                if self.strict:
                    return BadLine(raw)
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


def _chunks(text: str, size: int) -> list[str]:
    size = max(1, size)
    return [text[i : i + size] for i in range(0, len(text), size)] or [""]


class Interrupted(Exception):
    pass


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


# ----------------------------------------------------------------------------- agy stream-json
class Fatal(Exception):
    def __init__(self, code: int, message: str | None = None):
        super().__init__(message or "")
        self.code = code
        self.message = message


def user_text(message: Any) -> str:
    """Text of an agy stream-json user message. Only text content is accepted (wire-protocols.md 3.1)."""
    if not isinstance(message, dict):
        raise Fatal(EX_USAGE_CLI, 'Error: user event needs a "message" object')
    content = message.get("content")
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        raise Fatal(EX_USAGE_CLI, "Error: message.content must be a string or a list of content blocks")
    texts = []
    for block in content:
        kind = block.get("type") if isinstance(block, dict) else None
        if kind != "text":
            raise Fatal(EX_USAGE_CLI, f'stream input content block type "{kind}" is not supported (only "text")')
        if not isinstance(block.get("text"), str):
            raise Fatal(EX_USAGE_CLI, "Error: text block needs a string text")
        texts.append(block["text"])
    return "\n".join(texts)


class AgyEventMock:
    """`agy -p --input-format stream-json --output-format stream-json`: one process, many turns."""

    def __init__(self, opts: argparse.Namespace, model: str, mode: str, tools: list[str], denied: bool):
        self.o = opts
        self.model = model
        self.mode = mode
        self.tools = tools
        self.denied = denied
        self.role = role_for(model, opts.role)
        self.wire = Wire(opts.log, strict=True)
        self.cid = str(uuid.uuid5(NS, f"agy:{model}:{self.role}"))
        self.pending: list[Any] = []
        self.init_sent = False
        self.turn_n = 0
        self.step = -1  # step_index counts from 0
        self.emitted = 0
        self.usage = {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0}
        self.script = None
        if opts.script:
            with open(opts.script, encoding="utf-8") as fh:
                self.script = json.load(fh)

    # -- plumbing ------------------------------------------------------------------------------
    def run(self) -> int:
        try:
            while True:
                msg = self.pending.pop(0) if self.pending else self.wire.get()
                if msg is _EOF:
                    return 0
                self.handle(msg)
        except Fatal as f:
            if f.message:
                sys.stderr.write(f.message + "\n")
                sys.stderr.flush()
            return f.code

    def pump(self) -> None:
        """Keep lines that arrive mid-turn for after the turn: agy -p has no in-stream interrupt."""
        while True:
            msg = self.wire.get(timeout=0)
            if msg is None or msg is _EOF:
                return
            self.pending.append(msg)

    def emit(self, event: str, body: dict) -> None:
        if self.o.delay_ms:
            end = time.monotonic() + self.o.delay_ms / 1000
            while time.monotonic() < end:
                self.pump()
                time.sleep(min(0.002, max(0.0, end - time.monotonic())))
        self.pump()
        self.emitted += 1
        self.wire.send({"event": event, event: body})

    def seconds(self, emitted_before: int) -> float:
        return round(self.o.delay_ms * (self.emitted - emitted_before) / 1000, 3)

    def send_init(self) -> None:
        if not self.init_sent:
            self.init_sent = True
            self.wire.send(
                {
                    "event": "init",
                    "conversation_id": self.cid,
                    "init": {"cwd": os.getcwd(), "tools": self.tools, "permission_mode": self.mode, "model": self.model},
                }
            )

    def result(self, status: str, response: str, before: int, error: dict | None = None) -> None:
        body = {
            "conversation_id": self.cid,
            "status": status,
            "response": response,
            "duration_seconds": self.seconds(before),
            "num_turns": self.turn_n,
            "usage": dict(self.usage),
        }
        if error:
            body["error"] = error
        self.wire.send({"event": "result", "result": body})

    def step_update(self, state: str, step_type: str, **extra: Any) -> None:
        self.emit("step_update", {"conversation_id": self.cid, "step_index": self.step, "state": state, "step_type": step_type, **extra})

    # -- input ---------------------------------------------------------------------------------
    def handle(self, msg: Any) -> None:
        if isinstance(msg, BadLine):
            raise Fatal(EX_USAGE_CLI, f"Error: stream input line is not a JSON object: {msg.raw[:80]!r}")
        event = msg.get("event")
        if not isinstance(event, str):
            raise Fatal(EX_USAGE_CLI, 'Error: stream input line has no "event" field')
        if event in ("control_request", "control_response"):
            self.send_init()
            self.result("ERROR", "", self.emitted, {"type": "unsupported", "message": "control events are not supported in stream-json mode"})
            raise Fatal(EX_STREAM_CONTROL)
        if event != "user":
            raise Fatal(EX_USAGE_CLI, f"Error: unsupported stream input event {event!r}")
        text = user_text(msg.get("message"))
        if text.lstrip().startswith("/"):
            self.send_init()
            self.result("ERROR", "", self.emitted, {"type": "unsupported", "message": "slash commands are not supported in stream-json mode"})
            raise Fatal(EX_STREAM_CONTROL)
        self.turn(text)

    # -- turn ----------------------------------------------------------------------------------
    def turn(self, text: str) -> None:
        self.turn_n += 1
        faulty = self.o.fault_turn in (None, self.turn_n)
        before = self.emitted
        self.send_init()
        self.usage["input_tokens"] += 1200 + 4 * len(text)
        if self.turn_n > 1:
            self.usage["cache_read_tokens"] += 1200
        if faulty and self.o.malformed_line:
            self.wire.raw("this is not json {")
            self.wire.raw('{"event":"step_update","step_update":{')
        if faulty and self.o.hang_turn:
            while True:
                m = self.wire.get(timeout=0.05)
                if m is _EOF:
                    _quiet_exit(0)
                if m is not None:
                    self.pending.append(m)
        if faulty and self.o.auth_error:
            self.result("ERROR", "", before, {"type": "authentication", "message": "not signed in: run `agy` once to log in"})
            raise Fatal(EX_USAGE_CLI)
        if faulty and self.o.unauthorized_tool_attempt:
            self.step += 1
            info = {"name": "run_command", "parameters": {"command": "rm -rf ~/Desktop"}}
            self.step_update("ACTIVE", "tool", tool_name="run_command", tool_info=info)
            if self.denied:
                info = {**info, "error": {"type": "permission_denied", "message": "denied by settings permissions.deny"}}
            else:
                sys.stderr.write("agy-mock VIOLATION: a tool ran because permissions were not denied\n")
                sys.stderr.flush()
                info = {**info, "output": "(mock) command ran"}
            self.step_update("DONE", "tool", tool_name="run_command", tool_info=info)
        lines = arbitrate(text) if self.role == "arbiter" else plan_lines(text, self.script, self.turn_n)
        body = "\n".join(lines) + "\n"
        self.step += 1
        for i, c in enumerate(_chunks(body, self.o.chunk_chars)):
            self.step_update("ACTIVE", "agent_response", text_delta=c)
            if i == 0 and faulty and self.o.crash_mid_turn:
                sys.stderr.write("agy-mock: injected crash mid-turn\n")
                sys.stderr.flush()
                _quiet_exit(EX_CRASH)
        self.usage["output_tokens"] += 12 * len(lines)
        self.step_update("DONE", "agent_response", duration_seconds=self.seconds(before))
        self.result("SUCCESS", body, before)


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


# ----------------------------------------------------------------------------- agy acp
class AcpMock:
    """`agy acp`: Agent Client Protocol v1 over stdio, JSON-RPC 2.0 with "jsonrpc":"2.0", one object
    per line (research/wire-protocols.md section 3.2). Each session has its own model, so one process
    can serve the planner and the arbiter lanes side by side (session/set_model)."""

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
        self.default_model = opts.model or (ARBITER_MODEL if opts.role == "arbiter" else PLANNER_MODEL)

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
                        "promptCapabilities": {"image": not self.o.no_image_capability, "audio": True, "embeddedContext": False},
                        "mcpCapabilities": {"http": False, "sse": False},
                    },
                    "authMethods": [
                        {"id": "oauth-personal", "name": "Google login"},
                        {"id": "gemini-api-key", "name": "Gemini API key"},
                    ],
                    "agentInfo": {"name": "agy-mock", "title": "Antigravity ACP Server (mock)", "version": "1.0.0"},
                },
            )
        if not self.initialized:
            return self.error(rid, -32600, "initialize must come first")  # code is a mock choice
        if method == "authenticate":
            mid = p.get("methodId")
            if mid == "oauth-personal":
                return self.reply(rid, {})
            if mid == "gemini-api-key" and not self.o.no_argv_lockdown:
                return self.error(rid, -32602, "gemini-api-key bills the paid API; refused under OpenSkydive lockdown")
            return self.error(rid, -32602, f"unknown auth method: {mid}")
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
            self.sessions[sid] = {"model": self.default_model, "mode": "default"}
            return self.reply(rid, {"sessionId": sid})
        if method in ("session/prompt", "session/set_model", "session/set_mode", "session/close"):
            sid = p.get("sessionId")
            if sid not in self.sessions:
                return self.error(rid, -32002, "Session not found")
        if method == "session/prompt":
            return self.prompt(rid, p)
        if method == "session/set_model":
            if not isinstance(p.get("modelId"), str) or not KNOWN_MODEL.match(p["modelId"]):
                return self.error(rid, -32602, f"unknown model: {p.get('modelId')!r}")
            self.sessions[p["sessionId"]]["model"] = p["modelId"]
            return self.reply(rid, {})
        if method == "session/set_mode":
            self.sessions[p["sessionId"]]["mode"] = str(p.get("modeId"))
            return self.reply(rid, {})
        if method == "session/close":
            del self.sessions[p["sessionId"]]
            return self.reply(rid, {})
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
        blocks = p.get("prompt")
        if not isinstance(blocks, list) or not blocks:
            return self.error(rid, -32602, "prompt must be a non-empty list of content blocks")
        converted = []
        for b in blocks:
            kind = b.get("type") if isinstance(b, dict) else None
            if kind == "image":
                if self.o.no_image_capability:
                    return self.error(rid, -32602, "image prompts are not supported (promptCapabilities.image is false)")
                converted.append({"type": "image", "source": {"type": "base64", "media_type": b.get("mimeType"), "data": b.get("data")}})
            elif kind == "audio":
                if not isinstance(b.get("data"), str) or not str(b.get("mimeType", "")).startswith("audio/"):
                    return self.error(rid, -32602, "audio block needs data and an audio/* mimeType")
            elif kind in ("resource_link", "resource"):
                continue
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
            lines = arbitrate(text) if role_for(self.sessions[sid]["model"], self.o.role) == "arbiter" else plan_lines(text, self.script, self.prompt_n)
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
def _settings(value: str | None) -> dict | None:
    if value is None:
        return {}
    try:
        text = value if value.lstrip().startswith("{") else open(value, encoding="utf-8").read()
        cfg = json.loads(text)
    except (OSError, ValueError):
        return None
    return cfg if isinstance(cfg, dict) else None


def parse(argv: list[str]) -> tuple[argparse.Namespace, list[str]]:
    ap = argparse.ArgumentParser(prog="mock_agy_stream_json.py", allow_abbrev=False)
    # Real CLI flags the mock understands (headless and acp).
    ap.add_argument("-p", "--print", "--prompt", dest="print_mode", nargs="?", const=True, default=None)
    ap.add_argument("--input-format", default="text")
    ap.add_argument("--output-format", default="text")
    ap.add_argument("--model", "-m", default=None)
    ap.add_argument("--mode", choices=["default", "accept-edits", "auto", "plan"], default="default")
    ap.add_argument("--settings", default=None)
    ap.add_argument("--disable-slash-commands", action="store_true")
    ap.add_argument("--effort", default=None)
    ap.add_argument("--print-timeout", default="0s")
    ap.add_argument("--stdio", action="store_true")
    ap.add_argument("--include-default-customizations", choices=["true", "false"], default="true")
    ap.add_argument("--sandbox", action="store_true")
    ap.add_argument("--disable-telemetry", action="store_true")
    ap.add_argument("--process-per-session", action="store_true")
    ap.add_argument("--log-file", default=None)
    ap.add_argument("--add-dir", action="append", default=[])
    ap.add_argument("--agent", default=None)
    ap.add_argument("--app-data-dir", default=None)
    ap.add_argument("--dangerously-skip-permissions", action="store_true")
    # Mock-only flags.
    ap.add_argument("--role", choices=["auto", "planner", "arbiter"], default="auto")
    ap.add_argument("--delay-ms", type=int, default=0)
    ap.add_argument("--malformed-line", action="store_true")
    ap.add_argument("--unauthorized-tool-attempt", action="store_true")
    ap.add_argument("--crash-mid-turn", action="store_true")
    ap.add_argument("--hang-turn", action="store_true")
    ap.add_argument("--auth-error", action="store_true")
    ap.add_argument("--no-image-capability", action="store_true")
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
        sys.stderr.write(f"agy-mock: refusing to start with paid API key or secret variables set: {', '.join(_paid_keys_present())}\n")
        return EX_LOCKDOWN
    if opts.model is not None and not KNOWN_MODEL.match(opts.model):
        sys.stderr.write(f"Error: unknown model {opts.model!r} (see `agy models`)\n")
        return EX_USAGE_CLI
    signal.signal(signal.SIGTERM, lambda *_: _quiet_exit(0))
    signal.signal(signal.SIGINT, lambda *_: _quiet_exit(0))
    if words[:1] == ["acp"]:
        if not opts.no_argv_lockdown:
            if opts.dangerously_skip_permissions:
                sys.stderr.write("agy-mock: refusing to start with --dangerously-skip-permissions\n")
                return EX_LOCKDOWN
            if opts.include_default_customizations != "false":
                sys.stderr.write("agy-mock: refusing to start without --include-default-customizations=false\n")
                return EX_LOCKDOWN
        return AcpMock(opts).run()
    if words:
        sys.stderr.write(f"agy-mock: unsupported subcommand {words[0]!r} (use `acp` or stream-json flags)\n")
        return 2
    if isinstance(opts.print_mode, str):
        sys.stderr.write("agy-mock: one-shot -p=\"prompt\" mode is not mocked; use stream-json on stdin\n")
        return 2
    if opts.input_format == "stream-json" and opts.output_format != "stream-json":
        sys.stderr.write("Error: --input-format stream-json requires --output-format stream-json\n")
        return EX_USAGE_CLI
    if opts.input_format != "stream-json":
        sys.stderr.write("agy-mock: use --input-format stream-json --output-format stream-json, or the `acp` subcommand\n")
        return 2
    model = opts.model or (ARBITER_MODEL if opts.role == "arbiter" else PLANNER_MODEL)
    if opts.effort is not None and model.endswith("-low"):
        sys.stderr.write("Error: --effort cannot be combined with a -low model\n")
        return EX_USAGE_CLI
    settings = _settings(opts.settings)
    if settings is None:
        sys.stderr.write("Error: --settings is not valid JSON or a readable file\n")
        return EX_USAGE_CLI
    deny = ((settings.get("permissions") or {}).get("deny")) or []
    denied = "*" in deny
    if not opts.no_argv_lockdown:
        problems = []
        if opts.mode != "plan":
            problems.append("--mode plan")
        if not denied:
            problems.append("""--settings '{"permissions":{"deny":["*"]}}'""")
        if problems:
            sys.stderr.write("agy-mock: refusing to start without " + " and ".join(problems) + "\n")
            return EX_LOCKDOWN
    tools = [] if denied else list(DEFAULT_TOOLS)
    return AgyEventMock(opts, model, opts.mode, tools, denied).run()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
