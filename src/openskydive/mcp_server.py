"""Stdio JSON-RPC 2.0 Model Context Protocol (`openskydive mcp`) server exposing all 6 OpenSkydive tools
with full SafetyGate and execution-mode enforcement."""

from __future__ import annotations

import base64
import json
import sys
from typing import Any, BinaryIO, TextIO

from .config import VALID_MODES, OpenSkydiveConfig
from .grammar import GrammarError, canonical, parse_action
from .safety import PRIVACY_EXCLUDED_APPS
from .synergy import SynergyEngine
from .telemetry import TrialTimer

MCP_PROTOCOL_VERSION = "2024-11-05"

MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": "openskydive_observe",
        "description": "Capture current desktop AX/Set-of-Marks snapshot, dHash delta, and active execution mode (redacts privacy-excluded apps).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "include_image": {
                    "type": "boolean",
                    "description": "Include Set-of-Marks PNG screenshot as base64.",
                }
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "openskydive_run_task",
        "description": "Execute a natural-language task through Tier 0 local reflex, Cross-Family Synergy planner, Grounding, and SafetyGate.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "User instruction or voice utterance."},
                "mode": {
                    "type": "string",
                    "enum": list(VALID_MODES),
                    "description": "Optional execution mode override.",
                },
                "lang": {"type": "string", "description": "BCP-47 language tag (default 'en')."},
            },
            "required": ["text"],
            "additionalProperties": False,
        },
    },
    {
        "name": "openskydive_act",
        "description": "Validate, safety-gate, and execute one OpenSkydive v1 grammar action line (or approve/reject a pending confirmation).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "Single v1 grammar line (e.g. 'scroll down 400', 'click #ax_save')."},
                "utterance": {"type": "string", "description": "Originating user request for provenance alignment."},
                "confirm_id": {"type": "string", "description": "Pending confirmation id to approve or reject."},
                "approved": {"type": "boolean", "description": "User decision when resolving confirm_id."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "openskydive_set_mode",
        "description": "Switch OpenSkydive execution mode (`dry_run`, `guide`, `background`, `drive`).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": list(VALID_MODES)},
                "drive_enabled": {"type": "boolean"},
                "reset_halt": {"type": "boolean"},
            },
            "required": ["mode"],
            "additionalProperties": False,
        },
    },
    {
        "name": "openskydive_stop",
        "description": "Immediate emergency stop (Double-Esc equivalent): cancels active turns, clears queues, and exits drive mode.",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "openskydive_telemetry",
        "description": "Return 6-clock telemetry summary (p50/p95 latencies, hit rate, safety interceptions) and recent records.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "description": "Maximum recent trial records to include (default 20)."}
            },
            "additionalProperties": False,
        },
    },
]


class OpenSkydiveMcpServer:
    """JSON-RPC 2.0 MCP server enforcing SafetyGate and mode rules on every tool call."""

    def __init__(
        self,
        engine: SynergyEngine | None = None,
        *,
        config: OpenSkydiveConfig | None = None,
        use_mocks: bool = True,
    ) -> None:
        cfg = config or (engine.config if engine else OpenSkydiveConfig())
        self.engine = engine or SynergyEngine(config=cfg, use_mocks=use_mocks)
        self.initialized = False

    def _tool_result(self, payload: dict[str, Any], *, is_error: bool = False) -> dict[str, Any]:
        return {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(payload, ensure_ascii=False),
                }
            ],
            "isError": bool(is_error),
        }

    def _is_frontmost_privacy_excluded(self) -> bool:
        bundle = self.engine.desktop.frontmost_bundle_id.strip().lower()
        app = self.engine.desktop.frontmost_app.strip().lower()
        return (
            bundle in self.engine.safety_gate.excluded_bundles
            or app in PRIVACY_EXCLUDED_APPS
        )

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        args = arguments or {}

        if name == "openskydive_observe":
            if self._is_frontmost_privacy_excluded():
                return self._tool_result(
                    {
                        "status": "blocked",
                        "reason": "privacy_excluded_app",
                        "frontmost_app": self.engine.desktop.frontmost_app,
                        "frontmost_bundle_id": self.engine.desktop.frontmost_bundle_id,
                    },
                    is_error=True,
                )
            snap = self.engine.desktop.snapshot()
            body: dict[str, Any] = {
                "frame_id": snap.frame_id,
                "mode": self.engine.config.effective_mode,
                "drive_enabled": self.engine.config.drive_enabled,
                "frontmost_app": snap.frontmost_app,
                "frontmost_bundle_id": snap.frontmost_bundle_id,
                "dhash": f"{snap.dhash:016x}",
                "changed": snap.delta.changed,
                "roi": list(snap.delta.roi) if snap.delta.roi else None,
                "elements": snap.elements,
                "som_marks": snap.som_marks,
            }
            if args.get("include_image"):
                body["image_base64_png"] = base64.b64encode(snap.png_bytes).decode("ascii")
            return self._tool_result(body)

        if name == "openskydive_run_task":
            text = str(args.get("text") or "").strip()
            if not text:
                return self._tool_result({"error": "'text' must be non-empty"}, is_error=True)
            mode_override = args.get("mode")
            if mode_override is not None and mode_override not in VALID_MODES:
                return self._tool_result({"error": f"Invalid mode {mode_override!r}"}, is_error=True)
            res = self.engine.execute(
                text,
                lang=str(args.get("lang") or "en"),
                source="text",
                mode=mode_override,
            )
            is_err = res.status in ("blocked", "mode_refused", "error")
            return self._tool_result(res.to_dict(), is_error=is_err)

        if name == "openskydive_act":
            if args.get("confirm_id"):
                cid = str(args["confirm_id"])
                approved = bool(args.get("approved", False))
                step = self.engine.resolve_confirmation(cid, approved)
                is_err = step.status in ("blocked", "halted")
                return self._tool_result(
                    {
                        "status": step.status,
                        "verdict": step.verdict,
                        "reason": step.reason,
                        "command": step.command,
                        "confirm_id": cid,
                    },
                    is_error=is_err,
                )

            raw_cmd = str(args.get("command") or "").strip()
            if not raw_cmd:
                return self._tool_result(
                    {"error": "'command' or 'confirm_id' is required"},
                    is_error=True,
                )
            try:
                canon_cmd = canonical(raw_cmd)
                ast = parse_action(canon_cmd)
            except GrammarError as exc:
                return self._tool_result({"error": f"GrammarError: {exc}"}, is_error=True)

            eff_mode = self.engine.config.effective_mode
            drive_ok = self.engine.config.drive_enabled
            utterance = str(args.get("utterance") or canon_cmd)
            timer = TrialTimer(task=f"mcp_act:{ast['verb']}", provider_lane="mcp_direct", mode=eff_mode)
            with timer.stage("observation"):
                snap = self.engine.desktop.snapshot()

            step, pending, _ = self.engine._execute_command_line(
                cmd=canon_cmd,
                utterance=utterance,
                mode=eff_mode,
                drive_enabled=drive_ok,
                snap=snap,
                route_kind="mcp_act",
                arbiter_lane=None,
                timer=timer,
            )
            rec = self.engine.telemetry.record(
                timer.finish(
                    cloud_calls=0,
                    hit_target=step.status in ("dispatched", "planned_dry_run", "guide_overlay"),
                    safety_intercepted=step.status in ("blocked", "awaiting_confirm"),
                )
            )
            payload: dict[str, Any] = {
                "status": step.status,
                "verdict": step.verdict,
                "reason": step.reason,
                "risk": step.risk,
                "command": step.command,
                "confirm_id": pending.confirm_id if pending else None,
                "frame_id": self.engine.desktop.frame_id,
                "telemetry": rec.to_dict(),
            }
            return self._tool_result(
                payload,
                is_error=(step.status in ("blocked", "mode_refused", "halted")),
            )

        if name == "openskydive_set_mode":
            new_mode = str(args.get("mode") or "").strip()
            if new_mode not in VALID_MODES:
                return self._tool_result({"error": f"Invalid mode {new_mode!r}"}, is_error=True)
            self.engine.config.mode = new_mode
            if "drive_enabled" in args:
                self.engine.config.drive_enabled = bool(args["drive_enabled"])
            elif new_mode == "drive":
                self.engine.config.drive_enabled = True
            if args.get("reset_halt"):
                self.engine.desktop.takeover.reset()
            return self._tool_result(
                {
                    "mode": self.engine.config.mode,
                    "effective_mode": self.engine.config.effective_mode,
                    "drive_enabled": self.engine.config.drive_enabled,
                    "halted": self.engine.desktop.takeover.halted,
                }
            )

        if name == "openskydive_stop":
            ev = self.engine.desktop.takeover.trigger_double_esc()
            self.engine.cancel_all()
            self.engine.config.drive_enabled = False
            if self.engine.config.mode == "drive":
                self.engine.config.mode = "background"
            self.engine.pending_confirmations.clear()
            return self._tool_result(
                {
                    "status": "halted",
                    "mode": self.engine.config.effective_mode,
                    "drive_enabled": False,
                    "latency_ms": ev.latency_ms,
                }
            )

        if name == "openskydive_telemetry":
            limit = max(1, int(args.get("limit", 20)))
            recent = [r.to_dict() for r in self.engine.telemetry.records[-limit:]]
            return self._tool_result(
                {
                    "summary": self.engine.telemetry.summarize(),
                    "recent_records": recent,
                }
            )

        raise KeyError(name)

    def handle_rpc(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        method = msg.get("method")
        rid = msg.get("id")
        params = msg.get("params") or {}

        # Notifications have no `id`
        if rid is None:
            if method in ("notifications/initialized", "initialized"):
                self.initialized = True
            elif method == "notifications/cancelled":
                self.engine.cancel_all()
            return None

        if not isinstance(method, str):
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "error": {"code": -32600, "message": "Invalid Request"},
            }

        if method == "initialize":
            self.initialized = True
            client_proto = params.get("protocolVersion") if isinstance(params, dict) else None
            proto = client_proto if isinstance(client_proto, str) and client_proto else MCP_PROTOCOL_VERSION
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "protocolVersion": proto,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "openskydive", "version": "0.1.0"},
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": rid, "result": {}}

        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": rid, "result": {"tools": MCP_TOOLS}}

        if method == "tools/call":
            if not isinstance(params, dict) or not isinstance(params.get("name"), str):
                return {
                    "jsonrpc": "2.0",
                    "id": rid,
                    "error": {"code": -32602, "message": "tools/call requires string 'name'"},
                }
            tool_name = params["name"]
            tool_args = params.get("arguments")
            if tool_args is not None and not isinstance(tool_args, dict):
                return {
                    "jsonrpc": "2.0",
                    "id": rid,
                    "error": {"code": -32602, "message": "'arguments' must be an object"},
                }
            try:
                res = self.call_tool(tool_name, tool_args)
                return {"jsonrpc": "2.0", "id": rid, "result": res}
            except KeyError:
                return {
                    "jsonrpc": "2.0",
                    "id": rid,
                    "error": {"code": -32601, "message": f"Unknown tool: {tool_name}"},
                }

        return {
            "jsonrpc": "2.0",
            "id": rid,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    def serve_text_streams(self, reader: TextIO, writer: TextIO) -> int:
        """Serve newline-delimited JSON-RPC 2.0 over stdio (MCP 2024-11-05+ stdio transport)."""
        for raw in reader:
            stripped = raw.strip()
            if not stripped:
                continue
            try:
                msg = json.loads(stripped)
            except json.JSONDecodeError:
                err_resp = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": "Parse error"},
                }
                writer.write(json.dumps(err_resp) + "\n")
                writer.flush()
                continue
            if not isinstance(msg, dict):
                err_resp = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32600, "message": "Invalid Request"},
                }
                writer.write(json.dumps(err_resp) + "\n")
                writer.flush()
                continue
            reply = self.handle_rpc(msg)
            if reply is not None:
                writer.write(json.dumps(reply, ensure_ascii=False) + "\n")
                writer.flush()
        return 0

    def serve_binary_stdio(self, reader: BinaryIO, writer: BinaryIO) -> int:
        """Serve both NDJSON and Content-Length framed JSON-RPC 2.0 seamlessly over binary stdio."""
        while True:
            first_line = reader.readline()
            if not first_line:
                break
            if first_line.lower().startswith(b"content-length:"):
                length = int(first_line.split(b":", 1)[1].strip())
                while True:
                    hdr = reader.readline()
                    if not hdr or hdr in (b"\r\n", b"\n"):
                        break
                body_bytes = reader.read(length)
                use_framing = True
            else:
                stripped = first_line.strip()
                if not stripped:
                    continue
                body_bytes = stripped
                use_framing = False

            try:
                msg = json.loads(body_bytes.decode("utf-8"))
                if not isinstance(msg, dict):
                    raise ValueError("not an object")
                reply = self.handle_rpc(msg)
            except (UnicodeDecodeError, json.JSONDecodeError):
                reply = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": "Parse error"},
                }
            except ValueError:
                reply = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32600, "message": "Invalid Request"},
                }

            if reply is not None:
                encoded = json.dumps(reply, ensure_ascii=False).encode("utf-8")
                if use_framing:
                    writer.write(f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii") + encoded)
                else:
                    writer.write(encoded + b"\n")
                writer.flush()
        return 0

    def serve_stdio(self) -> int:
        return self.serve_binary_stdio(sys.stdin.buffer, sys.stdout.buffer)

    def close(self) -> None:
        self.engine.close()
