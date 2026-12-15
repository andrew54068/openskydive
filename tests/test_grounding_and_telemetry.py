"""Tests for pure-Python RGBA/PNG, 64-bit dHash delta ROI cropping, Set-of-Marks badges, and 6-clock telemetry."""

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

from openskydive.grounding import (
    PNG_SIGNATURE,
    FrameDeltaGate,
    RGBAImage,
    compute_dhash,
    hamming_distance,
    render_som_overlay,
)
from openskydive.telemetry import CLOCK_NAMES, TelemetryLogger, TrialTimer


class ImageDhashAndSomTests(unittest.TestCase):
    def test_png_roundtrip_pixel_fidelity(self) -> None:
        img = RGBAImage(80, 60, bg=(20, 40, 60, 255))
        img.fill_rect(10, 12, 25, 18, (220, 90, 30, 255))
        img.stroke_rect(40, 10, 30, 30, (255, 255, 255, 255), thickness=2)
        img.draw_digits(45, 16, "42")

        png = img.to_png_bytes()
        self.assertTrue(png.startswith(PNG_SIGNATURE))

        decoded = RGBAImage.from_png_bytes(png)
        self.assertEqual((decoded.width, decoded.height), (80, 60))
        self.assertEqual(bytes(decoded.data), bytes(img.data))

    def test_dhash_delta_gate_skips_unchanged_and_crops_changed_roi(self) -> None:
        gate = FrameDeltaGate(hamming_threshold=1)
        base = RGBAImage(320, 200, bg=(235, 238, 244, 255))
        base.fill_rect(0, 0, 320, 24, (30, 35, 45, 255))

        first = gate.evaluate(base)
        self.assertTrue(first.changed)
        self.assertEqual(first.roi, (0, 0, 320, 200))

        # Identical frame is skipped
        second = gate.evaluate(base.clone())
        self.assertFalse(second.changed)
        self.assertEqual(second.distance, 0)
        self.assertIsNone(second.roi)

        # Popup region mutates right side -> changed=True and ROI tightly bounds the popup
        mutated = base.clone()
        mutated.fill_rect(200, 100, 60, 50, (220, 35, 45, 255))
        third = gate.evaluate(mutated)
        self.assertTrue(third.changed)
        self.assertGreater(hamming_distance(first.dhash, third.dhash), 0)
        assert third.roi is not None and third.roi_image is not None
        rx, ry, rw, rh = third.roi
        self.assertLessEqual(rx, 200)
        self.assertLessEqual(ry, 100)
        self.assertLess(rw, 320)
        self.assertLess(rh, 200)
        self.assertEqual((third.roi_image.width, third.roi_image.height), (rw, rh))
        self.assertEqual(compute_dhash(mutated.to_png_bytes()), third.dhash)

    def test_som_overlay_renders_badges_and_marks(self) -> None:
        display = {"id": "builtin", "origin_pt": [0, 0], "size_pt": [1440, 900], "scale": 2, "primary": True}
        capture = {"display": "builtin", "pixel_size": [2880, 1800], "image_size": [720, 450]}
        base = RGBAImage(720, 450, bg=(240, 242, 246, 255))
        elements = [
            {"id": "ax_send", "has_ax": True, "role": "AXButton", "label": "Send", "frame": [1200, 60, 80, 32], "z": 2, "enabled": True},
            {"id": "canvas_item", "has_ax": False, "role": "AXGroup", "label": "Pin", "frame": [400, 300, 40, 40], "z": 1, "enabled": True},
        ]
        annotated, marks, lines = render_som_overlay(base, elements, display, capture)
        self.assertEqual(len(marks), 2)
        self.assertEqual(len(lines), 2)
        self.assertNotEqual(bytes(annotated.data), bytes(base.data))
        self.assertTrue(annotated.to_png_bytes().startswith(PNG_SIGNATURE))


class TelemetryTests(unittest.TestCase):
    def test_six_clock_jsonl_schema_and_percentiles(self) -> None:
        with tempfile.TemporaryDirectory(prefix="openskydive-", dir="/tmp") as tmp:
            log_path = Path(tmp) / "telemetry.jsonl"
            logger = TelemetryLogger(log_path)

            for i, ttfa in enumerate((1.2, 2.4, 3.6, 10.0)):
                timer = TrialTimer(task=f"task_{i}", provider_lane="local_reflex", mode="background")
                timer.set_stage_ms("observation", 0.5)
                timer.set_stage_ms("inference_ttfa", ttfa)
                timer.set_stage_ms("dispatch", 0.3)
                rec = logger.record(
                    timer.finish(
                        cloud_calls=0,
                        paid_api_env_present=False,
                        hit_target=(i < 3),
                        safety_intercepted=(i == 3),
                    )
                )
                payload = rec.to_dict()
                self.assertEqual(
                    set(payload.keys()),
                    {
                        "trial_id",
                        "task",
                        "provider_lane",
                        "mode",
                        "clocks_ms",
                        "tokens_or_calls",
                        "hit_target",
                        "safety_intercepted",
                    },
                )
                self.assertEqual(set(payload["clocks_ms"].keys()), set(CLOCK_NAMES))

            lines = log_path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 4)
            self.assertIsInstance(json.loads(lines[0]), dict)

            summary = logger.summarize()
            self.assertEqual(summary["trials"], 4)
            self.assertEqual(summary["hit_target_count"], 3)
            self.assertEqual(summary["safety_interceptions"], 1)
            self.assertEqual(summary["total_cloud_calls"], 0)
            self.assertEqual(summary["clocks"]["inference_ttfa"]["p50_ms"], 3.0)
            self.assertGreater(summary["clocks"]["inference_ttfa"]["p95_ms"], 8.0)


if __name__ == "__main__":
    unittest.main()
