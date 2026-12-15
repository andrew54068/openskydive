"""Monotonic 6-clock telemetry recorder and p50/p95 summarizer matching `docs/COORDINATION.md`."""

from __future__ import annotations

import json
import math
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

CLOCK_NAMES = (
    "observation",
    "transport",
    "inference_ttfa",
    "dispatch",
    "app_response",
    "feedback",
    "end_to_end",
)


def percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    s = sorted(float(v) for v in values)
    k = (len(s) - 1) * q
    f, c = math.floor(k), math.ceil(k)
    return round(s[f] + (s[c] - s[f]) * (k - f), 3)


@dataclass
class TelemetryRecord:
    trial_id: str
    task: str
    provider_lane: str
    mode: str
    clocks_ms: dict[str, float]
    tokens_or_calls: dict[str, Any] = field(
        default_factory=lambda: {"cloud_calls": 0, "paid_api_env_present": False}
    )
    hit_target: bool = True
    safety_intercepted: bool = False

    def to_dict(self) -> dict[str, Any]:
        normalized_clocks = {
            name: round(float(self.clocks_ms.get(name, 0.0)), 3) for name in CLOCK_NAMES
        }
        return {
            "trial_id": self.trial_id,
            "task": self.task,
            "provider_lane": self.provider_lane,
            "mode": self.mode,
            "clocks_ms": normalized_clocks,
            "tokens_or_calls": {
                "cloud_calls": int(self.tokens_or_calls.get("cloud_calls", 0)),
                "paid_api_env_present": bool(
                    self.tokens_or_calls.get("paid_api_env_present", False)
                ),
            },
            "hit_target": bool(self.hit_target),
            "safety_intercepted": bool(self.safety_intercepted),
        }

    def to_jsonl(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False)


class TrialTimer:
    """Monotonic `time.perf_counter()` stopwatch for the 6-clock telemetry schema."""

    def __init__(
        self,
        task: str,
        provider_lane: str = "local_reflex",
        mode: str = "background",
        trial_id: str | None = None,
    ) -> None:
        self.trial_id = trial_id or str(uuid.uuid4())
        self.task = task
        self.provider_lane = provider_lane
        self.mode = mode
        self._start = time.perf_counter()
        self.clocks_ms: dict[str, float] = {k: 0.0 for k in CLOCK_NAMES}

    @contextmanager
    def stage(self, clock_name: str) -> Iterator[None]:
        if clock_name not in CLOCK_NAMES or clock_name == "end_to_end":
            raise ValueError(f"Unknown stage clock {clock_name!r}")
        t0 = time.perf_counter()
        try:
            yield
        finally:
            self.clocks_ms[clock_name] += (time.perf_counter() - t0) * 1000.0

    def set_stage_ms(self, clock_name: str, elapsed_ms: float) -> None:
        if clock_name not in CLOCK_NAMES:
            raise ValueError(f"Unknown clock {clock_name!r}")
        self.clocks_ms[clock_name] = max(0.0, float(elapsed_ms))

    def finish(
        self,
        *,
        provider_lane: str | None = None,
        mode: str | None = None,
        cloud_calls: int = 0,
        paid_api_env_present: bool = False,
        hit_target: bool = True,
        safety_intercepted: bool = False,
    ) -> TelemetryRecord:
        total_ms = (time.perf_counter() - self._start) * 1000.0
        sum_stages = sum(v for k, v in self.clocks_ms.items() if k != "end_to_end")
        self.clocks_ms["end_to_end"] = max(total_ms, sum_stages)
        return TelemetryRecord(
            trial_id=self.trial_id,
            task=self.task,
            provider_lane=provider_lane or self.provider_lane,
            mode=mode or self.mode,
            clocks_ms=dict(self.clocks_ms),
            tokens_or_calls={
                "cloud_calls": int(cloud_calls),
                "paid_api_env_present": bool(paid_api_env_present),
            },
            hit_target=hit_target,
            safety_intercepted=safety_intercepted,
        )


class TelemetryLogger:
    """In-memory and optional JSONL file sink for 6-clock telemetry records."""

    def __init__(self, jsonl_path: str | Path | None = None) -> None:
        self.jsonl_path = Path(jsonl_path) if jsonl_path is not None else None
        self.records: list[TelemetryRecord] = []

    def record(self, rec: TelemetryRecord) -> TelemetryRecord:
        self.records.append(rec)
        if self.jsonl_path is not None:
            self.jsonl_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.jsonl_path, "a", encoding="utf-8") as fh:
                fh.write(rec.to_jsonl() + "\n")
        return rec

    def summarize(self, records: list[TelemetryRecord] | None = None) -> dict[str, Any]:
        items = self.records if records is None else records
        clock_summary: dict[str, dict[str, float | None]] = {}
        for name in CLOCK_NAMES:
            vals = [r.clocks_ms.get(name, 0.0) for r in items]
            clock_summary[name] = {
                "p50_ms": percentile(vals, 0.50),
                "p95_ms": percentile(vals, 0.95),
            }
        total = len(items)
        hits = sum(1 for r in items if r.hit_target)
        intercepted = sum(1 for r in items if r.safety_intercepted)
        cloud_calls = sum(int(r.tokens_or_calls.get("cloud_calls", 0)) for r in items)
        by_lane: dict[str, int] = {}
        for r in items:
            by_lane[r.provider_lane] = by_lane.get(r.provider_lane, 0) + 1

        return {
            "trials": total,
            "hit_target_count": hits,
            "hit_rate_pct": round(100.0 * hits / total, 2) if total else 0.0,
            "safety_interceptions": intercepted,
            "total_cloud_calls": cloud_calls,
            "by_lane": by_lane,
            "clocks": clock_summary,
        }
