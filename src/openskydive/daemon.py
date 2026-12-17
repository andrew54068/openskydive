"""Local NDJSON daemon (`openskydive serve`) bridging `OpenSkydive.app` HUD/MenuBar and runtime."""

from __future__ import annotations

import json
import socketserver
import sys
import threading
from pathlib import Path
from typing import Any, Callable, TextIO

from .config import VALID_MODES, OpenSkydiveConfig
from .synergy import SynergyEngine
from .telemetry import TrialTimer
from .voice import EnergyVAD, create_stt_backend

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class OpenSkydiveDaemon:
    """Stateful NDJSON bridge handling `ping`, `command`, `voice_wav`, `set_mode`,
    `confirm_decision`, `takeover`, `double_esc`, and `get_state`."""

    def __init__(
        self,
        engine: SynergyEngine | None = None,
        *,
        config: OpenSkydiveConfig | None = None,
        use_mocks: bool = True,
    ) -> None:
        cfg = config or (engine.config if engine else OpenSkydiveConfig())
        self.engine = engine or SynergyEngine(config=cfg, use_mocks=use_mocks)
        self.vad = EnergyVAD(
            speculative_stt_ms=self.engine.config.speculative_stt_ms,
            vad_pause_ms=self.engine.config.vad_pause_ms,
            stt_backend=create_stt_backend(prefer_whisper=False),
            on_barge_in=self.engine.cancel_all,
        )
        self._lock = threading.Lock()

    def state_dict(self) -> dict[str, Any]:
        cfg = self.engine.config
        tk = self.engine.desktop.takeover
        return {
            "mode": cfg.mode,
            "effective_mode": cfg.effective_mode,
            "drive_enabled": cfg.drive_enabled,
            "synergy_mode": cfg.synergy_mode,
            "primary_lane": cfg.primary_lane,
            "arbiter_lane": cfg.arbiter_lane,
            "halted": tk.halted,
            "paused": tk.paused,
            "takeover_active": tk.takeover_active,
            "frame_id": self.engine.desktop.frame_id,
            "pending_confirm_ids": sorted(self.engine.pending_confirmations.keys()),
            "telemetry_summary": self.engine.telemetry.summarize(),
        }

    def handle_message(
        self,
        msg: dict[str, Any],
        emit: Callable[[dict[str, Any]], None],
    ) -> None:
        req_id = msg.get("id")
        mtype = str(msg.get("type") or msg.get("method") or "").strip()

        def _send(payload: dict[str, Any]) -> None:
            out = dict(payload)
            if req_id is not None and "id" not in out:
                out["id"] = req_id
            emit(out)

        if mtype == "ping":
            _send(
                {
                    "event": "pong",
                    "mode": self.engine.config.effective_mode,
                    "halted": self.engine.desktop.takeover.halted,
                    "paused": self.engine.desktop.takeover.paused,
                }
            )
            return

        if mtype == "get_state":
            _send({"event": "state", "state": self.state_dict()})
            return

        if mtype == "set_mode":
            new_mode = str(msg.get("mode") or "").strip()
            if new_mode not in VALID_MODES:
                _send({"event": "error", "error": f"Invalid mode {new_mode!r}"})
                return
            with self._lock:
                self.engine.config.mode = new_mode
                if "drive_enabled" in msg:
                    self.engine.config.drive_enabled = bool(msg["drive_enabled"])
                elif new_mode == "drive":
                    self.engine.config.drive_enabled = True
                if msg.get("reset_halt"):
                    self.engine.desktop.takeover.reset()
            _send(
                {
                    "event": "hud_update",
                    "state": "idle",
                    "mode": self.engine.config.effective_mode,
                    "drive_enabled": self.engine.config.drive_enabled,
                }
            )
            return

        if mtype == "takeover":
            kind = str(msg.get("kind") or "mouse_move")
            ev = self.engine.desktop.takeover.trigger_human_takeover(kind=kind)
            self.engine.cancel_all()
            _send(
                {
                    "event": "hud_update",
                    "state": "paused",
                    "takeover_kind": ev.kind,
                    "takeover_latency_ms": ev.latency_ms,
                }
            )
            return

        if mtype == "double_esc":
            ev = self.engine.desktop.takeover.trigger_double_esc()
            self.engine.cancel_all()
            with self._lock:
                self.engine.config.drive_enabled = False
                if self.engine.config.mode == "drive":
                    self.engine.config.mode = "background"
                self.engine.pending_confirmations.clear()
            _send(
                {
                    "event": "hud_update",
                    "state": "halted",
                    "mode": self.engine.config.effective_mode,
                    "drive_enabled": False,
                    "takeover_latency_ms": ev.latency_ms,
                }
            )
            return

        if mtype == "confirm_decision":
            cid = str(msg.get("confirm_id") or "")
            approved = bool(msg.get("approved"))
            timer = TrialTimer(
                task=f"confirm:{cid}",
                provider_lane="safety_confirm",
                mode=self.engine.config.effective_mode,
            )
            with timer.stage("dispatch"):
                step = self.engine.resolve_confirmation(cid, approved, on_event=_send)
            rec = self.engine.telemetry.record(
                timer.finish(
                    cloud_calls=0,
                    hit_target=(step.status in ("dispatched", "planned_dry_run")),
                    safety_intercepted=not approved,
                )
            )
            _send(
                {
                    "event": "confirm_result",
                    "confirm_id": cid,
                    "approved": approved,
                    "status": step.status,
                    "reason": step.reason,
                    "command": step.command,
                    "telemetry": rec.to_dict(),
                }
            )
            return

        if mtype == "turn/plan":
            params = msg.get("params") if isinstance(msg.get("params"), dict) else msg
            text = str(params.get("utterance") or params.get("text") or "").strip()
            if not text:
                _send({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": "utterance required"}})
                return
            override_mode = params.get("mode")
            syn = str(params.get("synergy_mode") or "").strip()
            if syn in ("duet_race", "speculative_race"):
                self.engine.config.synergy_mode = "speculative_race"
            elif syn in ("arbiter", "tiered_arbiter"):
                self.engine.config.synergy_mode = "tiered_arbiter"
            front_app = params.get("frontmost_app")
            front_bundle = params.get("frontmost_bundle_id")
            raw_elements = params.get("elements")
            if (
                (isinstance(front_app, str) and front_app.strip())
                or (isinstance(front_bundle, str) and front_bundle.strip())
                or (isinstance(raw_elements, list) and any(isinstance(item, dict) for item in raw_elements))
            ):
                with self._lock:
                    if isinstance(front_app, str) and front_app.strip():
                        self.engine.desktop.frontmost_app = front_app.strip()
                    if isinstance(front_bundle, str) and front_bundle.strip():
                        self.engine.desktop.frontmost_bundle_id = front_bundle.strip()
                    if isinstance(raw_elements, list):
                        mapped_elements: list[dict[str, Any]] = []
                        for item in raw_elements:
                            if not isinstance(item, dict):
                                continue
                            eid = str(item.get("id") or "").strip()
                            if not eid:
                                continue
                            label = str(item.get("label") if item.get("label") is not None else (item.get("title") or ""))
                            raw_frame = item.get("frame")
                            if isinstance(raw_frame, (list, tuple)) and len(raw_frame) == 4:
                                frame = [float(v) for v in raw_frame]
                            else:
                                frame = [0.0, 0.0, 40.0, 24.0]
                            mapped_elements.append(
                                {
                                    "id": eid,
                                    "has_ax": bool(item.get("has_ax", True)),
                                    "role": str(item.get("role") or "AXUnknown"),
                                    "label": label,
                                    "title": label,
                                    "app": str(item.get("app") or self.engine.desktop.frontmost_app),
                                    "bundle_id": str(item.get("bundle_id") or self.engine.desktop.frontmost_bundle_id),
                                    "frame": frame,
                                    "z": int(item.get("z") if item.get("z") is not None else item.get("z_index", 1)),
                                    "enabled": bool(item.get("enabled", True)),
                                    "blocker": bool(item.get("blocker", False)),
                                }
                            )
                        if mapped_elements:
                            self.engine.desktop.elements = mapped_elements
                    self.engine.desktop._bump_frame()
            res = self.engine.execute(
                text,
                lang=str(params.get("lang") or "en"),
                source="text",
                mode=override_mode if override_mode in VALID_MODES else None,
            )
            lines = [
                s.command
                for s in res.steps
                if s.command and s.status not in ("blocked", "mode_refused", "refused_by_mode", "halted")
            ]
            _send(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "status": res.status,
                        "route": res.route,
                        "lines": lines,
                        "result": res.to_dict(),
                    },
                }
            )
            return

        if mtype == "command":
            text = str(msg.get("text") or msg.get("utterance") or "").strip()
            if not text:
                _send({"event": "error", "error": "command requires non-empty 'text'"})
                return
            lang = str(msg.get("lang") or "en")
            override_mode = msg.get("mode")
            res = self.engine.execute(
                text,
                lang=lang,
                source="text",
                mode=override_mode,
                on_event=_send,
            )
            _send({"event": "command_result", "result": res.to_dict()})
            return

        if mtype == "voice_wav":
            wav_path = str(msg.get("wav_path") or "").strip()
            if not wav_path or not Path(wav_path).exists():
                _send({"event": "error", "error": f"WAV file not found: {wav_path!r}"})
                return
            lang = str(msg.get("lang") or "en")
            transcript, vad_events = self.vad.process_wav_file(wav_path)
            for vev in vad_events:
                _send(
                    {
                        "event": "vad_event",
                        "kind": vev.kind,
                        "frame_index": vev.frame_index,
                        "stream_time_ms": vev.stream_time_ms,
                        "transcript": vev.transcript,
                        "processing_latency_ms": vev.processing_latency_ms,
                    }
                )
            if not transcript:
                _send({"event": "voice_result", "transcript": None, "result": None})
                return
            res = self.engine.execute(
                transcript,
                lang=lang,
                source="voice",
                mode=msg.get("mode"),
                on_event=_send,
            )
            _send({"event": "voice_result", "transcript": transcript, "result": res.to_dict()})
            return

        _send({"event": "error", "error": f"Unknown daemon message type {mtype!r}"})

    def serve_streams(self, reader: TextIO, writer: TextIO) -> int:
        write_lock = threading.Lock()

        def _emit(obj: dict[str, Any]) -> None:
            line = json.dumps(obj, ensure_ascii=False)
            with write_lock:
                writer.write(line + "\n")
                writer.flush()

        for raw in reader:
            stripped = raw.strip()
            if not stripped:
                continue
            try:
                msg = json.loads(stripped)
            except json.JSONDecodeError as exc:
                _emit({"event": "error", "error": f"Invalid JSON: {exc}"})
                continue
            if not isinstance(msg, dict):
                _emit({"event": "error", "error": "NDJSON message must be a JSON object"})
                continue
            if msg.get("type") == "shutdown":
                _emit({"event": "shutting_down"})
                break
            self.handle_message(msg, _emit)
        return 0

    def serve_stdio(self) -> int:
        return self.serve_streams(sys.stdin, sys.stdout)

    def start_tcp_server(
        self,
        host: str = "127.0.0.1",
        port: int = 0,
    ) -> tuple[socketserver.ThreadingTCPServer, tuple[str, int]]:
        if host not in LOOPBACK_HOSTS:
            raise ValueError(
                f"Refusing to bind OpenSkydive actuation bridge to non-loopback host {host!r}"
            )
        daemon = self

        class _ThreadedNDJSONServer(socketserver.ThreadingTCPServer):
            allow_reuse_address = True
            daemon_threads = True

        class _Handler(socketserver.StreamRequestHandler):
            def handle(self) -> None:
                reader = self.rfile
                wlock = threading.Lock()

                def _emit(obj: dict[str, Any]) -> None:
                    data = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
                    with wlock:
                        self.wfile.write(data)
                        self.wfile.flush()

                while True:
                    raw_bytes = reader.readline()
                    if not raw_bytes:
                        break
                    stripped = raw_bytes.decode("utf-8", errors="replace").strip()
                    if not stripped:
                        continue
                    try:
                        msg = json.loads(stripped)
                    except json.JSONDecodeError as exc:
                        _emit({"event": "error", "error": f"Invalid JSON: {exc}"})
                        continue
                    if not isinstance(msg, dict):
                        _emit({"event": "error", "error": "NDJSON message must be an object"})
                        continue
                    if msg.get("type") == "shutdown":
                        _emit({"event": "shutting_down"})
                        threading.Thread(target=self.server.shutdown, daemon=True).start()
                        break
                    daemon.handle_message(msg, _emit)

        server = _ThreadedNDJSONServer((host, int(port)), _Handler)
        bound_host, bound_port = server.server_address[:2]
        return server, (str(bound_host), int(bound_port))

    def close(self) -> None:
        self.engine.close()
