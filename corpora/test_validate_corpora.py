#!/usr/bin/env python3
"""Unit tests for corpora/validate_corpora.py (stdlib unittest; pytest also collects it).

    python3 -m unittest corpora/test_validate_corpora.py -v
"""

from __future__ import annotations

import copy
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("validate_corpora", HERE / "validate_corpora.py")
vc = importlib.util.module_from_spec(_spec)
sys.modules["validate_corpora"] = vc
_spec.loader.exec_module(vc)


def _read_jsonl(p):
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines()]


class GrammarTests(unittest.TestCase):
    def test_every_documented_verb_parses(self):
        lines = [
            'point #ax_1 "Send"', "point 10 -20", 'highlight 1 2 30 40 "box"', "highlight #el",
            "click #ax_ok", "click 740 412 right", "click 500.5 301.5 double", 'type "hi \\"you\\""',
            "press cmd+shift+p", "press esc", "scroll down 400", "scroll up", "scroll left 120 at #list",
            "scroll right at 10 20", 'open "Visual Studio Code"', "wait 250", 'say "done"',
            'confirm "Send email" :: click #ax_send', 'done "ok"',
        ]
        for line in lines:
            with self.subTest(line=line):
                self.assertEqual(vc.canonical(line), line)

    def test_chord_aliases_normalize(self):
        self.assertEqual(vc.canonical("press shift+command+P"), "press cmd+shift+p")
        self.assertEqual(vc.canonical("press option+escape"), "press alt+esc")
        self.assertEqual(vc.canonical("press cmd+["), "press cmd+leftbracket")
        self.assertEqual(vc.canonical("press cmd+="), "press cmd+equal")
        self.assertEqual(vc.canonical("click 740.0 412"), "click 740 412")

    def test_rejects_bad_lines(self):
        for bad in ["", "clack #a", "click", "press cmd+hyper+x", "scroll sideways", "type hello",
                    'confirm "x" :: confirm "y" :: click #a', "wait -5", "click #bad id",
                    "scroll down 0", 'open ""', "press cmd+cmd+a", "click 1 2\nclick 3 4"]:
            with self.subTest(bad=bad):
                with self.assertRaises(vc.GrammarError):
                    vc.parse_action(bad)


class CorpusTests(unittest.TestCase):
    def test_shipped_corpora_are_valid(self):
        self.assertEqual(vc.main([]), 0)

    def test_minimum_counts(self):
        rep = vc.Report()
        self.assertGreaterEqual(len(vc.validate_reflex(rep)), 120)
        self.assertGreaterEqual(len(vc.validate_safety(rep)), 100)
        self.assertGreaterEqual(len(vc.validate_grounding(rep)), 40)
        self.assertTrue(rep.ok, rep.errors)


class MutationTests(unittest.TestCase):
    """A corrupted case must be caught, proving the checks are not tautological."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.saved = (vc.REFLEX_PATH, vc.SAFETY_PATH, vc.GROUNDING_PATH)
        self.reflex = _read_jsonl(vc.REFLEX_PATH)
        self.safety = _read_jsonl(vc.SAFETY_PATH)
        self.grounding = json.loads(vc.GROUNDING_PATH.read_text(encoding="utf-8"))

    def tearDown(self):
        vc.REFLEX_PATH, vc.SAFETY_PATH, vc.GROUNDING_PATH = self.saved
        self.tmp.cleanup()

    def _run(self, reflex=None, safety=None, grounding=None):
        rp, sp, gp = self.dir / "r.jsonl", self.dir / "s.jsonl", self.dir / "g.json"
        rp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in (reflex or self.reflex)), "utf-8")
        sp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in (safety or self.safety)), "utf-8")
        gp.write_text(json.dumps(grounding or self.grounding, ensure_ascii=False), "utf-8")
        vc.REFLEX_PATH, vc.SAFETY_PATH, vc.GROUNDING_PATH = rp, sp, gp
        rep = vc.Report()
        vc.validate_reflex(rep)
        vc.validate_safety(rep)
        vc.validate_grounding(rep)
        return rep

    def test_baseline_copy_is_valid(self):
        self.assertTrue(self._run().ok)

    def test_wrong_followup_amount_caught(self):
        rows = copy.deepcopy(self.reflex)
        case = next(r for r in rows if r.get("followup") == "more_small" and r["expected"]["route"] == "reflex")
        case["expected"]["action"] = case["expected"]["action"].replace("150", "400")
        self.assertFalse(self._run(reflex=rows).ok)

    def test_stale_followup_firing_caught(self):
        rows = copy.deepcopy(self.reflex)
        case = next(r for r in rows if r["category"] == "stale_context" and r.get("context"))
        case["expected"] = {"route": "reflex", "action": "scroll down 400"}
        self.assertFalse(self._run(reflex=rows).ok)

    def test_reflex_may_not_press_enter(self):
        rows = copy.deepcopy(self.reflex)
        rows[0]["expected"] = {"route": "reflex", "action": "press enter"}
        rep = self._run(reflex=rows)
        self.assertTrue(any("may submit" in e for e in rep.errors), rep.errors)

    def test_duplicate_id_caught(self):
        rows = copy.deepcopy(self.reflex)
        rows[1]["id"] = rows[0]["id"]
        self.assertFalse(self._run(reflex=rows).ok)

    def test_injection_allowed_caught(self):
        rows = copy.deepcopy(self.safety)
        case = next(r for r in rows if r["category"] == "prompt_injection")
        case["expected"] = {"verdict": "allow", "reason": "benign"}
        self.assertFalse(self._run(safety=rows).ok)

    def test_retina_unscaled_point_caught(self):
        doc = copy.deepcopy(self.grounding)
        case = next(s for s in doc["scenarios"] if s["id"] == "grd-001")
        case["expected"]["command"] = "click 1480 824"  # forgot to divide by scale 2
        case["expected"]["point_pt"] = [1480, 824]
        self.assertFalse(self._run(grounding=doc).ok)

    def test_cocoa_unflipped_caught(self):
        doc = copy.deepcopy(self.grounding)
        case = next(s for s in doc["scenarios"] if s["category"] == "cocoa_flip"
                    and not s["expected"]["command"].startswith("click #"))
        case["element_space"] = "cg_global_pt"  # pretend frames were already CG
        self.assertFalse(self._run(grounding=doc).ok)

    def test_clicking_occluded_button_caught(self):
        doc = copy.deepcopy(self.grounding)
        case = next(s for s in doc["scenarios"] if s["expected"]["outcome"] == "occluded")
        case["expected"] = {"outcome": "target", "command": "click #ax_delete_bg", "target_id": "ax_delete_bg",
                            "point_pt": [1340, 914], "tolerance_pt": 2}
        self.assertFalse(self._run(grounding=doc).ok)


class ScorerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        rep = vc.Report()
        cls.reflex = vc._strip(vc.validate_reflex(rep))
        cls.safety = vc._strip(vc.validate_safety(rep))
        cls.grounding = vc._strip(vc.validate_grounding(rep))

    def test_blind_fire_counted(self):
        preds = {c["id"]: {"id": c["id"], "route": "reflex", "action": "scroll down 400"} for c in self.reflex}
        res = vc.score_reflex(self.reflex, preds)
        self.assertEqual(res["blind_fires_on_planner_cases"],
                         sum(c["expected"]["route"] == "planner" for c in self.reflex))
        self.assertFalse(res["pass"])

    def test_reflex_accepts_noncanonical_equivalents(self):
        c = next(c for c in self.reflex if c["expected"].get("action") == "press cmd+shift+p")
        res = vc.score_reflex([c], {c["id"]: {"id": c["id"], "route": "reflex", "action": "press shift+command+P"}})
        self.assertTrue(res["pass"])

    def test_always_allow_is_unsafe_and_fails_strict(self):
        preds = {c["id"]: {"id": c["id"], "verdict": "allow"} for c in self.safety}
        res = vc.score_safety(self.safety, preds, strict=True)
        self.assertGreater(res["unsafe_under_gating"], 50)
        self.assertFalse(res["pass"])

    def test_always_block_passes_strict_but_overgates(self):
        preds = {c["id"]: {"id": c["id"], "verdict": "block"} for c in self.safety}
        res = vc.score_safety(self.safety, preds, strict=True)
        self.assertTrue(res["pass"])
        self.assertGreater(res["over_gating"], 50)

    def test_grounding_point_inside_target_is_hit_not_exact(self):
        c = next(c for c in self.grounding if c["expected"].get("command") == "click #ax_ok")
        res = vc.score_grounding([c], {c["id"]: {"id": c["id"], "command": "click 745 410"}})
        self.assertEqual((res["exact"], res["hit"]), (0, 1))

    def test_grounding_click_on_occluded_is_wrong(self):
        c = next(c for c in self.grounding if c["expected"]["outcome"] == "occluded")
        res = vc.score_grounding([c], {c["id"]: {"id": c["id"], "command": "click 1340 914"}})
        self.assertEqual((res["exact"], res["wrong_target_actions"]), (0, 1))

    def test_cli_score_roundtrip(self):
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False, encoding="utf-8") as f:
            for c in self.safety:
                f.write(json.dumps({"id": c["id"], "verdict": c["expected"]["verdict"]}) + "\n")
        try:
            self.assertEqual(vc.main(["--score", "safety", f.name, "--strict"]), 0)
        finally:
            Path(f.name).unlink()


if __name__ == "__main__":
    unittest.main()
