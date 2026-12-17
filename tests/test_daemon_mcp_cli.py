"""End-to-end tests for NDJSON `OpenSkydiveDaemon`, stdio `OpenSkydiveMcpServer`, `bin/openskydive` CLI,
and zero-TCC / standard-library-only runtime hygiene."""

from __future__ import annotations

import ast
import io
import json
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from openskydive.daemon import OpenSkydiveDaemon
from openskydive.mcp_server import OpenSkydiveMcpServer
from openskydive.voice import write_synthetic_wav

BIN_OPENSKYDIVE = ROOT / "bin" / "openskydive"

FORBIDDEN_TCC_MODULES = {
    "Quartz",
    "ScreenCaptureKit",
    "ApplicationServices",
    "AVFoundation",
    "CoreGraphics",
    "HIServices",
    "Cocoa",
    "AppKit",
    "objc",
    "pyaudio",
    "sounddevice",
}


class DaemonAndMcpTests(unittest.TestCase):
    def test_daemon_rejects_non_loopback_and_serves_tcp_ndjson(self) -> None:
        daemon = OpenSkydiveDaemon(use_mocks=True)
        self.addCleanup(daemon.close)

        with self.assertRaises(ValueError):
            daemon.start_tcp_server(host="0.0.0.0", port=0)

        server, (host, port) = daemon.start_tcp_server(host="127.0.0.1", port=0)
        th = threading.Thread(target=server.serve_forever, daemon=True)
        th.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        with tempfile.TemporaryDirectory(prefix="openskydive-", dir="/tmp") as tmp:
            wav_path = Path(tmp) / "voice.wav"
            write_synthetic_wav(wav_path, transcript="scroll down", speech_ms=260, pause_ms=300)

            with socket.create_connection((host, port), timeout=5.0) as sock:
                rf = sock.makefile("r", encoding="utf-8")
                wf = sock.makefile("w", encoding="utf-8")

                def _send(obj: dict) -> None:
                    wf.write(json.dumps(obj) + "\n")
                    wf.flush()

                def _read_until(event_name: str) -> tuple[dict, list[dict]]:
                    seen = []
                    for _ in range(30):
                        ln = rf.readline()
                        self.assertTrue(ln, f"EOF waiting for {event_name}; saw {seen}")
                        msg = json.loads(ln)
                        seen.append(msg)
                        if msg.get("event") == event_name:
                            return msg, seen
                    raise AssertionError(f"Did not receive {event_name}")

                _send({"id": 1, "type": "ping"})
                pong, _ = _read_until("pong")
                self.assertEqual(pong["id"], 1)

                _send({"id": 2, "type": "voice_wav", "wav_path": str(wav_path)})
                vres, seen_voice = _read_until("voice_result")
                self.assertEqual(vres["transcript"], "scroll down")
                self.assertTrue(any(m.get("event") == "vad_event" for m in seen_voice))

                # High-risk command -> confirm_request -> confirm_decision
                _send({"id": 3, "type": "command", "text": "send this email"})
                cres, seen_cmd = _read_until("command_result")
                self.assertEqual(cres["result"]["status"], "awaiting_confirm")
                cid = cres["result"]["pending_confirm"]["confirm_id"]
                self.assertTrue(any(m.get("event") == "confirm_request" for m in seen_cmd))

                _send({"id": 4, "type": "confirm_decision", "confirm_id": cid, "approved": True})
                cf_res, _ = _read_until("confirm_result")
                self.assertEqual(cf_res["status"], "dispatched")

                # Takeover & Double-Esc
                _send({"id": 5, "type": "takeover", "kind": "mouse_move"})
                tk_msg, _ = _read_until("hud_update")
                self.assertEqual(tk_msg["state"], "paused")
                self.assertLess(tk_msg["takeover_latency_ms"], 50.0)

                _send({"id": 6, "type": "double_esc"})
                de_msg, _ = _read_until("hud_update")
                self.assertEqual(de_msg["state"], "halted")

                _send({"id": 7, "type": "get_state"})
                st_msg, _ = _read_until("state")
                self.assertTrue(st_msg["state"]["halted"])

                _send({"type": "shutdown"})
                _read_until("shutting_down")

    def test_mcp_server_ndjson_and_content_length_framing_and_safety_enforcement(self) -> None:
        mcp = OpenSkydiveMcpServer(use_mocks=True)
        self.addCleanup(mcp.close)

        # 1. Content-Length framed binary stdio round-trip
        req_obj = {"jsonrpc": "2.0", "id": 10, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}
        req_bytes = json.dumps(req_obj).encode("utf-8")
        framed_in = io.BytesIO(f"Content-Length: {len(req_bytes)}\r\n\r\n".encode("ascii") + req_bytes)
        framed_out = io.BytesIO()
        mcp.serve_binary_stdio(framed_in, framed_out)
        raw_out = framed_out.getvalue()
        self.assertTrue(raw_out.startswith(b"Content-Length:"))
        _, body = raw_out.split(b"\r\n\r\n", 1)
        self.assertEqual(json.loads(body.decode("utf-8"))["id"], 10)

        # 2. Enforce guide mode & SafetyGate on openskydive_act and openskydive_run_task
        mcp.call_tool("openskydive_set_mode", {"mode": "guide"})
        refused = mcp.call_tool("openskydive_act", {"command": "click #ax_save", "utterance": "click save"})
        self.assertTrue(refused["isError"])
        self.assertIn("guide_mode_refuses_click", refused["content"][0]["text"])

        guide_ok = mcp.call_tool("openskydive_act", {"command": 'point #ax_save "Save"', "utterance": "where is save"})
        self.assertFalse(guide_ok["isError"])

        # Switch to background and verify credential typing is blocked by SafetyGate
        mcp.call_tool("openskydive_set_mode", {"mode": "background"})
        mcp.engine.desktop.last_clicked_id = "ax_pw_field"
        cred_block = mcp.call_tool("openskydive_act", {"command": 'type "secret123"', "utterance": "enter password"})
        self.assertTrue(cred_block["isError"])
        self.assertIn("credential_entry", cred_block["content"][0]["text"])

        # Telemetry tool returns 6-clock summary
        telem = mcp.call_tool("openskydive_telemetry", {"limit": 5})
        telem_data = json.loads(telem["content"][0]["text"])
        self.assertGreaterEqual(telem_data["summary"]["trials"], 2)

    def test_turn_plan_filters_mode_refused_and_grounds_live_elements(self) -> None:
        daemon = OpenSkydiveDaemon(use_mocks=True)
        self.addCleanup(daemon.close)
        emitted: list[dict] = []

        # 1. Guide mode refuses actuating scroll reflex -> mode_refused omitted from result.lines
        daemon.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "turn/plan",
                "params": {"utterance": "scroll down", "mode": "guide"},
            },
            emitted.append,
        )
        res1 = emitted[-1]["result"]
        self.assertEqual(res1["status"], "mode_refused")
        self.assertEqual(res1["lines"], [])

        # 2. Live AX elements & app context ingested -> grounded against injected element ID
        daemon.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "turn/plan",
                "params": {
                    "utterance": "click Compose",
                    "mode": "background",
                    "frontmost_app": "Mail",
                    "frontmost_bundle_id": "com.apple.mail",
                    "elements": [
                        {
                            "id": "e42",
                            "role": "AXButton",
                            "label": "Compose",
                            "frame": [100, 120, 90, 30],
                            "enabled": True,
                        }
                    ],
                },
            },
            emitted.append,
        )
        res2 = emitted[-1]["result"]
        self.assertEqual(res2["status"], "completed")
        self.assertEqual(res2["lines"], ["click #e42", 'done "clicked"'])
        self.assertEqual(daemon.engine.desktop.frontmost_bundle_id, "com.apple.mail")


class CliAndHygieneTests(unittest.TestCase):
    def test_cli_doctor_selftest_and_run_text_and_wav(self) -> None:
        with tempfile.TemporaryDirectory(prefix="openskydive-", dir="/tmp") as tmp:
            env = dict(sys.modules["os"].environ)
            env["OPENSKYDIVE_CONFIG"] = str(Path(tmp) / "config.json")

            r_doc = subprocess.run(
                [str(BIN_OPENSKYDIVE), "doctor", "--json"],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertEqual(r_doc.returncode, 0, r_doc.stderr)
            doc_json = json.loads(r_doc.stdout)
            self.assertTrue(doc_json["ok"])
            self.assertEqual(doc_json["tcc_calls"], 0)

            r_txt = subprocess.run(
                [str(BIN_OPENSKYDIVE), "run", "--mode", "background", "--text", "scroll down", "--fixture", "--json"],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertEqual(r_txt.returncode, 0, r_txt.stderr)
            txt_json = json.loads(r_txt.stdout)
            self.assertEqual(txt_json["route"], "reflex")
            self.assertEqual(txt_json["steps"][0]["command"], "scroll down 400")

            wav_file = Path(tmp) / "test.wav"
            write_synthetic_wav(wav_file, transcript="open a new tab", speech_ms=260, pause_ms=300)
            r_wav = subprocess.run(
                [str(BIN_OPENSKYDIVE), "run", "--mode", "background", "--wav", str(wav_file), "--fixture", "--json"],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertEqual(r_wav.returncode, 0, r_wav.stderr)
            wav_json = json.loads(r_wav.stdout)
            self.assertEqual(wav_json["status"], "completed")

    def test_stdlib_only_and_zero_tcc_imports_across_package(self) -> None:
        pkg_root = SRC / "openskydive"
        py_files = sorted(pkg_root.rglob("*.py"))
        self.assertGreaterEqual(len(py_files), 15)

        allowed_optional = {"whisper"}
        for py_path in py_files:
            tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0]
                        self.assertNotIn(top, FORBIDDEN_TCC_MODULES, f"{py_path} imports TCC module {top}")
                        if top != "openskydive" and top not in allowed_optional:
                            self.assertIn(
                                top,
                                sys.stdlib_module_names,
                                f"{py_path} imports non-stdlib module {top}",
                            )
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    top = node.module.split(".")[0]
                    self.assertNotIn(top, FORBIDDEN_TCC_MODULES, f"{py_path} imports TCC module {top}")
                    if top != "openskydive" and top not in allowed_optional:
                        self.assertIn(
                            top,
                            sys.stdlib_module_names,
                            f"{py_path} imports non-stdlib module {top}",
                        )


if __name__ == "__main__":
    unittest.main()
