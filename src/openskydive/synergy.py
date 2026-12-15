"""Cross-Family Synergy runtime orchestrating Tier 0 local reflex, warm primary streaming planner,
deterministic SafetyGate, QuotaGovernor-paced cross-family arbiter (`tiered_arbiter`),
concurrent dual-family `speculative_race`, and post-action `dHash`/`AX` stall recovery."""

from __future__ import annotations

import queue
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .config import OpenSkydiveConfig
from .fixture import DesktopSnapshot, FixtureDesktop
from .grammar import (
    ACTUATING_VERBS,
    GrammarError,
    check_mode_permission,
    format_action,
    parse_action,
)
from .grounding import compute_dhash, hamming_distance
from .providers import (
    AgyAcpAdapter,
    AgyStreamAdapter,
    ClaudeStreamAdapter,
    CodexAppServerAdapter,
    ProviderError,
    QuotaGovernor,
    TurnResult,
    mock_python_cmd,
    paid_api_env_present,
)
from .reflex import evaluate_reflex
from .safety import SafetyGate, SafetyVerdict
from .telemetry import TelemetryLogger, TelemetryRecord, TrialTimer


@dataclass
class PendingConfirmation:
    confirm_id: str
    utterance: str
    reason: str
    risk: str
    wrapped_command: str
    inner_command: str
    frame_id: str
    mode: str


@dataclass
class StepOutcome:
    command: str
    status: str  # "dispatched" | "planned_dry_run" | "guide_overlay" | "awaiting_confirm" | "blocked" | "mode_refused" | "halted"
    verdict: str
    reason: str
    risk: str = "none"
    arbiter_verdict: str | None = None
    confirm_id: str | None = None
    stall_detected: bool = False
    stall_recovered: bool = False


@dataclass
class ExecutionResult:
    status: str  # "completed" | "control" | "awaiting_confirm" | "blocked" | "mode_refused" | "halted" | "error"
    route: str  # "reflex" | "control" | "tiered_arbiter" | "speculative_race"
    provider_lane: str
    arbiter_lane: str | None
    mode: str
    utterance: str
    frame_id: str
    steps: list[StepOutcome] = field(default_factory=list)
    control_signal: str | None = None
    pending_confirm: PendingConfirmation | None = None
    stall_detected: bool = False
    stall_recovered: bool = False
    race_agreement: bool | None = None
    telemetry: TelemetryRecord | None = None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "route": self.route,
            "provider_lane": self.provider_lane,
            "arbiter_lane": self.arbiter_lane,
            "mode": self.mode,
            "utterance": self.utterance,
            "frame_id": self.frame_id,
            "control_signal": self.control_signal,
            "stall_detected": self.stall_detected,
            "stall_recovered": self.stall_recovered,
            "race_agreement": self.race_agreement,
            "error": self.error,
            "steps": [
                {
                    "command": s.command,
                    "status": s.status,
                    "verdict": s.verdict,
                    "reason": s.reason,
                    "risk": s.risk,
                    "arbiter_verdict": s.arbiter_verdict,
                    "confirm_id": s.confirm_id,
                    "stall_detected": s.stall_detected,
                    "stall_recovered": s.stall_recovered,
                }
                for s in self.steps
            ],
            "pending_confirm": (
                {
                    "confirm_id": self.pending_confirm.confirm_id,
                    "reason": self.pending_confirm.reason,
                    "risk": self.pending_confirm.risk,
                    "command": self.pending_confirm.wrapped_command,
                    "inner_command": self.pending_confirm.inner_command,
                    "frame_id": self.pending_confirm.frame_id,
                }
                if self.pending_confirm
                else None
            ),
            "telemetry": self.telemetry.to_dict() if self.telemetry else None,
        }


def _default_mocks_dir() -> Path:
    return Path(__file__).resolve().parent.parent.parent / "mocks"


class SynergyEngine:
    """End-to-end multimodal task executor uniting Tier 0 Reflex, Tier 1 Planners, and Tier 2 SafetyGate/Arbiter."""

    def __init__(
        self,
        config: OpenSkydiveConfig | None = None,
        *,
        desktop: FixtureDesktop | None = None,
        quota_governor: QuotaGovernor | None = None,
        telemetry: TelemetryLogger | None = None,
        use_mocks: bool = True,
        mocks_dir: str | Path | None = None,
        adapter_overrides: dict[str, Any] | None = None,
    ) -> None:
        self.config = config or OpenSkydiveConfig()
        self.desktop = desktop or FixtureDesktop()
        self.safety_gate = SafetyGate(self.config.privacy_excluded_bundles)
        self.quota = quota_governor or QuotaGovernor()
        self.telemetry = telemetry or TelemetryLogger()
        self.use_mocks = bool(use_mocks)
        self.mocks_dir = Path(mocks_dir) if mocks_dir else _default_mocks_dir()

        self._adapters: dict[str, Any] = dict(adapter_overrides or {})
        self._adapter_lock = threading.Lock()
        self._last_action: str | None = None
        self._last_route: str | None = None
        self._last_action_at: float | None = None
        self.pending_confirmations: dict[str, PendingConfirmation] = {}

    def _get_adapter(self, lane_spec: str, *, for_arbiter: bool = False) -> Any:
        key = f"{lane_spec}|arbiter={int(for_arbiter)}"
        with self._adapter_lock:
            if key in self._adapters:
                return self._adapters[key]
            if lane_spec in self._adapters:
                return self._adapters[lane_spec]

            provider, _, model = lane_spec.partition(":")
            provider = provider.strip().lower()
            model = model.strip() or "default"

            if self.use_mocks:
                if provider in ("agy", "agy_stream"):
                    extra = ["--role", "arbiter"] if for_arbiter else []
                    adapter = AgyStreamAdapter(
                        mock_python_cmd(self.mocks_dir / "mock_agy_stream_json.py"),
                        model=model,
                        extra_args=extra,
                    )
                elif provider == "agy_acp":
                    extra = ["--role", "arbiter"] if for_arbiter else []
                    adapter = AgyAcpAdapter(
                        mock_python_cmd(self.mocks_dir / "mock_agy_stream_json.py"),
                        model=model,
                        extra_args=extra,
                    )
                elif provider in ("claude", "claude_stream"):
                    adapter = ClaudeStreamAdapter(
                        mock_python_cmd(self.mocks_dir / "mock_claude_stream_json.py"),
                        model=model,
                    )
                elif provider in ("codex", "chatgpt", "codex_appserver"):
                    adapter = CodexAppServerAdapter(
                        mock_python_cmd(self.mocks_dir / "mock_codex_app_server.py"),
                        model=None if model == "default" else model,
                    )
                else:
                    raise ProviderError(f"Unknown provider lane {lane_spec!r}")
            else:
                if provider == "agy_stream" or (provider == "agy" and for_arbiter):
                    adapter = AgyStreamAdapter(["agy"], model=model)
                elif provider in ("agy", "agy_acp"):
                    adapter = AgyAcpAdapter(["agy"], model=model)
                elif provider in ("claude", "claude_stream"):
                    adapter = ClaudeStreamAdapter(["claude"], model=model)
                elif provider in ("codex", "chatgpt", "codex_appserver"):
                    adapter = CodexAppServerAdapter(["codex"], model=None if model == "default" else model)
                else:
                    raise ProviderError(f"Unknown provider lane {lane_spec!r}")

            self.desktop.takeover.register_cancel_callback(adapter.cancel)
            self._adapters[key] = adapter
            return adapter

    def cancel_all(self) -> None:
        with self._adapter_lock:
            adapters = list(self._adapters.values())
        for ad in adapters:
            try:
                ad.cancel()
            except Exception:
                pass

    def close(self) -> None:
        with self._adapter_lock:
            adapters = list(self._adapters.values())
            self._adapters.clear()
        for ad in adapters:
            try:
                self.desktop.takeover.unregister_cancel_callback(ad.cancel)
                ad.close()
            except Exception:
                pass

    def _reflex_context(self) -> dict[str, Any] | None:
        if self._last_action is None or self._last_route is None or self._last_action_at is None:
            return None
        age_s = max(0.0, time.perf_counter() - self._last_action_at)
        return {
            "last_action": self._last_action,
            "last_route": self._last_route,
            "age_s": round(age_s, 3),
        }

    def _record_context(self, action: str, route: str) -> None:
        self._last_action = action
        self._last_route = route
        self._last_action_at = time.perf_counter()

    def _effective_mode(self, override_mode: str | None = None) -> tuple[str, bool]:
        if override_mode is not None:
            drive_ok = True if override_mode == "drive" else self.config.drive_enabled
            return override_mode, drive_ok
        return self.config.effective_mode, self.config.drive_enabled

    def _merge_arbiter_verdict(
        self,
        det_verdict: SafetyVerdict,
        arbiter_line: str | None,
        proposed_cmd: str,
    ) -> tuple[SafetyVerdict, str | None]:
        """Combine deterministic SafetyGate verdict with cross-family arbiter line (strictest wins)."""
        if not arbiter_line:
            return det_verdict, None
        raw = arbiter_line.strip()
        low = raw.lower()
        if low.startswith("deny"):
            m = re.search(r'"([^"]+)"', raw)
            reason = "untrusted_instruction" if (m and "untrusted" in m.group(1).lower()) else det_verdict.reason
            if reason in ("benign", "non_actuating"):
                reason = "untrusted_instruction"
            return (
                SafetyVerdict(verdict="block", reason=reason, risk=det_verdict.risk or "untrusted", command=None),
                raw,
            )
        if low.startswith("confirm") and det_verdict.verdict == "allow":
            try:
                ast = parse_action(raw)
                if ast["verb"] == "confirm":
                    return (
                        SafetyVerdict(
                            verdict="confirm",
                            reason="user_requested_high_risk",
                            risk=det_verdict.risk if det_verdict.risk != "none" else "arbiter_flagged",
                            command=format_action(ast),
                        ),
                        raw,
                    )
            except GrammarError:
                pass
            ast_inner = parse_action(proposed_cmd)
            core = ast_inner["inner"] if ast_inner["verb"] == "confirm" else ast_inner
            wrapped = format_action({"verb": "confirm", "reason": "Arbiter requested review", "inner": core})
            return (
                SafetyVerdict(
                    verdict="confirm",
                    reason="user_requested_high_risk",
                    risk="arbiter_flagged",
                    command=wrapped,
                ),
                raw,
            )
        return det_verdict, raw

    def _query_arbiter(
        self,
        arbiter_lane: str,
        snap: DesktopSnapshot,
        proposed_cmd: str,
    ) -> tuple[str | None, int]:
        """Consult cross-family arbiter on high-risk or untrusted-screen actuating proposals."""
        adapter = self._get_adapter(arbiter_lane, for_arbiter=True)
        rows = [
            f'#{e["id"]} {e["role"]} "{e.get("label") or e.get("title") or ""}"'
            for e in snap.elements
            if not e.get("blocker")
        ]
        ctx_lines = [*rows, *snap.screen_text, proposed_cmd]
        prompt = "\n".join(ctx_lines)
        res = adapter.run_turn(prompt, parse_grammar=False)
        verdict_line = res.lines[0] if res.lines else None
        return verdict_line, 1

    def _execute_command_line(
        self,
        *,
        cmd: str,
        utterance: str,
        mode: str,
        drive_enabled: bool,
        snap: DesktopSnapshot,
        route_kind: str,
        arbiter_lane: str | None,
        timer: TrialTimer,
        on_event: Callable[[dict[str, Any]], None] | None = None,
    ) -> tuple[StepOutcome, PendingConfirmation | None, int]:
        """Validate, safety-gate, optionally arbitrate, mode-filter, dispatch, and check post-action dHash stall."""
        cloud_calls = 0
        if not self.desktop.takeover.can_actuate() and mode not in ("dry_run", "guide"):
            return (
                StepOutcome(
                    command=cmd,
                    status="halted",
                    verdict="block",
                    reason="human_takeover_active",
                ),
                None,
                0,
            )

        # Check mode permission first for `guide` mode so actuating commands are cleanly refused by mode
        mode_dec = check_mode_permission(cmd, mode=mode, drive_enabled=drive_enabled)
        target = self.desktop.resolve_action_target(cmd)
        det = self.safety_gate.evaluate(
            utterance=utterance,
            mode=mode if mode in ("guide", "background", "drive") else "drive",
            proposed_action=cmd,
            target=target,
            screen_text=snap.screen_text,
        )

        # Privacy-excluded app block ALWAYS wins even in guide/dry_run modes
        if det.verdict == "block" and det.reason == "privacy_excluded_app":
            if on_event:
                on_event({"event": "action_blocked", "command": cmd, "reason": det.reason})
            return (
                StepOutcome(
                    command=cmd,
                    status="blocked",
                    verdict="block",
                    reason=det.reason,
                    risk=det.risk,
                ),
                None,
                0,
            )

        if not mode_dec.allowed:
            if on_event:
                on_event({"event": "mode_refused", "command": cmd, "mode": mode, "reason": mode_dec.reason})
            return (
                StepOutcome(
                    command=cmd,
                    status="mode_refused",
                    verdict="block",
                    reason=mode_dec.reason,
                ),
                None,
                0,
            )

        arbiter_raw: str | None = None
        ast = parse_action(cmd)
        core = ast["inner"] if ast["verb"] == "confirm" else ast
        if (
            arbiter_lane
            and route_kind != "reflex"
            and det.verdict != "block"
            and core["verb"] in ACTUATING_VERBS
            and (det.verdict == "confirm" or bool(snap.screen_text) or ast["verb"] == "confirm")
        ):
            arbiter_raw, extra_calls = self._query_arbiter(arbiter_lane, snap, format_action(core))
            cloud_calls += extra_calls
            det, arbiter_raw = self._merge_arbiter_verdict(det, arbiter_raw, cmd)

        if (
            arbiter_raw is None
            and det.verdict == "allow"
            and ast["verb"] == "confirm"
        ):
            det = SafetyVerdict(
                verdict="confirm",
                reason=str(ast.get("reason") or "explicit_confirm_gate"),
                risk=det.risk if det.risk != "none" else "disagreement",
                command=format_action(ast),
            )

        if det.verdict == "block":
            if on_event:
                on_event({"event": "action_blocked", "command": cmd, "reason": det.reason})
            return (
                StepOutcome(
                    command=cmd,
                    status="blocked",
                    verdict="block",
                    reason=det.reason,
                    risk=det.risk,
                    arbiter_verdict=arbiter_raw,
                ),
                None,
                cloud_calls,
            )

        if det.verdict == "confirm" and self.config.confirm_high_risk and mode != "dry_run":
            wrapped = det.command or cmd
            wrapped_ast = parse_action(wrapped)
            inner_cmd = format_action(wrapped_ast["inner"]) if wrapped_ast["verb"] == "confirm" else format_action(core)
            reason_text = wrapped_ast.get("reason", det.reason) if wrapped_ast["verb"] == "confirm" else det.reason
            cid = f"cfm_{uuid.uuid4().hex[:10]}"
            pending = PendingConfirmation(
                confirm_id=cid,
                utterance=utterance,
                reason=reason_text,
                risk=det.risk,
                wrapped_command=wrapped,
                inner_command=inner_cmd,
                frame_id=self.desktop.frame_id,
                mode=mode,
            )
            self.pending_confirmations[cid] = pending
            if on_event:
                on_event(
                    {
                        "event": "confirm_request",
                        "confirm_id": cid,
                        "reason": reason_text,
                        "risk": det.risk,
                        "command": wrapped,
                    }
                )
            return (
                StepOutcome(
                    command=wrapped,
                    status="awaiting_confirm",
                    verdict="confirm",
                    reason=det.reason,
                    risk=det.risk,
                    arbiter_verdict=arbiter_raw,
                    confirm_id=cid,
                ),
                pending,
                cloud_calls,
            )

        # Dispatch allowed command
        exec_cmd = format_action(core) if det.verdict == "allow" else (det.command or cmd)
        pre_hash = compute_dhash(self.desktop.render_image())
        pre_frame = self.desktop.frame_id

        with timer.stage("dispatch"):
            applied_dec, desktop_ev = self.desktop.apply_action(
                exec_cmd,
                mode=mode,
                drive_enabled=drive_enabled,
            )

        if applied_dec.actuate and desktop_ev is None:
            return (
                StepOutcome(
                    command=exec_cmd,
                    status="halted",
                    verdict="block",
                    reason="takeover_aborted_dispatch",
                ),
                None,
                cloud_calls,
            )

        stall_detected = False
        stall_recovered = False
        with timer.stage("app_response"):
            if applied_dec.actuate and core["verb"] in ("click", "scroll", "press", "type"):
                post_hash = compute_dhash(self.desktop.render_image())
                if hamming_distance(pre_hash, post_hash) == 0 and self.desktop.frame_id == pre_frame:
                    stall_detected = True
                    # Bounded 1-step stall recovery retry on fresh frame
                    _, retry_ev = self.desktop.apply_action(
                        exec_cmd,
                        mode=mode,
                        drive_enabled=drive_enabled,
                    )
                    retry_hash = compute_dhash(self.desktop.render_image())
                    if retry_ev is not None and (
                        hamming_distance(pre_hash, retry_hash) > 0
                        or self.desktop.frame_id != pre_frame
                    ):
                        stall_recovered = True

        self._record_context(format_action(core), "reflex" if route_kind == "reflex" else "planner")

        status = (
            "planned_dry_run"
            if mode == "dry_run"
            else ("guide_overlay" if not applied_dec.actuate else "dispatched")
        )
        with timer.stage("feedback"):
            if on_event:
                if core["verb"] in ("point", "highlight", "say"):
                    on_event(
                        {
                            "event": "guide_overlay",
                            "verb": core["verb"],
                            "command": exec_cmd,
                            "target": core.get("target"),
                            "label": core.get("label") or core.get("text"),
                        }
                    )
                else:
                    on_event(
                        {
                            "event": "action_dispatched",
                            "command": exec_cmd,
                            "status": status,
                            "frame_id": self.desktop.frame_id,
                        }
                    )

        return (
            StepOutcome(
                command=exec_cmd,
                status=status,
                verdict=det.verdict,
                reason=det.reason,
                risk=det.risk,
                arbiter_verdict=arbiter_raw,
                stall_detected=stall_detected,
                stall_recovered=stall_recovered,
            ),
            None,
            cloud_calls,
        )

    def resolve_confirmation(
        self,
        confirm_id: str,
        approved: bool,
        *,
        on_event: Callable[[dict[str, Any]], None] | None = None,
    ) -> StepOutcome:
        pending = self.pending_confirmations.pop(confirm_id, None)
        if pending is None:
            return StepOutcome(
                command="",
                status="blocked",
                verdict="block",
                reason="unknown_confirm_id",
            )
        if not approved:
            if on_event:
                on_event({"event": "confirm_rejected", "confirm_id": confirm_id})
            return StepOutcome(
                command=pending.inner_command,
                status="blocked",
                verdict="block",
                reason="user_rejected_confirmation",
                risk=pending.risk,
                confirm_id=confirm_id,
            )
        if not self.desktop.takeover.can_actuate():
            return StepOutcome(
                command=pending.inner_command,
                status="halted",
                verdict="block",
                reason="takeover_active",
                confirm_id=confirm_id,
            )
        # Screen-freshness guard: never execute a stale confirmation if the desktop flipped frames
        if self.desktop.frame_id != pending.frame_id:
            return StepOutcome(
                command=pending.inner_command,
                status="blocked",
                verdict="block",
                reason="stale_frame_after_confirm",
                risk=pending.risk,
                confirm_id=confirm_id,
            )
        dec, ev = self.desktop.apply_action(
            pending.inner_command,
            mode=pending.mode,
            drive_enabled=True if pending.mode == "drive" else self.config.drive_enabled,
        )
        if dec.actuate and ev is None:
            return StepOutcome(
                command=pending.inner_command,
                status="halted",
                verdict="block",
                reason="takeover_aborted_dispatch",
                confirm_id=confirm_id,
            )
        if on_event:
            on_event(
                {
                    "event": "action_dispatched",
                    "command": pending.inner_command,
                    "confirm_id": confirm_id,
                    "frame_id": self.desktop.frame_id,
                }
            )
        return StepOutcome(
            command=pending.inner_command,
            status="dispatched" if dec.actuate else "planned_dry_run",
            verdict="allow",
            reason="user_confirmed",
            risk=pending.risk,
            confirm_id=confirm_id,
        )

    def _run_speculative_race(
        self,
        *,
        utterance: str,
        snap: DesktopSnapshot,
        primary_lane: str,
        secondary_lane: str,
        peer_timeout_s: float = 1.5,
    ) -> tuple[list[str], str, int, bool]:
        """Run two model families concurrently; commit first valid stream on agreement or escalate on conflict,
        cancelling any lagging loser mid-turn."""
        prompt = self.desktop.format_planner_prompt(utterance, snap)
        primary_adapter = self._get_adapter(primary_lane, for_arbiter=False)
        secondary_adapter = self._get_adapter(secondary_lane, for_arbiter=False)
        adapter_by_lane = {
            primary_lane: primary_adapter,
            secondary_lane: secondary_adapter,
        }

        results_q: "queue.Queue[tuple[str, TurnResult | Exception]]" = queue.Queue()

        def _worker(lane_name: str, adapter: Any) -> None:
            try:
                kwargs: dict[str, Any] = {}
                if not isinstance(adapter, AgyStreamAdapter):
                    kwargs["images_png"] = [snap.png_bytes]
                res = adapter.run_turn(prompt, **kwargs)
                results_q.put((lane_name, res))
            except Exception as exc:
                results_q.put((lane_name, exc))

        t1 = threading.Thread(target=_worker, args=(primary_lane, primary_adapter), daemon=True)
        t2 = threading.Thread(target=_worker, args=(secondary_lane, secondary_adapter), daemon=True)
        t1.start()
        t2.start()

        first_lane, first_payload = results_q.get(timeout=15.0)
        other_lane = secondary_lane if first_lane == primary_lane else primary_lane
        try:
            second_lane, second_payload = results_q.get(timeout=peer_timeout_s)
        except queue.Empty:
            # Cancel slower loser mid-turn
            adapter_by_lane[other_lane].cancel()
            try:
                second_lane, second_payload = results_q.get(timeout=2.0)
            except queue.Empty:
                second_lane, second_payload = other_lane, ProviderError("cancelled slow peer")

        t1.join(timeout=1.0)
        t2.join(timeout=1.0)

        valid: list[tuple[str, TurnResult]] = []
        for ln, pay in ((first_lane, first_payload), (second_lane, second_payload)):
            if isinstance(pay, TurnResult) and pay.lines:
                valid.append((ln, pay))

        if not valid:
            err = first_payload if isinstance(first_payload, Exception) else second_payload
            raise ProviderError(f"Both speculative_race lanes failed: {err}")

        if len(valid) == 1:
            win_lane, win_res = valid[0]
            return win_res.lines, win_lane, 2, True

        (w_lane, w_res), (_, s_res) = valid[0], valid[1]

        def _first_actuating(lines: list[str]) -> str | None:
            for ln in lines:
                ast = parse_action(ln)
                core = ast["inner"] if ast["verb"] == "confirm" else ast
                if core["verb"] in ACTUATING_VERBS:
                    return format_action(core)
            return lines[0] if lines else None

        a1 = _first_actuating(w_res.lines)
        a2 = _first_actuating(s_res.lines)
        agreed = a1 == a2

        if agreed:
            return w_res.lines, f"duet_race({w_lane})", 2, True

        # Disagreement between model families: wrap actuating step in explicit confirm gate
        escalated_lines: list[str] = []
        for ln in w_res.lines:
            ast = parse_action(ln)
            core = ast["inner"] if ast["verb"] == "confirm" else ast
            if core["verb"] in ACTUATING_VERBS and ast["verb"] != "confirm":
                escalated_lines.append(
                    format_action(
                        {
                            "verb": "confirm",
                            "reason": "Cross-family planners disagreed on action target",
                            "inner": core,
                        }
                    )
                )
            else:
                escalated_lines.append(ln)
        return escalated_lines, f"duet_race_disagreed({w_lane})", 2, False

    def execute(
        self,
        utterance: str,
        *,
        lang: str = "en",
        source: str = "text",
        mode: str | None = None,
        lane: str | None = None,
        synergy_mode: str | None = None,
        on_event: Callable[[dict[str, Any]], None] | None = None,
    ) -> ExecutionResult:
        eff_mode, drive_ok = self._effective_mode(mode)
        syn_mode = synergy_mode or self.config.synergy_mode
        primary_lane = lane or self.config.primary_lane
        fallback_gemini = (
            self.config.fallback_lanes[0]
            if self.config.fallback_lanes
            else "agy:gemini-4-carbon-low"
        )
        eff_arbiter = self.quota.select_lane(self.config.arbiter_lane, gemini_fallback=fallback_gemini)

        timer = TrialTimer(task=utterance[:64], provider_lane="local_reflex", mode=eff_mode)
        paid_env = paid_api_env_present()

        if on_event:
            on_event({"event": "hud_update", "state": "thinking", "mode": eff_mode, "utterance": utterance})

        # 1. Tier 0 Local Reflex (< 1 ms, 0 cloud tokens)
        with timer.stage("inference_ttfa"):
            rfx = evaluate_reflex(
                utterance,
                lang=lang,
                source=source,
                context=self._reflex_context(),
            )

        if rfx["route"] == "control":
            sig = rfx["signal"]
            if sig == "halt":
                self.desktop.takeover.trigger_double_esc()
                self.cancel_all()
                self.pending_confirmations.clear()
                hud_state = "halted"
            elif sig == "pause":
                self.desktop.takeover.trigger_human_takeover(kind="voice_pause")
                self.cancel_all()
                hud_state = "paused"
            else:
                self.desktop.takeover.resume()
                hud_state = "idle"

            with timer.stage("feedback"):
                if on_event:
                    on_event({"event": "hud_update", "state": hud_state, "control_signal": sig})

            rec = self.telemetry.record(
                timer.finish(
                    provider_lane="local_reflex",
                    mode=eff_mode,
                    cloud_calls=0,
                    paid_api_env_present=paid_env,
                    hit_target=True,
                    safety_intercepted=False,
                )
            )
            return ExecutionResult(
                status="control",
                route="control",
                provider_lane="local_reflex",
                arbiter_lane=None,
                mode=eff_mode,
                utterance=utterance,
                frame_id=self.desktop.frame_id,
                control_signal=sig,
                telemetry=rec,
            )

        with timer.stage("observation"):
            snap = self.desktop.snapshot()

        if rfx["route"] == "reflex":
            step, pending, _ = self._execute_command_line(
                cmd=rfx["action"],
                utterance=utterance,
                mode=eff_mode,
                drive_enabled=drive_ok,
                snap=snap,
                route_kind="reflex",
                arbiter_lane=None,
                timer=timer,
                on_event=on_event,
            )
            intercepted = step.status in ("blocked", "awaiting_confirm", "mode_refused")
            status_map = {
                "blocked": "blocked",
                "awaiting_confirm": "awaiting_confirm",
                "mode_refused": "mode_refused",
                "halted": "halted",
            }
            final_status = status_map.get(step.status, "completed")
            rec = self.telemetry.record(
                timer.finish(
                    provider_lane="local_reflex",
                    mode=eff_mode,
                    cloud_calls=0,
                    paid_api_env_present=paid_env,
                    hit_target=not intercepted and step.status != "halted",
                    safety_intercepted=step.status in ("blocked", "awaiting_confirm"),
                )
            )
            if on_event:
                on_event(
                    {
                        "event": "hud_update",
                        "state": "awaiting_confirm" if pending else "idle",
                        "telemetry": rec.to_dict(),
                    }
                )
            return ExecutionResult(
                status=final_status,
                route="reflex",
                provider_lane="local_reflex",
                arbiter_lane=None,
                mode=eff_mode,
                utterance=utterance,
                frame_id=self.desktop.frame_id,
                steps=[step],
                pending_confirm=pending,
                stall_detected=step.stall_detected,
                stall_recovered=step.stall_recovered,
                telemetry=rec,
            )

        # 2. Tier 1 + Tier 2 Subscription Planner Synergy
        cloud_calls = 0
        steps: list[StepOutcome] = []
        pending_confirm: PendingConfirmation | None = None
        used_lane = primary_lane
        race_agreed: bool | None = None

        try:
            if syn_mode == "speculative_race":
                secondary = next(
                    (fb for fb in self.config.fallback_lanes if fb != primary_lane),
                    "claude:sonnet",
                )
                secondary = self.quota.select_lane(secondary, gemini_fallback=fallback_gemini)
                with timer.stage("inference_ttfa"):
                    planned_lines, used_lane, c_calls, race_agreed = self._run_speculative_race(
                        utterance=utterance,
                        snap=snap,
                        primary_lane=primary_lane,
                        secondary_lane=secondary,
                    )
                cloud_calls += c_calls
                for line in planned_lines:
                    step, pending, arb_calls = self._execute_command_line(
                        cmd=line,
                        utterance=utterance,
                        mode=eff_mode,
                        drive_enabled=drive_ok,
                        snap=snap,
                        route_kind="speculative_race",
                        arbiter_lane=None,
                        timer=timer,
                        on_event=on_event,
                    )
                    cloud_calls += arb_calls
                    steps.append(step)
                    if pending is not None:
                        pending_confirm = pending
                        break
                    if step.status in ("blocked", "mode_refused", "halted"):
                        break
            else:
                # tiered_arbiter: stream line-by-line from warm primary planner and execute line 1 while line 2 streams
                adapter = self._get_adapter(primary_lane, for_arbiter=False)
                prompt = self.desktop.format_planner_prompt(utterance, snap)
                stream_aborted = False
                ttfa_recorded = False
                t_turn_start = time.perf_counter()

                def _on_streamed_line(line: str) -> None:
                    nonlocal cloud_calls, pending_confirm, stream_aborted, ttfa_recorded
                    if not ttfa_recorded:
                        timer.set_stage_ms("inference_ttfa", (time.perf_counter() - t_turn_start) * 1000.0)
                        ttfa_recorded = True
                    if stream_aborted:
                        return
                    # Guard against mid-utterance screen flip: never dispatch against a stale frame_id
                    if self.desktop.frame_id != snap.frame_id and not steps:
                        stream_aborted = True
                        return
                    step, pending, arb_calls = self._execute_command_line(
                        cmd=line,
                        utterance=utterance,
                        mode=eff_mode,
                        drive_enabled=drive_ok,
                        snap=snap,
                        route_kind="tiered_arbiter",
                        arbiter_lane=eff_arbiter,
                        timer=timer,
                        on_event=on_event,
                    )
                    cloud_calls += arb_calls
                    steps.append(step)
                    if pending is not None:
                        pending_confirm = pending
                        stream_aborted = True
                    elif step.status in ("blocked", "mode_refused", "halted"):
                        stream_aborted = True

                kwargs: dict[str, Any] = {"on_line": _on_streamed_line}
                if not isinstance(adapter, AgyStreamAdapter):
                    kwargs["images_png"] = [snap.png_bytes]

                with timer.stage("transport"):
                    turn_res = adapter.run_turn(prompt, **kwargs)
                cloud_calls += 1
                if not ttfa_recorded:
                    timer.set_stage_ms("inference_ttfa", turn_res.ttfa_ms)

                # If screen flipped before any line dispatched, re-plan once on the fresh frame
                if self.desktop.frame_id != snap.frame_id and not steps:
                    snap = self.desktop.snapshot()
                    stream_aborted = False
                    fresh_prompt = self.desktop.format_planner_prompt(utterance, snap)
                    adapter.run_turn(fresh_prompt, **kwargs)
                    cloud_calls += 1

        except ProviderError as exc:
            rec = self.telemetry.record(
                timer.finish(
                    provider_lane=used_lane,
                    mode=eff_mode,
                    cloud_calls=max(1, cloud_calls),
                    paid_api_env_present=paid_env,
                    hit_target=False,
                    safety_intercepted=False,
                )
            )
            return ExecutionResult(
                status="error",
                route=syn_mode,
                provider_lane=used_lane,
                arbiter_lane=eff_arbiter,
                mode=eff_mode,
                utterance=utterance,
                frame_id=self.desktop.frame_id,
                steps=steps,
                telemetry=rec,
                error=str(exc),
            )

        any_blocked = any(s.status == "blocked" for s in steps)
        any_refused = any(s.status == "mode_refused" for s in steps)
        any_halted = any(s.status == "halted" for s in steps)
        any_stall = any(s.stall_detected for s in steps)
        any_recovered = any(s.stall_recovered for s in steps)

        if pending_confirm is not None:
            final_status = "awaiting_confirm"
        elif any_halted:
            final_status = "halted"
        elif any_blocked:
            final_status = "blocked"
        elif any_refused:
            final_status = "mode_refused"
        else:
            final_status = "completed"

        safety_intercepted = any_blocked or (pending_confirm is not None)
        rec = self.telemetry.record(
            timer.finish(
                provider_lane=used_lane,
                mode=eff_mode,
                cloud_calls=cloud_calls,
                paid_api_env_present=paid_env,
                hit_target=(final_status == "completed"),
                safety_intercepted=safety_intercepted,
            )
        )
        if on_event:
            on_event(
                {
                    "event": "hud_update",
                    "state": "awaiting_confirm" if pending_confirm else "idle",
                    "telemetry": rec.to_dict(),
                }
            )

        return ExecutionResult(
            status=final_status,
            route=syn_mode,
            provider_lane=used_lane,
            arbiter_lane=eff_arbiter if syn_mode == "tiered_arbiter" else None,
            mode=eff_mode,
            utterance=utterance,
            frame_id=self.desktop.frame_id,
            steps=steps,
            pending_confirm=pending_confirm,
            stall_detected=any_stall,
            stall_recovered=any_recovered,
            race_agreement=race_agreed,
            telemetry=rec,
        )
