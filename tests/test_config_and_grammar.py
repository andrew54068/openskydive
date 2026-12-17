"""Unit tests for `openskydive.config` and `openskydive.grammar`."""

from __future__ import annotations

import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from openskydive.config import (
    DEFAULT_FALLBACK_LANES,
    DEFAULT_PRIVACY_EXCLUDED_BUNDLES,
    OpenSkydiveConfig,
    default_config_path,
    load_config,
    save_config,
)
from openskydive.grammar import (
    GrammarError,
    IncrementalLineParser,
    ModeViolationError,
    canonical,
    canonical_or_none,
    check_mode_permission,
    enforce_mode,
    normalize_chord,
    parse_action,
)


class ConfigTests(unittest.TestCase):
    def test_exact_defaults(self) -> None:
        cfg = OpenSkydiveConfig()
        self.assertEqual(cfg.mode, "background")
        self.assertFalse(cfg.drive_enabled)
        self.assertEqual(cfg.synergy_mode, "speculative_race")
        self.assertEqual(cfg.primary_lane, "agy:gemini-4-hydrogen-low")
        self.assertEqual(cfg.arbiter_lane, "agy:claude-sonnet-5-5-low")
        self.assertEqual(cfg.fallback_lanes, DEFAULT_FALLBACK_LANES)
        self.assertFalse(cfg.local_tts)
        self.assertEqual(cfg.tts_voice, "Samantha")
        self.assertEqual(cfg.vad_pause_ms, 240)
        self.assertEqual(cfg.speculative_stt_ms, 100)
        self.assertEqual(cfg.privacy_excluded_bundles, DEFAULT_PRIVACY_EXCLUDED_BUNDLES)
        self.assertTrue(cfg.confirm_high_risk)

    def test_env_override_save_and_load(self) -> None:
        with tempfile.TemporaryDirectory(prefix="openskydive-", dir="/tmp") as tmp:
            cfg_file = Path(tmp) / "sub" / "config.json"
            prev = os.environ.get("OPENSKYDIVE_CONFIG")
            os.environ["OPENSKYDIVE_CONFIG"] = str(cfg_file)
            try:
                self.assertEqual(default_config_path(), cfg_file)
                # Non-existent file returns defaults
                loaded_default = load_config()
                self.assertEqual(loaded_default.mode, "background")

                custom = OpenSkydiveConfig(
                    mode="drive",
                    drive_enabled=True,
                    synergy_mode="speculative_race",
                    local_tts=True,
                    vad_pause_ms=240,
                )
                save_config(custom)
                self.assertTrue(cfg_file.exists())
                mode_bits = stat.S_IMODE(os.stat(cfg_file).st_mode)
                self.assertEqual(mode_bits & 0o077, 0)

                reloaded = load_config()
                self.assertEqual(reloaded.to_dict(), custom.to_dict())
                self.assertEqual(reloaded.effective_mode, "drive")
            finally:
                if prev is None:
                    os.environ.pop("OPENSKYDIVE_CONFIG", None)
                else:
                    os.environ["OPENSKYDIVE_CONFIG"] = prev

    def test_effective_mode_clamps_unenabled_drive(self) -> None:
        cfg = OpenSkydiveConfig(mode="drive", drive_enabled=False)
        self.assertEqual(cfg.effective_mode, "background")

    def test_validation_rejects_bad_values(self) -> None:
        with self.assertRaises(ValueError):
            OpenSkydiveConfig(mode="autopilot")
        with self.assertRaises(ValueError):
            OpenSkydiveConfig(synergy_mode="random")
        with self.assertRaises(ValueError):
            OpenSkydiveConfig(vad_pause_ms=0)


class GrammarTests(unittest.TestCase):
    def test_chord_canonical_modifier_ordering_and_aliases(self) -> None:
        self.assertEqual(normalize_chord("shift+command+P"), "cmd+shift+p")
        self.assertEqual(normalize_chord("fn+⇧+⌥+⌃+⌘+Return"), "cmd+ctrl+alt+shift+fn+enter")
        self.assertEqual(normalize_chord("cmd++"), "cmd+equal")
        self.assertEqual(normalize_chord("cmd+["), "cmd+leftbracket")
        self.assertEqual(normalize_chord("escape"), "esc")
        self.assertEqual(normalize_chord("F12"), "f12")
        with self.assertRaises(GrammarError):
            normalize_chord("cmd+cmd+t")
        with self.assertRaises(GrammarError):
            normalize_chord("hyper+a")

    def test_action_parsing_and_canonicalization(self) -> None:
        self.assertEqual(canonical("click 740.0 412.0 left"), "click 740 412")
        self.assertEqual(canonical("click #ax_ok right"), "click #ax_ok right")
        self.assertEqual(canonical("click -1770.50 75.0 double"), "click -1770.5 75 double")
        self.assertEqual(canonical('point #ax_send "Send"'), 'point #ax_send "Send"')
        self.assertEqual(
            canonical('highlight 1200.0 88 96.0 32 "Publish"'),
            'highlight 1200 88 96 32 "Publish"',
        )
        self.assertEqual(canonical("scroll down 400 at #ax_list"), "scroll down 400 at #ax_list")
        self.assertEqual(
            canonical('confirm "Send email" :: click #ax_send left'),
            'confirm "Send email" :: click #ax_send',
        )
        self.assertIsNone(canonical_or_none('confirm "nested" :: confirm "inner" :: click #a'))
        self.assertIsNone(canonical_or_none("scroll diagonal 100"))
        self.assertIsNone(canonical_or_none('open "   "'))

    def test_incremental_line_parser_splits_arbitrary_chunks(self) -> None:
        stream = (
            "```text\n"
            'point #ax_search "Search"\r\n'
            "bad verb here\n"
            'click 500.0 301.5\n'
            'done "finished"'
        )
        parser = IncrementalLineParser()
        collected: list[str] = []
        # Feed 3 characters at a time to force mid-token and mid-escape splits
        for idx in range(0, len(stream), 3):
            collected.extend(parser.feed(stream[idx : idx + 3]))
        collected.extend(parser.flush())

        self.assertEqual(
            collected,
            [
                'point #ax_search "Search"',
                "click 500 301.5",
                'done "finished"',
            ],
        )
        self.assertEqual(len(parser.rejected), 1)
        self.assertEqual(parser.rejected[0][0], "bad verb here")

    def test_mode_enforcement_rules(self) -> None:
        # dry_run allows everything without actuating
        d_dry = check_mode_permission("click #ax_send", mode="dry_run")
        self.assertTrue(d_dry.allowed)
        self.assertFalse(d_dry.actuate)
        self.assertTrue(d_dry.record_planned)

        # guide permits ONLY point, highlight, say, wait, done
        for ok_cmd in (
            'point #ax_send "Send"',
            'highlight 10 20 100 40 "Box"',
            'say "Click here"',
            "wait 500",
            'done "explained"',
        ):
            dec = enforce_mode(ok_cmd, mode="guide")
            self.assertTrue(dec.allowed)
            self.assertFalse(dec.actuate)

        # guide refuses click, type, press, scroll, open, and confirm-wrapped actuating commands
        for bad_cmd in (
            "click #ax_send",
            'type "hello"',
            "press cmd+t",
            "scroll down 400",
            'open "Safari"',
            'confirm "Send" :: click #ax_send',
        ):
            with self.assertRaises(ModeViolationError):
                enforce_mode(bad_cmd, mode="guide")

        # drive requires drive_enabled=True for actuating verbs
        with self.assertRaises(ModeViolationError):
            enforce_mode("click #ax_save", mode="drive", drive_enabled=False)
        d_drive = enforce_mode("click #ax_save", mode="drive", drive_enabled=True)
        self.assertTrue(d_drive.actuate)
        self.assertEqual(parse_action(d_drive.canonical_action)["verb"], "click")


if __name__ == "__main__":
    unittest.main()
