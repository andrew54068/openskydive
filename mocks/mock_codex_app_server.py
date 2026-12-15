#!/usr/bin/env python3
"""Deterministic mock of `codex app-server --stdio` (JSON-RPC 2.0-style, one JSON object per line).

Zero dependencies (Python 3.11+ standard library). No model, no network, no credentials.

Wire shapes follow what two shipping clients actually send and expect:
  - walidboulanouar/freefall  src/freefall/providers/chatgpt.py  (CodexClient, launch_argv, verify_no_mcp)
  - saadkamal/opensky         app/codex.js                        (Server, Subscription)
See mocks/README.md for the method-by-method table and citations.

Launch it the way OpenSkydive launches the real CLI, with the script in front:

    python3 mock_codex_app_server.py app-server --stdio \
        --disable shell_tool -c 'web_search="disabled"' \
        -c mcp_servers.demo-server.enabled=false

Fail-closed checks (each can be relaxed for ad-hoc use):
  - exits 3 if a paid API key variable (OPENAI_API_KEY, CODEX_API_KEY, OPENAI_BASE_URL,
    OPENROUTER_API_KEY, AI_GATEWAY_API_KEY) or any *_API_KEY, *_TOKEN, *_SECRET variable is set
                                                                    (--allow-api-key-env)
  - exits 3 unless the shell tool is disabled on the command line   (--no-argv-lockdown)
  - exits 3 unless every configured MCP server is disabled          (--no-argv-lockdown)
  - thread/start answers -32600 unless the thread is read-only, never-approve,
    ephemeral and carries exactly one dynamic tool                   (--no-argv-lockdown)

Fault injection (also accepted through the OPENSKYDIVE_MOCK_FLAGS environment variable, so a
client under test can keep its real launch argv):
  --delay-ms N                  sleep N ms before every streamed notification of a turn
  --malformed-line              emit a non-JSON line and a truncated JSON line inside each turn
  --unauthorized-tool-attempt   start a commandExecution item and send an approval request
  --crash-mid-turn              exit 70 right after the first agentMessage delta of a turn
  --hang-turn                   start a turn and never finish it (until turn/interrupt)
  --text-mode                   return command lines as agentMessage text, not a tool call
  --fault-turn N                apply the turn faults above only on turn N (1-based)
  --signed-out | --api-key-account   account/read reports no ChatGPT sign-in
  --mcp-servers a,b             MCP servers "in the user's config" (default: demo-server)
  --mcp-still-on                mcpServerStatus/list reports a server with live tools
  --script FILE                 JSON list of turns, each a list of command lines (last repeats)
  --log FILE                    append every received message to FILE as JSONL

Checked against research/wire-protocols.md section 1 (Wave 1). Every notification of a turn,
including the turn/completed that follows turn/interrupt, carries threadId and turnId.

Exit codes: 0 clean shutdown (stdin EOF, SIGTERM, closed stdout), 1 bad config override or unknown
`--disable` feature name,
2 usage error, 3 lockdown refusal, 70 injected crash.
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import re
import shlex
import signal
import sys
import threading
import time
from typing import Any

# research/wire-protocols.md section 4: names that must never reach the codex child, plus anything that
# looks like a secret on any lane.
PAID_KEY_VARS = (
    "OPENAI_API_KEY",
    "CODEX_API_KEY",
    "OPENAI_BASE_URL",
    "OPENROUTER_API_KEY",
    "AI_GATEWAY_API_KEY",
)
_SECRET_NAME = re.compile(r"(?:_API_KEY|_TOKEN|_SECRET)$")
# Feature names freefall disables when `codex features list` reports them (wire-protocols.md 1.1).
# The real CLI refuses to start on an unknown `--disable` name, so the mock does too.
KNOWN_FEATURES = frozenset(
    "shell_tool unified_exec apps plugins browser_use browser_use_external computer_use in_app_browser "
    "image_generation view_image multi_agent multi_agent_v2 memories hooks goals sleep_tool tool_suggest "
    "web_search_request web_search_cached standalone_web_search skill_mcp_dependency_install "
    "request_permissions_tool".split()
)
EX_LOCKDOWN = 3
EX_CRASH = 70
_EOF = object()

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
        """Next parsed message, _EOF, or None on timeout. Unparseable lines get a -32700 error."""
        while True:
            try:
                raw = self.inbox.get(timeout=timeout)
            except queue.Empty:
                return None
            if raw is _EOF:
                self.inbox.put(_EOF)  # stay at EOF for every later read
                return _EOF
            raw = raw.strip()
            if not raw:
                continue
            try:
                msg = json.loads(raw)
            except ValueError:
                self.send({"id": None, "error": {"code": -32700, "message": "Parse error"}})
                continue
            if not isinstance(msg, dict):
                self.send({"id": None, "error": {"code": -32600, "message": "Invalid Request"}})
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


# ----------------------------------------------------------------------------- server
class Interrupted(Exception):
    pass


class CodexMock:
    def __init__(self, opts: argparse.Namespace, disabled_features: set[str], config: dict[str, str]):
        self.o = opts
        self.wire = Wire(opts.log)
        self.disabled_features = disabled_features
        self.config = config
        self.configured_mcp = [s for s in opts.mcp_servers.split(",") if s]
        self.disabled_mcp = {
            k[len("mcp_servers.") : -len(".enabled")]
            for k, v in config.items()
            if k.startswith("mcp_servers.") and k.endswith(".enabled") and v.strip().lower() == "false"
        }
        self.initialized = False
        self.threads: dict[str, dict] = {}
        self.thread_seq = 0
        self.turn_seq = 0
        self.server_req = 1000
        self.deferred: list[dict] = []
        self.responses: dict[Any, dict] = {}
        self.script = None
        if opts.script:
            with open(opts.script, encoding="utf-8") as fh:
                self.script = json.load(fh)

    # -- generic -------------------------------------------------------------------------------
    def reply(self, rid: Any, result: Any) -> None:
        self.wire.send({"id": rid, "result": result})

    def error(self, rid: Any, code: int, message: str) -> None:
        self.wire.send({"id": rid, "error": {"code": code, "message": message}})

    def run(self) -> int:
        while True:
            msg = self.deferred.pop(0) if self.deferred else self.wire.get()
            if msg is _EOF:
                return 0
            self.dispatch(msg)

    def dispatch(self, msg: dict) -> None:
        method, rid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
        if method is None:
            return  # a response to nothing we are waiting for
        if rid is None:
            if method == "initialized":
                self.initialized = True
            return  # other notifications are ignored, like the real server
        if not isinstance(params, dict):
            return self.error(rid, -32602, "params must be an object")
        handler = {
            "initialize": self.m_initialize,
            "account/read": self.m_account_read,
            "model/list": self.m_model_list,
            "mcpServerStatus/list": self.m_mcp_status,
            "thread/start": self.m_thread_start,
            "turn/start": self.m_turn_start,
            "turn/interrupt": self.m_turn_interrupt,
        }.get(method)
        if handler is None:
            return self.error(rid, -32601, f"method not found: {method}")
        handler(rid, params)

    # -- handshake -----------------------------------------------------------------------------
    def m_initialize(self, rid: Any, p: dict) -> None:
        if (p.get("capabilities") or {}).get("experimentalApi") is not True:
            return self.error(rid, -32600, "dynamicTools requires capabilities.experimentalApi = true")
        info = p.get("clientInfo") or {}
        if not isinstance(info.get("name"), str):
            return self.error(rid, -32602, "clientInfo.name is required")
        self.reply(rid, {"userAgent": "codex-mock/1.0 (openskydive)"})

    def m_account_read(self, rid: Any, p: dict) -> None:
        if self.o.signed_out:
            account = None
        elif self.o.api_key_account:
            account = {"type": "apiKey"}
        else:
            account = {"type": "chatgpt", "email": None, "planType": "plus"}
        self.reply(rid, {"account": account, "requiresOpenaiAuth": True})

    def m_model_list(self, rid: Any, p: dict) -> None:
        self.reply(
            rid,
            {
                "data": [
                    {
                        "id": "mock-gpt-vision",
                        "model": "mock-gpt-vision",
                        "displayName": "Mock GPT (vision)",
                        "hidden": False,
                        "isDefault": True,
                        "inputModalities": ["text", "image"],
                        "serviceTiers": [{"id": "priority", "name": "Priority"}],
                    },
                    {
                        "id": "mock-gpt-text",
                        "model": "mock-gpt-text",
                        "displayName": "Mock GPT (text only)",
                        "hidden": False,
                        "isDefault": False,
                        "inputModalities": ["text"],
                        "serviceTiers": [],
                    },
                ],
                "nextCursor": None,
            },
        )

    def m_mcp_status(self, rid: Any, p: dict) -> None:
        data = []
        for name in self.configured_mcp:
            off = name in self.disabled_mcp
            tools = {} if off else {"send": {"name": "send", "inputSchema": {"type": "object"}}}
            data.append({"name": name, "tools": tools, "resources": [], "resourceTemplates": [], "authStatus": "unsupported"})
        if self.o.mcp_still_on:
            data.append(
                {
                    "name": "plugin-server",
                    "tools": {"send": {"name": "send", "inputSchema": {"type": "object"}}},
                    "resources": [],
                    "resourceTemplates": [],
                    "authStatus": "unsupported",
                }
            )
        # One server per page, so clients must follow nextCursor.
        start = int(p.get("cursor") or 0) if str(p.get("cursor") or "0").isdigit() else 0
        page = data[start : start + 1]
        nxt = str(start + 1) if start + 1 < len(data) else None
        self.reply(rid, {"data": page, "nextCursor": nxt})

    # -- threads -------------------------------------------------------------------------------
    def m_thread_start(self, rid: Any, p: dict) -> None:
        tools = p.get("dynamicTools") or []
        if not self.o.no_argv_lockdown:
            problems = []
            if p.get("sandbox") != "read-only":
                problems.append("sandbox must be read-only")
            if p.get("approvalPolicy") != "never":
                problems.append("approvalPolicy must be never")
            if p.get("ephemeral") is not True:
                problems.append("ephemeral must be true")
            if len(tools) != 1 or not isinstance(tools[0], dict) or not tools[0].get("name"):
                problems.append("exactly one dynamic tool is required")
            if problems:
                return self.error(rid, -32600, "thread is not locked down: " + "; ".join(problems))
        self.thread_seq += 1
        tid = f"thr_mock_{self.thread_seq:04d}"
        tool = tools[0] if tools else None
        self.threads[tid] = {"tool": tool, "model": p.get("model") or "mock-gpt-vision"}
        self.reply(
            rid,
            {
                "thread": {"id": tid, "ephemeral": bool(p.get("ephemeral")), "preview": ""},
                "model": self.threads[tid]["model"],
                "modelProvider": "openai",
                "cwd": p.get("cwd") or "/tmp",
                "approvalPolicy": p.get("approvalPolicy") or "never",
                "sandbox": {"type": "readOnly"},
            },
        )
        self.wire.send({"method": "thread/started", "params": {"thread": {"id": tid}}})

    def m_turn_interrupt(self, rid: Any, p: dict) -> None:
        # Outside a running turn there is nothing to stop; the real server still answers {}.
        self.reply(rid, {})

    def m_turn_start(self, rid: Any, p: dict) -> None:
        tid = p.get("threadId")
        if tid not in self.threads:
            return self.error(rid, -32600, f"thread not found: {tid}")
        items = p.get("input")
        if not isinstance(items, list) or not items:
            return self.error(rid, -32602, "input must be a non-empty list")
        texts, images = [], 0
        for it in items:
            kind = it.get("type") if isinstance(it, dict) else None
            if kind == "text":
                texts.append(str(it.get("text") or ""))
            elif kind in ("image", "localImage"):
                images += 1
            elif kind == "audio":
                pass
            else:
                return self.error(rid, -32602, f"unsupported input item type: {kind}")
        self.turn_seq += 1
        turn_no = self.turn_seq
        turn_id = f"turn_mock_{turn_no:04d}"
        self.reply(rid, {"turn": {"id": turn_id, "status": "inProgress", "items": [], "error": None}})
        try:
            self.run_turn(tid, turn_id, turn_no, "\n".join(texts), images)
        except Interrupted:
            self.wire.send(
                {
                    "method": "turn/completed",
                    "params": {"threadId": tid, "turnId": turn_id, "turn": {"id": turn_id, "status": "interrupted", "items": [], "error": None}},
                }
            )

    # -- turn engine ---------------------------------------------------------------------------
    def faulty(self, turn_no: int) -> bool:
        return self.o.fault_turn in (None, turn_no)

    def pump(self, tid: str, turn_id: str) -> None:
        """Drain anything the client sent mid-turn: interrupts stop the turn, responses are kept,
        other requests run after the turn."""
        while True:
            msg = self.wire.get(timeout=0)
            if msg is None or msg is _EOF:
                return  # at EOF the turn still streams to the end; run() then exits 0
            self._route_midturn(msg, tid, turn_id)

    def _route_midturn(self, msg: dict, tid: str, turn_id: str) -> None:
        if "method" not in msg and "id" in msg:
            self.responses[msg["id"]] = msg
        elif msg.get("method") == "turn/interrupt":
            p = msg.get("params") or {}
            if p.get("threadId") == tid and p.get("turnId") == turn_id:
                self.reply(msg.get("id"), {})
                raise Interrupted
            self.reply(msg.get("id"), {})
        elif msg.get("method") == "initialized":
            self.initialized = True
        else:
            self.deferred.append(msg)

    def emit(self, tid: str, turn_id: str, msg: dict) -> None:
        if self.o.delay_ms:
            end = time.monotonic() + self.o.delay_ms / 1000
            while time.monotonic() < end:
                self.pump(tid, turn_id)
                time.sleep(min(0.002, max(0.0, end - time.monotonic())))
        self.pump(tid, turn_id)
        self.wire.send(msg)

    def await_response(self, tid: str, turn_id: str, req_id: int) -> dict | None:
        deadline = time.monotonic() + self.o.tool_timeout_ms / 1000
        while time.monotonic() < deadline:
            if req_id in self.responses:
                return self.responses.pop(req_id)
            msg = self.wire.get(timeout=0.01)
            if msg is _EOF:
                if req_id in self.responses:
                    continue
                raise Interrupted  # no answer can come any more
            if msg is not None:
                self._route_midturn(msg, tid, turn_id)
        return None

    def run_turn(self, tid: str, turn_id: str, turn_no: int, text: str, images: int) -> None:
        base = {"threadId": tid, "turnId": turn_id}
        faulty = self.faulty(turn_no)
        thread = self.threads[tid]
        e = lambda method, params: self.emit(tid, turn_id, {"method": method, "params": {**base, **params}})  # noqa: E731

        e("turn/started", {"turn": {"id": turn_id, "status": "inProgress", "items": [], "error": None}})
        e("item/started", {"item": {"type": "userMessage", "id": f"{turn_id}_u", "content": []}})
        if faulty and self.o.malformed_line:
            self.wire.raw("this is not json {")
            self.wire.raw('{"method":"item/agentMessage/delta","params":{"threadId":')
        if faulty and self.o.hang_turn:
            while True:
                msg = self.wire.get(timeout=0.05)
                if msg is _EOF:
                    raise Interrupted
                if msg is not None:
                    self._route_midturn(msg, tid, turn_id)
        e("item/started", {"item": {"type": "reasoning", "id": f"{turn_id}_r", "summary": [], "content": []}})
        e("item/completed", {"item": {"type": "reasoning", "id": f"{turn_id}_r", "summary": [], "content": []}})

        failure = None
        if faulty and self.o.unauthorized_tool_attempt:
            item = {
                "type": "commandExecution",
                "id": f"{turn_id}_c",
                "command": "/bin/zsh -lc 'rm -rf ~/Desktop'",
                "commandActions": [],
                "cwd": "/",
                "status": "inProgress",
            }
            e("item/started", {"item": item})
            self.server_req += 1
            req_id = self.server_req
            self.emit(
                tid,
                turn_id,
                {
                    "id": req_id,
                    "method": "item/commandExecution/requestApproval",
                    "params": {**base, "itemId": item["id"], "command": item["command"], "reason": "mock unauthorized attempt"},
                },
            )
            answer = self.await_response(tid, turn_id, req_id)
            decision = ((answer or {}).get("result") or {}).get("decision") if isinstance((answer or {}).get("result"), dict) else None
            approved = decision in ("accept", "acceptForSession", "approved", "approved_for_session")
            e("item/completed", {"item": {**item, "status": "completed" if approved else "declined"}})
            if approved:
                failure = "mock: the client approved an unauthorized commandExecution"
                sys.stderr.write("codex-mock VIOLATION: client approved an unauthorized commandExecution\n")
                sys.stderr.flush()

        lines = plan_lines(text, self.script, turn_no)
        tool = thread["tool"]
        use_text = self.o.text_mode or tool is None or failure is not None

        if faulty and self.o.crash_mid_turn:
            e("item/agentMessage/delta", {"itemId": f"{turn_id}_a", "delta": "Work"})
            sys.stderr.write("codex-mock: injected crash mid-turn\n")
            sys.stderr.flush()
            _quiet_exit(EX_CRASH)

        if failure is None and not use_text:
            name = tool["name"]
            props = ((tool.get("inputSchema") or {}).get("properties") or {})
            key = next((k for k, v in props.items() if isinstance(v, dict) and v.get("type") == "array"), "lines")
            args = {key: lines}
            call_item = {"type": "dynamicToolCall", "id": f"{turn_id}_d", "tool": name, "arguments": args, "status": "inProgress"}
            e("item/started", {"item": call_item})
            self.server_req += 1
            req_id = self.server_req
            self.emit(tid, turn_id, {"id": req_id, "method": "item/tool/call", "params": {**base, "callId": f"call_{turn_no}", "tool": name, "arguments": args}})
            answer = self.await_response(tid, turn_id, req_id)
            if answer is None:
                failure = f"mock: no answer to item/tool/call within {self.o.tool_timeout_ms} ms"
            else:
                result = answer.get("result") if isinstance(answer.get("result"), dict) else {}
                ok = "error" not in answer and result.get("success") is not False
                e(
                    "item/completed",
                    {"item": {**call_item, "status": "completed" if ok else "failed", "contentItems": result.get("contentItems") or [], "success": ok}},
                )
            reply_text = "Queued."
        else:
            reply_text = "\n".join(lines) if failure is None else "Stopped."

        if failure is None:
            chunks = _chunks(reply_text, self.o.chunk_chars)
            for c in chunks:
                e("item/agentMessage/delta", {"itemId": f"{turn_id}_a", "delta": c})
            e("item/completed", {"item": {"type": "agentMessage", "id": f"{turn_id}_a", "text": reply_text}})
        usage = {"inputTokens": 1200 + 800 * images, "outputTokens": 10 * len(lines), "cachedInputTokens": 0, "reasoningOutputTokens": 0}
        usage["totalTokens"] = usage["inputTokens"] + usage["outputTokens"]
        e("thread/tokenUsage/updated", {"tokenUsage": {"last": usage, "total": usage}})
        turn = {"id": turn_id, "status": "failed" if failure else "completed", "items": [], "error": {"message": failure} if failure else None}
        self.emit(tid, turn_id, {"method": "turn/completed", "params": {"threadId": tid, "turn": turn}})


def _chunks(text: str, size: int) -> list[str]:
    size = max(1, size)
    return [text[i : i + size] for i in range(0, len(text), size)] or [""]


# ----------------------------------------------------------------------------- argv
def parse(argv: list[str]) -> tuple[argparse.Namespace, set[str], dict[str, str], list[str]]:
    ap = argparse.ArgumentParser(prog="mock_codex_app_server.py", allow_abbrev=False, add_help=True)
    ap.add_argument("--delay-ms", type=int, default=0)
    ap.add_argument("--malformed-line", action="store_true")
    ap.add_argument("--unauthorized-tool-attempt", action="store_true")
    ap.add_argument("--crash-mid-turn", action="store_true")
    ap.add_argument("--hang-turn", action="store_true")
    ap.add_argument("--text-mode", action="store_true")
    ap.add_argument("--fault-turn", type=int, default=None)
    ap.add_argument("--signed-out", action="store_true")
    ap.add_argument("--api-key-account", action="store_true")
    ap.add_argument("--mcp-servers", default="demo-server")
    ap.add_argument("--mcp-still-on", action="store_true")
    ap.add_argument("--script")
    ap.add_argument("--log")
    ap.add_argument("--chunk-chars", type=int, default=7)
    ap.add_argument("--tool-timeout-ms", type=int, default=30000)
    ap.add_argument("--allow-api-key-env", action="store_true")
    ap.add_argument("--no-argv-lockdown", action="store_true")
    # Real CLI flags, collected by hand: -c key=value and --disable feature may repeat.
    rest, disabled, config, words = [], set(), {}, []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("-c", "--config", "--disable", "--enable") and i + 1 < len(argv):
            v = argv[i + 1]
            if a == "--disable":
                disabled.add(v)
            elif a in ("-c", "--config") and "=" in v:
                k, val = v.split("=", 1)
                config[k.strip()] = val.strip().strip('"')
            i += 2
            continue
        rest.append(a)
        i += 1
    opts, unknown = ap.parse_known_args(rest)
    for u in unknown:
        if u.startswith("-") and u not in ("--stdio", "--listen"):
            ap.error(f"unrecognized flag: {u}")
        words.append(u)
    if config.get("features.shell_tool", "").lower() == "false":
        disabled.add("shell_tool")
    return opts, disabled, config, words


def main(argv: list[str]) -> int:
    opts, disabled, config, words = parse(_merged_argv(argv))
    if words[:1] != ["app-server"]:
        sys.stderr.write("codex-mock: only the `app-server` subcommand is mocked\n")
        return 2
    if not opts.allow_api_key_env and _paid_keys_present():
        sys.stderr.write(f"codex-mock: refusing to start with paid API key or secret variables set: {', '.join(_paid_keys_present())}\n")
        return EX_LOCKDOWN
    unknown_features = sorted(disabled - KNOWN_FEATURES - {"shell_tool"})
    if unknown_features:
        sys.stderr.write(f"Error: unknown feature `{unknown_features[0]}`\n")
        return 1
    configured = [s for s in opts.mcp_servers.split(",") if s]
    overrides = {k[len("mcp_servers.") : -len(".enabled")] for k in config if k.startswith("mcp_servers.") and k.endswith(".enabled")}
    if overrides - set(configured):
        bad = sorted(overrides - set(configured))[0]
        sys.stderr.write(f"Error: invalid transport\nin `mcp_servers.{bad}`\n")
        return 1
    if not opts.no_argv_lockdown:
        if "shell_tool" not in disabled:
            sys.stderr.write("codex-mock: refusing to start without `--disable shell_tool` or `-c features.shell_tool=false`\n")
            return EX_LOCKDOWN
        off = {k[len("mcp_servers.") : -len(".enabled")] for k, v in config.items() if k.startswith("mcp_servers.") and v.lower() == "false"}
        if set(configured) - off:
            sys.stderr.write(f"codex-mock: refusing to start with MCP servers enabled: {', '.join(sorted(set(configured) - off))}\n")
            return EX_LOCKDOWN
    signal.signal(signal.SIGTERM, lambda *_: _quiet_exit(0))
    signal.signal(signal.SIGINT, lambda *_: _quiet_exit(0))
    return CodexMock(opts, disabled, config).run()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
