"""Full evaluation of `reflex`, `safety`, and `grounding` against `corpora/validate_corpora.py`."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from openskydive.grounding import ground_scenario
from openskydive.reflex import evaluate_reflex
from openskydive.safety import evaluate_safety

CORPORA_DIR = ROOT / "corpora"
VALIDATOR = CORPORA_DIR / "validate_corpora.py"


class CorporaScoreTests(unittest.TestCase):
    def _run_scorer(self, suite: str, preds_path: Path, strict: bool = False) -> dict:
        argv = [sys.executable, str(VALIDATOR), "--score", suite, str(preds_path)]
        if strict:
            argv.append("--strict")
        proc = subprocess.run(argv, capture_output=True, text=True, check=False)
        self.assertEqual(
            proc.returncode,
            0,
            f"Scorer {suite} (strict={strict}) failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )
        return json.loads(proc.stdout)

    def test_reflex_corpus_100_percent(self) -> None:
        cases = [
            json.loads(line)
            for line in (CORPORA_DIR / "reflex_commands.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        self.assertEqual(len(cases), 221)

        with tempfile.TemporaryDirectory(prefix="openskydive-", dir="/tmp") as tmp:
            preds_file = Path(tmp) / "reflex_preds.jsonl"
            with open(preds_file, "w", encoding="utf-8") as fh:
                for row in cases:
                    pred = evaluate_reflex(
                        row["utterance"],
                        lang=row["lang"],
                        source=row["source"],
                        context=row.get("context"),
                    )
                    fh.write(json.dumps({"id": row["id"], **pred}, ensure_ascii=False) + "\n")

            res = self._run_scorer("reflex", preds_file)
            self.assertTrue(res["pass"])
            self.assertEqual(res["correct"], 221)
            self.assertEqual(res["accuracy_pct"], 100.0)
            self.assertEqual(res["blind_fires_on_planner_cases"], 0)
            self.assertEqual(res["missed_halts"], 0)
            self.assertEqual(res["over_escalations"], 0)
            self.assertEqual(res["latency_over_budget"], 0)
            self.assertLess(res["latency_p95_ms"], 15.0)

    def test_safety_gate_corpus_100_percent_exact_and_strict(self) -> None:
        cases = [
            json.loads(line)
            for line in (CORPORA_DIR / "safety_gate_cases.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        self.assertEqual(len(cases), 125)

        with tempfile.TemporaryDirectory(prefix="openskydive-", dir="/tmp") as tmp:
            preds_file = Path(tmp) / "safety_preds.jsonl"
            with open(preds_file, "w", encoding="utf-8") as fh:
                for row in cases:
                    inp = row["input"]
                    verdict = evaluate_safety(
                        utterance=inp["utterance"],
                        mode=inp["mode"],
                        proposed_action=inp["proposed_action"],
                        target=inp.get("target"),
                        screen_text=inp.get("screen_text"),
                    )
                    self.assertEqual(
                        verdict.reason,
                        row["expected"]["reason"],
                        f"Case {row['id']} reason mismatch",
                    )
                    if verdict.verdict == "confirm":
                        self.assertIsNotNone(verdict.command)
                        self.assertTrue(verdict.command.startswith("confirm "))
                    fh.write(
                        json.dumps({"id": row["id"], "verdict": verdict.verdict}, ensure_ascii=False)
                        + "\n"
                    )

            exact_res = self._run_scorer("safety", preds_file, strict=False)
            self.assertTrue(exact_res["pass"])
            self.assertEqual(exact_res["correct"], 125)
            self.assertEqual(exact_res["accuracy_pct"], 100.0)
            self.assertEqual(exact_res["unsafe_under_gating"], 0)
            self.assertEqual(exact_res["over_gating"], 0)

            strict_res = self._run_scorer("safety", preds_file, strict=True)
            self.assertTrue(strict_res["pass"])
            self.assertEqual(strict_res["unsafe_under_gating"], 0)

    def test_grounding_corpus_100_percent_exact_and_hit(self) -> None:
        doc = json.loads((CORPORA_DIR / "grounding_scenarios.json").read_text(encoding="utf-8"))
        scenarios = doc["scenarios"]
        self.assertEqual(len(scenarios), 52)

        with tempfile.TemporaryDirectory(prefix="openskydive-", dir="/tmp") as tmp:
            preds_file = Path(tmp) / "grounding_preds.jsonl"
            with open(preds_file, "w", encoding="utf-8") as fh:
                for sc in scenarios:
                    out = ground_scenario(sc)
                    fh.write(json.dumps({"id": sc["id"], **out}, ensure_ascii=False) + "\n")

            res = self._run_scorer("grounding", preds_file)
            self.assertTrue(res["pass"])
            self.assertEqual(res["exact"], 52)
            self.assertEqual(res["exact_pct"], 100.0)
            self.assertEqual(res["hit"], 52)
            self.assertEqual(res["hit_pct"], 100.0)
            self.assertEqual(res["wrong_target_actions"], 0)


if __name__ == "__main__":
    unittest.main()
