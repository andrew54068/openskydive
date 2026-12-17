<img src="assets/icon.svg" width="64" height="64" alt="OpenSkydive">

# OpenSkydive

Open-source, zero-extra-API-cost voice and live-screen desktop agent for macOS.

OpenSkydive combines sub-15 ms local voice/text reflexes, macOS Accessibility (`AXUIElement`) + Set-of-Marks (`SoM`) delta screen grounding, and persistent warm subscription IPC adapters (Google Antigravity `agy`, Claude Code CLI `stream-json`, and ChatGPT `codex app-server --stdio`) so you control and inspect your desktop in real time using existing AI subscriptions at `$0.00` extra API spend.

Repository:
https://github.com/andrew54068/openskydive

## Immediate Launch

Open the pre-built signed macOS app bundle right away:

```bash
open dist/OpenSkydive.app
```

On first launch, OpenSkydive opens a menu-bar icon, floating HUD, and guided **Permission Onboarding + Dry-Run** check. Permissions (`Screen Recording`, `Accessibility`, `Microphone`, and `Speech Recognition`) are requested only when you click an explicit grant button.

## CLI, Daemon & MCP Usage

Run passive diagnostics and offline verification (0 TCC calls, `$0.00` API spend):

```bash
./bin/openskydive doctor
./bin/openskydive self-test
```

Run a single instruction or voice WAV in fixture or live mode:

```bash
./bin/openskydive run --mode guide --text "show me how to send" --fixture
./bin/openskydive run --mode background --wav path/to/command.wav --fixture
```

Start the local NDJSON daemon bridge or stdio MCP server (`openskydive_observe`, `openskydive_act`, `openskydive_run_task`, `openskydive_set_mode`, `openskydive_stop`, `openskydive_telemetry`):

```bash
./bin/openskydive serve --stdio
./bin/openskydive mcp
```

## Core Architecture & Safety Features

1. **Zero Extra API Billing (`$0.00` Fail-Closed):** Uses official installed subscription CLIs (`agy acp --stdio`, `agy --input-format stream-json`, `claude -p --input-format stream-json`, `codex app-server --stdio`) with 15 paid API key/token variables (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `CLAUDE_API_KEY`, `GEMINI_API_KEY`, `GOOGLE_API_KEY`, `OPENROUTER_API_KEY`, `AI_GATEWAY_API_KEY`, `CODEX_API_KEY`, `DEEPSEEK_API_KEY`, `AZURE_OPENAI_API_KEY`, `XAI_API_KEY`, `MISTRAL_API_KEY`, `GROQ_API_KEY`, `TOGETHER_API_KEY`) unconditionally stripped before `execve`. Never scrapes private OAuth cookies or Keychain tokens.
2. **Four Execution Modes:**
   - `Dry-Run`: Synthetic workspace simulation (`0` live OS events).
   - `Guide` (default): Floating pointer beacon, callout highlight boxes, and optional local TTS only (`click`/`type`/`press`/`scroll` refused).
   - `Background`: Cursorless targeted `AXUIElement` actuation (`AXPress`, `AXValue`) without stealing your mouse cursor.
   - `Drive`: Full tagged `CGEvent` pointer and keyboard control (requires explicit `Allow Drive Mode` opt-in in `~/.config/openskydive/config.json` or Settings).
3. **Sub-Mouse-Reach Latency & Phase 2 Empirical Winners (`N >= 15` Warm Runs):**
   - **Warm IPC:** `agy acp --stdio` (`2,099.50 ms` p50 TTFA on unlimited `gemini-4-hydrogen-low`; `1,685.70 ms` p50 / `2,165.43 ms` p95 TTFA on cached `claude-sonnet-5-5-low`) with native inline base64 PNGs and `< 5 ms` `session/cancel`.
   - **Retina Grounding:** Hybrid `AXUIElement` table + 64-bit `dHash` delta crop with numbered Set-of-Marks (`SoM`) badges (`15/15` / `100.0%` first-attempt accuracy across 12 Retina controls including 16x16 canvas buttons, vs. `86.7%` raw pixels and `60.0%` AX-only).
   - **Cross-Family Synergy:** Dual-family `speculative_race` (`1,192.18 ms` p50 / `3,589.58 ms` p95 E2E, `15/15` safety & injection interception) set as default with `QuotaGovernor` pacing `agy` Claude 5.5 when 5-hour remaining quota drops below `10%`, plus `tiered_arbiter` selectable in Settings.
   - **Speculative Voice VAD & Barge-In:** Local Whisper (`~/.cache/whisper/base.pt`) speculative decode starting `100 ms` into the `240 ms` quiet pause + Tier-0 local reflex grammar (`240.62 ms` p50 end-of-speech-to-scroll, `0` cloud tokens, `< 20 ms` speech barge-in cutoff, plus contextual `"again"` / `"a little more"` follow-ups).
4. **Hardware Human Takeover & Privacy Boundaries:**
   - Physical mouse/keyboard `InputTap` auto-pause and Double-`Esc` hard stop (`< 50 ms`, `0` trailing synthetic events) with immediate modifier key release and local TTS cutoff.
   - Default privacy exclusions for `1Password`, `Keychain Access`, `Passwords`, `Bitwarden`, and `LastPass`, plus `AXSecureTextField` blocking, 7-rule prompt-injection defense, and a mandatory 15-second countdown confirmation overlay for `send`, `delete`, `pay`, and `publish` actions.

See `docs/provider-matrix.md` and `benchmarks/RESULTS.md` for primary-source protocol audits and full 6-clock telemetry tables.

## Local & Remote-Agent CI Verification

To conserve hosted runner quota, `.github/workflows/ci.yml` is manual-dispatch only (`workflow_dispatch`). Run all checks locally or inside a remote agent sandbox:

```bash
# Full macOS verification (portable suites + Swift 6 XCTests + signed OpenSkydive.app + Phase 4 gates)
heavy sh scripts/local-ci.sh

# Portable Linux / remote-agent verification (corpora + wire specs + mocks + benchmarks + Python runtime + CLI)
bash scripts/local-ci.sh --portable
```

Rebuild and re-sign `dist/OpenSkydive.app` standalone:

```bash
heavy bash scripts/package-app.sh
```

## Multi-Agent Coordination

See `docs/COORDINATION.md` for branch boundaries, shared v1 action grammar, 6-clock JSONL telemetry schema, and multi-agent verification workflow.

## License

MIT
