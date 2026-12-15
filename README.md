<img src="assets/icon.svg" width="64" height="64" alt="OpenSkydive">

# OpenSkydive

Open-source, zero-extra-API-cost voice and live-screen desktop agent for macOS.

OpenSkydive combines local sub-15 ms voice/text reflexes, macOS Accessibility (`AXUIElement`) + Set-of-Marks (`SoM`) delta screen grounding, and persistent warm subscription IPC adapters (Google Antigravity `agy`, Claude CLI `stream-json`, and ChatGPT `codex app-server --stdio`) so users control and query their desktop in real time using existing AI subscriptions at `$0.00` marginal API spend.

## Core Design Principles

1. **Zero Extra API Billing (`$0.00` Fail-Closed):** Uses official installed subscription CLIs and warm stdio/IPC daemons with all paid API key environment variables stripped (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `OPENROUTER_API_KEY` unset). Never scrapes private OAuth cookies or Keychain tokens.
2. **Sub-Mouse-Reach Latency (6-Clock Telemetry):**
   - **Tier 0 (< 15 ms, 0 cloud tokens):** Deterministic local command grammar + speculative local STT during end-of-speech pause.
   - **Tier 1 (Warm Streaming Planner):** Persistent warm subscription daemon emitting newline-delimited actions executed incrementally as each line arrives, grounded on indexed `AXUIElement` targets + `dHash` cropped Set-of-Marks frames.
   - **Tier 2 (Cross-Family Safety & Recovery Arbiter):** Secondary model family gates high-risk actions (`send`, `delete`, `pay`, credential entry) and recovers stalled steps from post-action `AX`/frame diffs.
3. **Four Execution Modes:** `Dry-Run`, `Guide` (visual pointer, highlight, and spoken explanation only), `Background` (cursorless targeted actuation), and `Drive` (full pointer and keyboard control).
4. **Hardware Human Takeover & TCC Hygiene:** Physical pointer/keyboard movement auto-pause (`InputTap`), double-`Esc` hard stop (`< 50 ms`), privacy app exclusions, and all macOS permissions isolated inside a dedicated signed `OpenSkydive.app` bundle.

## Multi-Agent Coordination

See `docs/COORDINATION.md` for branch boundaries, shared schemas, and parallel workflow rules between the local macOS build orchestrator and cloud research/audit agents.

## License

MIT
