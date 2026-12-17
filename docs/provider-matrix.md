# OpenSkydive Primary-Source Audit & Subscription Provider Matrix

## 1. Primary-Source Teardown & Baseline Numbers

### 1.1 OpenAI Skydive
Source URL:
https://openai.com/index/meet-skydive/

- **Architecture & UX:** Streams live desktop screen frames and continuous microphone audio tokens to a frontier computer-use model inside the ChatGPT macOS desktop app. Starts executing step 1 while the user is still speaking, overlays visual annotations/drawings on screen to explain or teach workflows, and supports switching seamlessly between voice and text.
- **Safety & Human Control:** Double-`Esc` immediately halts and exits the session; physical user mouse/keyboard movement always takes priority over agent input; high-impact actions (`send`, permanent `delete`) trigger an explicit pause-and-review confirmation gate.
- **Quota & Availability Gaps:** Closed-source, macOS ChatGPT desktop app only, gated behind ChatGPT Pro / Business Premium plans (consuming ChatGPT + Codex allowance while active or listening), and locked to a single vendor model family.

### 1.2 Freefall (`walidboulanouar/freefall`)
Source URL:
https://github.com/walidboulanouar/freefall

- **Strengths:** MIT-licensed macOS 14+ native Swift menu-bar app (`ScreenCaptureKit`, `AXUIElement`, `CGEvent`, listen-only `CGEventTap` takeover, guided permission onboarding, `FixtureApp` offline test target) paired with a local brain server. Defines four execution modes (`Dry-run`, `Guide`, `Background`, `Drive`), a line-streaming command grammar (`click`, `type`, `press`, `scroll`, `point`, `highlight`, `say`, `done`), `< 1 ms` 0-token local reflex commands (including contextual `"again"` and `"a little more"` within 15 s), 6-clock JSONL telemetry (`observation`, `transport`, `inference`, `dispatch`, `app_response`, `feedback`), `freefall mcp` server mode, and a fail-closed `chatgpt:` subscription adapter wrapping `codex app-server`.
- **Gaps Addressed by OpenSkydive:**
  1. No warm subscription IPC adapter for Google Antigravity (`agy acp` / `agy stream-json`) or standalone Claude Code CLI (`claude -p --input-format stream-json`).
  2. Accessibility `#N` element indexing and raw pixel capture are separate paths rather than a unified `AXUIElement` structural table fused with `dHash`-gated Set-of-Marks (`SoM`) numbered ROI crops.
  3. Single-family planner/decider pairing rather than empirical dual-family runtime synergy (fast Gemini 4 streaming planner + cross-family Claude 5.5 safety/recovery arbiter or speculative race).

### 1.3 Opensky (`saadkamal/opensky`)
Source URL:
https://github.com/saadkamal/opensky

- **Published Baseline Latency Numbers (Apple Silicon M3 Max, December 2026):**
  - **Speculative Local Voice Scroll (`scroll-chatgpt.jsonl` / `scroll-local.jsonl`):** `266 ms` p50 (`265–269 ms` range, 10/10 accuracy) from last loud 20 ms audio block to first scrolled pixels by starting local Whisper `base` 6 quiet blocks (`120 ms`) into a 13-block (`260 ms`) VAD pause, executing locally with `0` cloud tokens. Post-pause-only Whisper measured `369 ms` (`309 ms` repeat).
  - **7-Control Pointing (`qwen3-vl-2b.jsonl` .. `qwen3-vl-8b.jsonl`):** `1,142 ms` p50 (Qwen3-VL 2B, 7/7), `1,772 ms` p50 (Qwen4 35B-A3B MLX, 7/7), `2,333 ms` p50 (Qwen3-VL 4B, 7/7). Noted an off-by-30 px Retina/Electron bounding-box scoring bug (`y = 694–729` vs `664–697`) caused by CSS-point vs device-pixel rounding.
  - **Mid-Utterance Changing-Screen Test (Blue -> Red Flip):** `1,310 ms` p50 (`913–1,577 ms`) on Gemini 4 Live; `1,160 ms` p50 (`1,126–1,350 ms`) on Gemini 3.8 Live; `4/4` fresh-color accuracy when attaching the latest frame at end-of-speech and directly to tool results.
  - **ChatGPT Subscription via `codex app-server --stdio`:** `3,470 ms` p50 end-of-speech to first action across 6 real desktop tasks.
- **Gaps Addressed by OpenSkydive:**
  1. Electron overlay + full-frame raw coordinate pointing instead of native macOS Swift HUD + `AXUIElement` `#id` structural table + `dHash` Set-of-Marks (`SoM`) delta crops.
  2. 1 fps live-video blind spot when menus open right after a frame sample; OpenSkydive captures an on-demand fresh `dHash` delta snapshot at end-of-speech and immediately after each dispatched UI mutation.

---

## 2. Subscription IPC Provider Matrix (`$0.00` Extra API Spend)

All subscription workers run with paid API key environment variables unconditionally stripped before `execve`:
`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `GEMINI_API_KEY`, `GOOGLE_API_KEY`, `OPENROUTER_API_KEY`, `AI_GATEWAY_API_KEY`, `CODEX_API_KEY`, `DEEPSEEK_API_KEY`.

| Provider Lane | Official Binary & Warm IPC Transport | Multimodal Image / Audio Framing | Built-in Tool & MCP Disablement (Fail-Closed) | Streaming Output Events | Quota Source & Auth Boundary |
|---|---|---|---|---|---|
| **Tier 0: Local Reflex + On-Device STT** | In-process grammar engine + warm local Whisper (`~/.cache/whisper/{base,small}.pt` on MPS/CPU) or `SFSpeechRecognizer` (`requiresOnDeviceRecognition = true`) | 16 kHz mono PCM sliding window (20 ms frames); speculative decode at 120 ms quiet, commit at 240–260 ms quiet | Pure deterministic parser (`0` shell/network calls); every emitted line still passes `SafetyGate` and mode filter | Immediate `\n`-terminated command line (`< 1 ms` grammar latency) | `$0.00` local hardware (`0` cloud tokens, offline capable) |
| **Google Antigravity — Warm ACP (`agy acp`, Recommended Primary)** | `agy acp --stdio --include-default-customizations=false` (persistent JSON-RPC 2.0 daemon over stdio; supports multi-session & multi-model multiplexing on one warm process) | **Native inline base64 image & audio** in `session/prompt`: `{"type":"image","mimeType":"image/png","data":"<b64>"}` and `{"type":"audio",...}` (`promptCapabilities: {image:true, audio:true}`). Zero temp files, zero tool round-trips | `--include-default-customizations=false`, `mcpServers: []` in `session/new`, `session/set_mode` -> `"plan"`, isolated `--app-data-dir` config with `{"permissions":{"deny":["*"]}}`, plus active refusal of any permission request | `session/update` notifications with `update.sessionUpdate == "agent_message_chunk"` (`content.text` delta) until `session/prompt` result (`stopReason: "end_turn"`). Instant abort via `session/cancel` | Antigravity subscription (`Gemini Models` pool for `gemini-4-{hydrogen,carbon,neon}-*`; `"Claude and GPT models"` pool for `claude-{sonnet,opus}-5-5-*`). Checked via `agy usage` |
| **Google Antigravity — Warm `stream-json` (`agy --input-format stream-json`)** | `agy --model <id> --disable-slash-commands --mode plan --settings '{"permissions":{"deny":["*"]}}' --input-format stream-json --output-format stream-json` (Note: never combine `*-low` model IDs with `--effort`; in cold one-shot mode always attach `=` as `-p="prompt"`) | **Text-only on stdin:** `{"event":"user","message":{"role":"user","content":[{"type":"text","text":"..."}]}}`. Empirical binary audit confirmed `"type":"image"` is rejected (`stream input content block type "image" is not supported (only "text")`) | `--disable-slash-commands --mode plan --settings '{"permissions":{"deny":["*"]}}'` (denies all built-in and MCP tool calls without prompting) | NDJSON `{"event":"step_update","step_update":{"step_type":"agent_response","text_delta":"..."}}` followed by `{"event":"result","result":{"status":"SUCCESS",...}}` | Same Antigravity subscription pools as `agy acp`; retains cumulative conversation prompt cache (`cache_read_tokens`) across turns |
| **Claude Code CLI — Warm `stream-json` (`claude -p`)** | `claude -p --input-format stream-json --output-format stream-json --include-partial-messages --tools "" --strict-mcp-config --setting-sources "" --disable-slash-commands --no-chrome --no-session-persistence` | **Native inline base64 image** in NDJSON stdin: `{"type":"user","message":{"role":"user","content":[{"type":"image","source":{"type":"base64","media_type":"image/png","data":"<b64>"}},{"type":"text","text":"..."}]}}` | `--tools ""` removes all built-in tools; `--strict-mcp-config` with no `--mcp-config` disables all MCP servers; `--setting-sources ""` skips user/project hooks; `--disable-slash-commands --no-chrome` disables skills/browser | NDJSON `{"type":"stream_event","event":{"type":"content_block_delta","delta":{"type":"text_delta","text":"..."}}}` followed by `{"type":"result",...}` | Claude Pro / Max / Team subscription via existing `claude auth` login. **Critical flag trap:** NEVER pass `--bare` (`--bare` disables OAuth & Keychain reads and forces paid `ANTHROPIC_API_KEY`) |
| **ChatGPT Codex CLI — Warm `app-server` (`codex app-server --stdio`)** | `codex app-server --stdio -c web_search="disabled" --disable shell_tool --disable unified_exec --disable apps --disable plugins --disable browser_use --disable computer_use ...` + `-c mcp_servers.<name>.enabled=false` | **Inline data-URL image** in `turn/start`: `input: [{"type":"image","url":"data:image/png;base64,<b64>"}, {"type":"text","text":"...","text_elements":[]}]` | Verified via `mcpServerStatus/list` (must have `0` enabled tools), `thread/start` with `ephemeral: true`, `sandbox: "read-only"`, `approvalPolicy: "never"`, and single `openskydive_commands` `dynamicTools` entry; any other `item/started` aborts turn immediately | JSON-RPC `item/tool/call` (`tool: "openskydive_commands"`, `arguments.lines`) and/or `item/agentMessage/delta`, terminated by `turn/completed`. Instant abort via `turn/interrupt` | ChatGPT Plus / Pro / Team subscription via existing `codex login` (`account/read` confirms `account.type == "chatgpt"` without reading tokens) |

---

## 3. Empirical Wire Findings & Security / ToS Guardrails

1. **Why `agy acp` Beats `agy --input-format stream-json` for Vision Planning:**
   - Direct probe of `/Users/dawson/.local/bin/agy` showed `agy --input-format stream-json` rejects `"type": "image"` blocks on stdin (`only "text"`), whereas `agy acp --stdio` natively accepts inline base64 PNG/JPEG images (`"type": "image", "mimeType": "image/png", "data": ...`) and inline audio in `session/prompt`, supports ephemeral per-turn `session/new` + `session/close` (preventing context bloat), supports `< 5 ms` mid-turn `session/cancel` without killing the warm daemon, and multiplexes `gemini-4-hydrogen-low` + `claude-sonnet-5-5-low` concurrently inside a single warm process.
   - `agy --input-format stream-json` remains useful for text-only `AXUIElement`-table planning or fast text safety classification where cumulative system-prompt `cache_read_tokens` reuse applies.
2. **`claude --bare` Subscription Trap:**
   - Primary-source inspection of `claude --help` confirmed `--bare` sets `CLAUDE_CODE_SIMPLE=1` and forces `ANTHROPIC_API_KEY` / `apiKeyHelper` while refusing OAuth and Keychain credentials. OpenSkydive therefore never passes `--bare`; it isolates `claude -p` using `--tools "" --strict-mcp-config --setting-sources "" --disable-slash-commands --no-chrome --no-session-persistence` with `ANTHROPIC_API_KEY` stripped from `env`.
3. **Executable Trust & Zero Credential Scraping:**
   - Before spawning `agy`, `claude`, or `codex`, OpenSkydive resolves absolute binary paths from trusted system/user directories (`~/.local/bin`, `/opt/homebrew/bin`, `/usr/local/bin`), verifies file and parent directory ownership (`uid in {0, getuid()}`, non-world-writable, never relative `PATH` or `cwd`), runs in an empty `0700` scratch directory (`/tmp/openskydive-workdir`), and strips all paid API key variables.
   - OpenSkydive never reads, copies, logs, or transmits Keychain items, browser cookies, `~/.claude.json`, `~/.codex/auth.json`, or Antigravity auth databases.
4. **Paced Quota Governance:**
   - Before scheduling cross-family `agy` Claude 5.5 arbiter or race turns, OpenSkydive checks cached `agy usage` output; if `"Claude and GPT models"` 5-hour remaining quota drops below `10%`, OpenSkydive automatically routes both planner and safety arbiter turns through `gemini-4-hydrogen-low` / `gemini-4-carbon-low` until the 5-hour rolling window resets.
