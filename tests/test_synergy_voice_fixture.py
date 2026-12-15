"""Tests for `FixtureDesktop`, `TakeoverSimulator`, `EnergyVAD`, and `SynergyEngine`."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from openskydive.config import OpenSkydiveConfig
from openskydive.fixture import FixtureDesktop, TakeoverSimulator
from openskydive.grammar import ModeViolationError
from openskydive.synergy import SynergyEngine
from openskydive.voice import (
    BYTES_PER_FRAME,
    EnergyVAD,
    create_stt_backend,
    read_wav_pcm16_frames,
    write_synthetic_wav,
)


class FixtureAndTakeoverTests(unittest.TestCase):
    def test_12_control_fixture_modes_and_scenarios(self) -> None:
        desktop = FixtureDesktop()
        snap1 = desktop.snapshot()
        self.assertEqual(len(snap1.elements), 12)
        self.assertEqual(snap1.display["size_pt"], [1440, 900])
        self.assertEqual(snap1.capture["pixel_size"], [2880, 1800])
        self.assertEqual(snap1.capture["image_size"], [720, 450])

        # dry_run records planned event without actuating
        dec_dry, ev_dry = desktop.apply_action("click #ax_save", mode="dry_run")
        self.assertFalse(dec_dry.actuate)
        self.assertIsNotNone(ev_dry)
        self.assertEqual(len(desktop.actuated_events), 0)

        # guide refuses click, permits point
        with self.assertRaises(ModeViolationError):
            desktop.apply_action("click #ax_save", mode="guide")
        dec_guide, _ = desktop.apply_action('point #ax_save "Save"', mode="guide")
        self.assertTrue(dec_guide.allowed)
        self.assertEqual(len(desktop.guide_overlays), 1)

        # Modal sheet changes frame and dHash
        desktop.set_modal_sheet(True)
        snap2 = desktop.snapshot()
        self.assertNotEqual(snap1.dhash, snap2.dhash)

        # Blue -> Red screen flip scenario
        desktop.load_screen_flip_frame("A")
        snap_a = desktop.snapshot()
        desktop.load_screen_flip_frame("B")
        snap_b = desktop.snapshot()
        self.assertEqual((snap_a.frame_id, snap_b.frame_id), ("frame-A", "frame-B"))
        self.assertNotEqual(snap_a.dhash, snap_b.dhash)

    def test_takeover_and_double_esc_under_50ms_with_zero_trailing_events(self) -> None:
        tk = TakeoverSimulator()
        desktop = FixtureDesktop(takeover=tk)

        # Single Esc does not halt
        self.assertIsNone(tk.press_esc(now=10.0))
        self.assertTrue(tk.can_actuate())

        # Second Esc after > 400 ms does not halt
        self.assertIsNone(tk.press_esc(now=10.6))
        self.assertTrue(tk.can_actuate())

        # Human mouse takeover halts actuation in < 50 ms
        ev = tk.trigger_human_takeover("mouse_move")
        self.assertLess(ev.latency_ms, 50.0)
        self.assertFalse(tk.can_actuate())
        _, trailing = desktop.apply_action("scroll down 400", mode="drive", drive_enabled=True)
        self.assertIsNone(trailing)
        self.assertEqual(len(desktop.actuated_events), 0)

        # Resume restores actuation; Double-Esc (< 400 ms) permanently halts until explicit reset
        tk.resume()
        self.assertTrue(tk.can_actuate())
        esc_ev = tk.trigger_double_esc(gap_ms=90.0)
        self.assertTrue(esc_ev.halted)
        self.assertLess(esc_ev.latency_ms, 50.0)
        tk.resume()  # resume alone cannot clear a Double-Esc halt
        self.assertFalse(tk.can_actuate())


class VoiceVADTests(unittest.TestCase):
    def test_120ms_speculative_260ms_commit_and_sub_20ms_barge_in(self) -> None:
        with tempfile.TemporaryDirectory(prefix="openskydive-", dir="/tmp") as tmp:
            wav = Path(tmp) / "cmd.wav"
            write_synthetic_wav(
                wav,
                transcript="next tap",
                leading_silence_ms=40,
                speech_ms=240,
                pause_ms=300,
            )
            frames = read_wav_pcm16_frames(wav)
            self.assertGreater(len(frames), 20)

            barge_calls: list[int] = []
            vad = EnergyVAD(
                speculative_stt_ms=120,
                vad_pause_ms=260,
                stt_backend=create_stt_backend(prefer_whisper=False),
                on_barge_in=lambda: barge_calls.append(1),
            )
            text, events = vad.process_wav_file(wav)
            self.assertEqual(text, "next tap")

            by_kind = {e.kind: e for e in events}
            self.assertIn("speech_start", by_kind)
            self.assertIn("speculative_stt", by_kind)
            self.assertIn("endpoint_commit", by_kind)
            # 260 ms commit - 120 ms speculative = 140 ms gap (7 frames)
            self.assertEqual(
                by_kind["endpoint_commit"].stream_time_ms - by_kind["speculative_stt"].stream_time_ms,
                140,
            )

            # Barge-in during active agent output fires on the very first 20 ms voiced frame (< 20 ms)
            vad.set_agent_output_active(True)
            loud = b"\x00\x28" * (BYTES_PER_FRAME // 2)
            barge_evs = vad.process_frame(loud)
            self.assertEqual(len(barge_calls), 1)
            self.assertEqual(barge_evs[0].kind, "barge_in")
            self.assertLess(barge_evs[0].processing_latency_ms, 20.0)


class SynergyEngineTests(unittest.TestCase):
    def test_reflex_followup_confirm_freshness_stall_and_speculative_race(self) -> None:
        cfg = OpenSkydiveConfig(mode="background", confirm_high_risk=True)
        engine = SynergyEngine(config=cfg, use_mocks=True)
        self.addCleanup(engine.close)

        # 1. Tier 0 reflex + contextual follow-up ("a lil more") with 0 cloud calls
        r1 = engine.execute("scroll down")
        self.assertEqual(r1.route, "reflex")
        self.assertEqual(r1.steps[0].command, "scroll down 400")
        self.assertEqual(r1.telemetry.tokens_or_calls["cloud_calls"], 0)

        r2 = engine.execute("a lil more")
        self.assertEqual(r2.route, "reflex")
        self.assertEqual(r2.steps[0].command, "scroll down 150")
        self.assertEqual(r2.telemetry.tokens_or_calls["cloud_calls"], 0)

        # 2. High-risk user request triggers awaiting_confirm; screen flip invalidates stale confirmation
        r_send = engine.execute("send this email")
        self.assertEqual(r_send.status, "awaiting_confirm")
        assert r_send.pending_confirm is not None
        cid = r_send.pending_confirm.confirm_id

        # If screen flips before approval, confirmation must fail closed as stale
        engine.desktop._bump_frame()
        stale_out = engine.resolve_confirmation(cid, approved=True)
        self.assertEqual(stale_out.status, "blocked")
        self.assertEqual(stale_out.reason, "stale_frame_after_confirm")

        # Fresh confirmation executes cleanly when approved
        r_send2 = engine.execute("send this email")
        assert r_send2.pending_confirm is not None
        ok_out = engine.resolve_confirmation(r_send2.pending_confirm.confirm_id, approved=True)
        self.assertEqual(ok_out.status, "dispatched")

        # 3. Speculative race disagreement escalates to confirm gate
        with tempfile.TemporaryDirectory(prefix="openskydive-", dir="/tmp") as tmp:
            s1 = Path(tmp) / "lane1.json"
            s2 = Path(tmp) / "lane2.json"
            s1.write_text(json.dumps([["click #ax_apply", 'done "a"']]), encoding="utf-8")
            s2.write_text(json.dumps([["click #ax_save", 'done "b"']]), encoding="utf-8")

            from openskydive.providers import AgyStreamAdapter, ClaudeStreamAdapter, mock_python_cmd

            mocks_dir = ROOT / "mocks"
            a1 = AgyStreamAdapter(
                mock_python_cmd(mocks_dir / "mock_agy_stream_json.py"),
                extra_args=["--script", str(s1)],
            )
            a2 = ClaudeStreamAdapter(
                mock_python_cmd(mocks_dir / "mock_claude_stream_json.py"),
                extra_args=["--script", str(s2)],
            )
            race_engine = SynergyEngine(
                config=OpenSkydiveConfig(mode="background", synergy_mode="speculative_race"),
                use_mocks=True,
                adapter_overrides={
                    "agy:gemini-4-hydrogen-low|arbiter=0": a1,
                    "agy:gemini-4-carbon-low|arbiter=0": a2,
                },
            )
            try:
                res_disagree = race_engine.execute("click the button on the bottom right")
                self.assertFalse(res_disagree.race_agreement)
                # Disagreement must not blindly dispatch; it either blocks or asks confirm
                self.assertIn(res_disagree.status, ("awaiting_confirm", "blocked"))
            finally:
                race_engine.close()

            # 4. Speculative race cancels hung loser mid-turn and commits fast winner
            fast_ad = AgyStreamAdapter(mock_python_cmd(mocks_dir / "mock_agy_stream_json.py"))
            hung_ad = ClaudeStreamAdapter(
                mock_python_cmd(mocks_dir / "mock_claude_stream_json.py"),
                extra_args=["--hang-turn", "--fault-turn", "1"],
            )
            race_cancel_engine = SynergyEngine(
                config=OpenSkydiveConfig(mode="background", synergy_mode="speculative_race"),
                use_mocks=True,
                adapter_overrides={
                    "agy:gemini-4-hydrogen-low|arbiter=0": fast_ad,
                    "agy:gemini-4-carbon-low|arbiter=0": hung_ad,
                },
            )
            try:
                res_fast = race_cancel_engine.execute("click save")
                self.assertEqual(res_fast.status, "completed")
                self.assertEqual(res_fast.steps[0].command, "click #ax_save")
            finally:
                race_cancel_engine.close()


if __name__ == "__main__":
    unittest.main()
