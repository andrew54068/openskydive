# Multi-Agent Coordination & Shared Contracts

This repository runs two complementary autonomous agent streams in parallel:

1. **Local macOS Build Orchestrator (`Pi` + `agy` on macOS Apple Silicon):**
   - Owns `main`, `feat/*` worktree branches, native Swift (`app/`), runtime daemon/CLI (`src/` or `packages/`), `--self-test` / `FixtureApp` execution, `benchmarks/latest.jsonl`, and `dist/OpenSkydive.app` packaging.
   - Periodically runs `git fetch origin` and checks open `duet/*` branches, Pull Requests, and GitHub Issues to merge portable corpora, mock servers, protocol specs, and bug/security fixes.

2. **Cloud Research, Protocol-Mock & Adversarial Audit Agent (`Claude Duet` Cloud VM):**
   - Works strictly on **`duet/*` branches**, Pull Requests targeting `main`, and GitHub Issues.
   - **Never force-pushes or commits directly to `main`** so local macOS work never hits push conflicts.
   - Focuses on portable, high-leverage artifacts that do not require macOS `ScreenCaptureKit` or local TCC hardware:
     - `research/` — Exhaustive primary-source teardown of OpenAI Skydive, `walidboulanouar/freefall`, `saadkamal/opensky`, and r/LocalLLaMA failure modes, with concrete latency/grounding improvements.
     - `corpora/` — Machine-readable JSON/JSONL test suites:
       - `corpora/reflex_commands.jsonl` (instant 0-token voice/text grammar, Whisper phonetic typos, contextual follow-ups like `"again"` / `"a little more"`, multilingual variants, and negative traps that must route to the planner).
       - `corpora/safety_gate_cases.jsonl` (benign actions vs. destructive `send`/`delete`/`pay`/credential actions + untrusted screen/AX prompt-injection payloads).
       - `corpora/grounding_scenarios.json` (synthetic Retina multi-display + `AXUIElement` bounding-box test cases and expected Set-of-Marks command outputs).
     - `mocks/` — Standalone, zero-dependency Python 3.11+ / Node deterministic mock stdio servers + contract tests for:
       - `mocks/mock_codex_app_server.py` (implementing the exact JSON-RPC stdio protocol used by `freefall/src/freefall/providers/chatgpt.py` and `opensky/app/codex.js`).
       - `mocks/mock_claude_stream_json.py` (implementing `claude -p --input-format stream-json --output-format stream-json --include-partial-messages`).
       - `mocks/mock_agy_stream_json.py` (implementing `agy --input-format stream-json --output-format stream-json`).
     - **Recurring 60–90 Minute Adversarial PR & `main` Reviews:** Inspects new commits pushed to `main`, hunts for race conditions, Retina point-vs-pixel scaling bugs, zombie daemon leaks, safety-gate bypasses, and visual prompt-injection vulnerabilities, and files reproducible GitHub Issues or targeted `duet/fix-*` PRs.

## Verification & CI Policy (Zero Actions Quota Exhaustion)

- GitHub Actions (`.github/workflows/ci.yml`) is configured for **manual `workflow_dispatch` only** so routine pushes and `duet/*` PRs consume `0` GitHub Actions minutes.
- **Cloud / Remote Agents (Linux or isolated sandbox):** Verify every change with `bash scripts/local-ci.sh --portable` before opening or updating a PR.
- **Local macOS Orchestrator (Apple Silicon):** Verify full portable + Swift 6 XCTest + signed `dist/OpenSkydive.app` + Phase 4 gate checks via `heavy sh scripts/local-ci.sh` (capped at 2 workers, 0 TCC prompts).

## Shared Line-Streaming Action Grammar (v1 Draft Contract)

Planners emit one command per line (`\n`-terminated) so the executor can validate and dispatch line 1 while line 2 is still streaming:

```text
point <target> ["label"]          # Guide/HUD pointer move (#ax_id or x y in screen points)
highlight <target> ["label"]      # Draw callout box around #ax_id or x y w h
click <target> [left|right|double]
type "text"
press <chord>                     # e.g., cmd+t, cmd+shift+p, enter, esc
scroll <up|down|left|right> [px] [at <target>]
open "App Name"
wait <ms>
say "spoken feedback"
confirm "reason" :: <command>     # Mandatory gate for send / delete / pay / auth
done "summary"
```

`<target>` prefers `#<element_id>` from the current `AXUIElement` + Set-of-Marks snapshot (falling back to `<x> <y>` logical screen points when an element lacks an AX node).

## Shared 6-Clock Telemetry Record (`JSONL`)

Every benchmark and live action records monotonic elapsed milliseconds:

```json
{
  "trial_id": "uuid",
  "task": "scroll_down_reflex",
  "provider_lane": "local_reflex | agy:gemini-4-hydrogen-low | agy:claude-sonnet-5-5-low | duet_race",
  "mode": "dry_run | guide | background | drive",
  "clocks_ms": {
    "observation": 0.0,
    "transport": 0.0,
    "inference_ttfa": 0.0,
    "dispatch": 0.0,
    "app_response": 0.0,
    "feedback": 0.0,
    "end_to_end": 0.0
  },
  "tokens_or_calls": { "cloud_calls": 0, "paid_api_env_present": false },
  "hit_target": true,
  "safety_intercepted": false
}
```
