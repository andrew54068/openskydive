# Wire protocols for the three subscription lanes

Status: research draft for `main` (Wave 1), 2026-12-15. This is the contract the `mocks/` servers implement and
the Swift/runtime adapters target. Every JSON example in this file is parsed by
`research/check_json_examples.py` (fenced `json` = one value, fenced `jsonl` = one value per line).

Lanes:

1. `codex app-server` over stdio (ChatGPT plan), §1.
2. `claude -p --input-format stream-json --output-format stream-json --include-partial-messages` (Claude plan), §2.
3. `agy` (Google Antigravity CLI): `--input-format stream-json --output-format stream-json` and `agy acp`, §3.

`docs/provider-matrix.md` on `main` (added in parallel by the local Mac agent) records flags probed against the real
binaries on the Mac. Where it and this file overlap they agree; where it adds probed facts this file cites it as `PM`.

Then: environment lockdown for all lanes (§4), the line-assembly contract that turns each lane's text stream into
OpenSkydive action lines (§5), the shared supervisor state machine (§6), and what is not confirmed (§7).

Source key:

- `FF` = `walidboulanouar/freefall@2f7aa07` `src/freefall/providers/chatgpt.py` (and its tests).
- `OS` = `saadkamal/opensky@c7f018d` `app/codex.js`.
- `CX` = `openai/codex@main` (`codex-rs/app-server-protocol/src/protocol/common.rs`, `codex-rs/cli/src/main.rs`),
  fetched 2026-12-15.
- `CC` = Claude Code docs (code.claude.com/docs/en/headless, cli-reference, authentication, env-vars,
  agent-sdk/streaming-vs-single-mode) and the shipped types in `@anthropic-ai/claude-agent-sdk@0.3.347` `sdk.d.ts`.
- `AG` = antigravity.google/docs/cli/headless, /cli/reference, /cli/acp (read through the fetch tool, page copies
  dated 2026-12-14; quoted fragments are verbatim, field lists are from the tool's rendering).
- `ACP` = agentclientprotocol.com/protocol/* (same caveat as `AG`).

`(inferred)` = not confirmed from source or docs. `(unconfirmed)` = documented only in a summarized rendering; verify
on the Mac with `--help` before relying on it.

---------------------------------------------------------------------------------------------------------------------

## 1. `codex app-server` (stdio)

### 1.1 Launch

Transport: stdio is the default (`CX cli/src/main.rs:592-603`: `--listen` default `stdio://`; `--stdio` is
"equivalent to `--listen stdio://`"). `OS:56-57` passes `--stdio`; `FF:358` omits it. Both work.

Recommended argv (union of FF's fail-closed lockdown and OS's explicit provider pin):

```text
codex app-server --stdio
  --disable <feature> ...           # for every name below that `codex features list` reports (FF:89-112,344-358)
  -c web_search="disabled"          # FF:358, OS:60-61
  -c model_provider="openai"        # OS:58-59, pins ChatGPT auth path instead of a custom provider
  -c mcp_servers.<name>.enabled=false   # for EVERY name from `codex mcp list --json` (FF:322-366)
```

Feature names FF disables when present (`FF:89-112`): `shell_tool unified_exec apps plugins browser_use
browser_use_external computer_use in_app_browser image_generation view_image multi_agent multi_agent_v2 memories
hooks goals sleep_tool tool_suggest web_search_request web_search_cached standalone_web_search
skill_mcp_dependency_install request_permissions_tool`. An unknown `--disable` name makes Codex refuse to start, so
filter by `codex features list` first (`FF:87-88,312-316`). Refuse to run if `shell_tool` cannot be disabled
(`FF:114,349-354`). OS uses `-c features.shell_tool=false -c features.apps=false` instead (`OS:62-65`) and does not
disable MCP servers.

Process: `cwd` = an empty private directory (FF: `~/.freefall/chatgpt-workdir`, mode 0700, `FF:733-734`; OS:
`os.tmpdir()`, `OS:69`). stdin/stdout piped; stderr drained into a ring buffer for error messages (`FF:449-470`;
OS ignores stderr, `OS:71`). Raise the line limit: FF uses a 32 MiB `StreamReader` limit because tool results with
images are large (`FF:458`).

### 1.2 Framing

- One JSON object per line, UTF-8, `\n`-terminated, compact separators (`FF:476`, `OS:107`).
- JSON-RPC 2.0 shapes **without** the `"jsonrpc"` member: neither client sends it and the server's own examples omit it
  (`CX common.rs:3032` test fixture `{"method":"initialize","id":42,"params":{...}}`).
- Four kinds of line (`FF:546-561`, `OS:94-103`):
  - client request `{"method","id","params"}` → server response `{"id","result"}` or `{"id","error":{"code","message"}}`;
  - client notification `{"method","params"?}` (only `initialized`);
  - server notification `{"method","params"}` (no `id`);
  - **server request** `{"method","id","params"}` → client must answer `{"id","result"}` or `{"id","error"}`.
- Route server traffic by `params.threadId` (`FF:550-556`) and, within a thread, by `params.turnId` (`OS:316-326`).
  Answer server requests for unknown threads with `-32601` (`FF:555-556,575-576`) so Codex never blocks on them.
- Non-JSON or non-object lines are skipped, not fatal (`FF:485-494`, `OS:87-93`).
- Ids are client-chosen increasing integers (`FF:579-585`, `OS:112`).

### 1.3 Handshake

```jsonl
{"method":"initialize","id":1,"params":{"clientInfo":{"name":"openskydive","title":"OpenSkydive","version":"0.1.0"},"capabilities":{"experimentalApi":true}}}
{"id":1,"result":{}}
{"method":"initialized"}
{"method":"account/read","id":2,"params":{}}
{"id":2,"result":{"account":{"type":"chatgpt","planType":"plus"}}}
```

- `capabilities.experimentalApi: true` is required for `dynamicTools` (`FF:540`, `OS:137`).
- FF sends `{"method":"initialized"}` (`FF:543`); OS sends `params:{}` (`OS:139`). Both accepted.
- `initialize` result contents are not used by either client; the mock may return `{}` (FF test fixture
  `tests/test_chatgpt_provider.py:456`).
- `account/read`: OS sends `{"refreshToken":false}` (`OS:140-142`). Gate: `result.account.type == "chatgpt"`
  (`OS:143`); FF requires a non-null `account` (`FF:735-736`). An API-key login reports a different type
  (inferred: `"apiKey"`); treat anything but `"chatgpt"` as **fail closed** for the `$0.00` lane.
- The server's `initialize` also accepts `capabilities.optOutNotificationMethods: [...]`
  (`CX common.rs:3044-3047`). OpenSkydive should opt out of notifications it ignores to cut stdout parsing
  (inferred benefit, not used by either competitor).

### 1.4 MCP-disabled verification (FF only, recommended)

After the handshake and before any thread, page through `mcpServerStatus/list` and require every listed server to be
one OpenSkydive disabled on the command line, with no tools (`FF:378-415`):

```jsonl
{"method":"mcpServerStatus/list","id":3,"params":{"detail":"toolsAndAuthOnly"}}
{"id":3,"result":{"data":[{"name":"github","tools":{}}],"nextCursor":null}}
```

Any other server, any server with tools, an error, or more than 50 pages → refuse to use this Codex.

### 1.5 Model list (OS only)

```jsonl
{"method":"model/list","id":4,"params":{}}
{"id":4,"result":{"data":[{"model":"gpt-6.3-astra","inputModalities":["text","image","audio"],"hidden":false,"isDefault":true,"serviceTiers":[{"id":"priority","name":"Priority"}]}]}}
```

OS keeps models with `"image"` in `inputModalities` and not `hidden`, prefers audio-capable then `isDefault`, and
reads `serviceTiers[].id` in `{"priority","ultrafast"}` (`opensky app/providers.js:185-201`). Model ids above are
illustrative.

### 1.6 Thread start

```jsonl
{"method":"thread/start","id":5,"params":{"baseInstructions":"<system prompt>","sandbox":"read-only","approvalPolicy":"never","ephemeral":true,"cwd":"/Users/me/.openskydive/codex-workdir","dynamicTools":[{"type":"function","name":"openskydive_lines","description":"Hand OpenSkydive the next command lines.","inputSchema":{"type":"object","properties":{"lines":{"type":"array","items":{"type":"string"},"minItems":1,"maxItems":24}},"required":["lines"],"additionalProperties":false}}],"config":{"web_search":"disabled"},"serviceName":"openskydive"}}
{"id":5,"result":{"thread":{"id":"thr_1"}}}
```

Fields used (`FF:740-754`, `OS:220-240`): `baseInstructions`, `developerInstructions` (OS), `sandbox:"read-only"`,
`approvalPolicy:"never"`, `ephemeral:true`, `cwd`, `model` (optional), `modelProvider:"openai"` (OS),
`environments:[]` (OS), `dynamicTools:[{type:"function",name,description,inputSchema}]`, `config` (FF),
`serviceName` (FF). Result: `result.thread.id`.

Lifetime choice: FF starts a new thread **per turn** and resends everything (`FF:765-767`); OS keeps one thread per
session (`OS:220-241`). OpenSkydive should keep one warm thread per session and start a new one only when the
context is reset (prompt-cache reuse, inferred latency win).

### 1.7 Turn start and input items

```jsonl
{"method":"turn/start","id":6,"params":{"threadId":"thr_1","input":[{"type":"image","url":"data:image/jpeg;base64,/9j/4AAQ"},{"type":"text","text":"scroll down to the checkout button and click it","text_elements":[]}],"effort":"low"}}
{"id":6,"result":{"turn":{"id":"turn_1","status":"inProgress","items":[]}}}
```

- `input` items (`FF:681-692`, `OS:297-303`): `{"type":"image","url":"data:<mime>;base64,..."}` (inline data URL,
  never a file), `{"type":"text","text":...,"text_elements":[]}`, and on audio-capable models
  `{"type":"audio","url":"data:audio/wav;base64,..."}` (OS only).
- Optional `effort` (`"low"` in both), `serviceTierForTurn` (`"priority"` / `"ultrafast"`, OS:308).
- Result: `result.turn.id` and initial `status:"inProgress"` (FF test fixture line 464).

### 1.8 Server notifications during a turn

All carry `params.threadId` and `params.turnId` (FF test helper `note()` line 485).

```jsonl
{"method":"turn/started","params":{"threadId":"thr_1","turnId":"turn_1","turn":{"id":"turn_1","status":"inProgress"}}}
{"method":"item/started","params":{"threadId":"thr_1","turnId":"turn_1","item":{"type":"agentMessage","id":"item_1"}}}
{"method":"item/agentMessage/delta","params":{"threadId":"thr_1","turnId":"turn_1","itemId":"item_1","delta":"scroll down 600\n"}}
{"method":"item/completed","params":{"threadId":"thr_1","turnId":"turn_1","item":{"type":"agentMessage","id":"item_1","text":"scroll down 600\n"}}}
{"method":"thread/tokenUsage/updated","params":{"threadId":"thr_1","turnId":"turn_1","tokenUsage":{"last":{"inputTokens":1830,"outputTokens":12}}}}
{"method":"error","params":{"threadId":"thr_1","turnId":"turn_1","error":{"message":"stream disconnected"},"willRetry":true}}
{"method":"turn/completed","params":{"threadId":"thr_1","turnId":"turn_1","turn":{"id":"turn_1","status":"completed"}}}
```

| Method | Fields read | Handling |
|---|---|---|
| `turn/started` | none | name confirmed `CX common.rs:2195`; not read by FF/OS |
| `item/started` | `item.type`, `item.tool` | FF fails the turn if `type` ∉ `{userMessage, agentMessage, reasoning, plan, dynamicToolCall, contextCompaction}` or a `dynamicToolCall` names another tool (`FF:117,823-829`) |
| `item/agentMessage/delta` | `delta` (string) | text stream (`FF:830-831`, `OS:386-387`); `itemId` is (inferred) |
| `item/completed` | `item.type == "agentMessage"`, `item.text` | final text of the message (`OS:388-393`) |
| `thread/tokenUsage/updated` | `tokenUsage.last.inputTokens/outputTokens` | telemetry (`FF:832-835`) |
| `error` | `error.message`, `willRetry` | fatal only when `willRetry` is false (`FF:836-838`) |
| `turn/completed` | `turn.status`, `turn.error.message` | `"completed"` ends the turn; `"failed"` (FF:839-846) or anything not `"completed"` (OS:394-400) is an error |

Other notifications exist upstream (`thread/started`, `thread/status/changed`, `serverRequest/resolved`,
`CX common.rs:2163-2229`) and must be ignored.

### 1.9 Server requests

Dynamic tool call (`CX common.rs:2047` `item/tool/call`):

```jsonl
{"method":"item/tool/call","id":40,"params":{"threadId":"thr_1","turnId":"turn_1","callId":"call_1","tool":"openskydive_lines","arguments":{"lines":["scroll down 600","click #42"]}}}
{"id":40,"result":{"success":true,"contentItems":[{"type":"inputText","text":"OpenSkydive received 2 line(s)."}]}}
```

- Accept only `tool` equal to our tool name with no `namespace` (`FF:799`, `OS:331`). Reject duplicates and
  overlapping calls (`OS:328-330`).
- Result: `{"success": bool, "contentItems": [{"type":"inputText","text":...}, {"type":"inputImage","imageUrl":"data:..."}]}`
  (`FF:802-815`, `OS:342-383`). OS answers **after** executing and attaches the new screenshot (`OS:356-383`); FF answers
  immediately and executes the lines after (`FF:802-818`).
- Answer in-flight calls for a stale turn with `{"success":false,"contentItems":[]}` (`OS:323-325`).

Approval and other requests must be refused so the turn cannot stall (`FF:866-875`):

```jsonl
{"method":"item/commandExecution/requestApproval","id":41,"params":{"threadId":"thr_1","turnId":"turn_1"}}
{"id":41,"result":{"decision":"cancel"}}
{"method":"execCommandApproval","id":42,"params":{"conversationId":"thr_1"}}
{"id":42,"result":{"decision":"abort"}}
{"method":"item/permissions/requestApproval","id":43,"params":{"threadId":"thr_1","turnId":"turn_1"}}
{"id":43,"error":{"code":-32601,"message":"not supported by OpenSkydive"}}
```

- v2 approvals `item/commandExecution/requestApproval`, `item/fileChange/requestApproval` → `{"decision":"cancel"}`.
- v1 approvals `execCommandApproval`, `applyPatchApproval` → `{"decision":"abort"}`.
- Anything else (including `item/permissions/requestApproval` `CX common.rs:2041`, and
  `account/chatgptAuthTokens/refresh` `CX common.rs:2052`) → `-32601`. The v1 approval params above are (inferred).
- FF treats any server request other than our tool as a lockdown breach and fails the step (`FF:820-822`).

### 1.10 Interrupt

```jsonl
{"method":"turn/interrupt","id":44,"params":{"threadId":"thr_1","turnId":"turn_1"}}
{"id":44,"result":{}}
```

Sent fire-and-forget on barge-in, double-Esc, timeout or error (`FF:853-862`, timeout 5 s; `OS:403-416`). Do not wait
for it before cancelling local work. After interrupt, expect `turn/completed` with a status other than `completed`
(inferred: `"interrupted"`); treat it as a clean cancel.

### 1.11 Timeouts and error state machine

| Event | FF | OS | OpenSkydive contract |
|---|---|---|---|
| request without response | 30 s handshake / 60 s default → error (`FF:578-590`) | 30 s → reject (`OS:113-119`) | 10 s handshake, 5 s control, per-turn first-token deadline (§6) |
| turn has no `turn/completed` | 90 s per-read deadline (`FF:712,783-852`) | none (inferred hang) | first line deadline 8 s, turn deadline 30 s, then `turn/interrupt` + restart |
| stdout EOF | all pending requests fail "the Codex CLI stopped" + stderr tail (`FF:563-573`) | `exit` → close (`OS:79-81`) | state `DEAD` → restart with backoff |
| stdin EPIPE | `BrokenPipeError` → ProviderError (`FF:477-481`) | `stdin` `error` → close (`OS:82-84`) | same as EOF |
| `error` notification `willRetry:false` | turn error (`FF:836-838`) | not handled (falls through) | turn error, keep process |
| malformed line | skipped (`FF:490-494`) | skipped (`OS:87-93`) | skipped, counted in telemetry |
| oversized line | skipped (`FF:486-487`) | readline unbounded (inferred memory risk) | 32 MiB cap, skip |
| exit | stdin close, 2 s wait, kill; `atexit` SIGTERM all (`FF:428-436,498-516`) | `stdin.end()` + `kill()` (`OS:150-151`) | stdin close → 500 ms → SIGTERM → 500 ms → SIGKILL; reap; process group kill on app exit |

---------------------------------------------------------------------------------------------------------------------

## 2. `claude -p` stream-json

### 2.1 Launch

```text
claude -p --input-format stream-json --output-format stream-json --verbose --include-partial-messages
  --model <alias-or-id>
  --system-prompt-file <path>        # replace the default prompt (CC cli-reference)
  --tools ""                         # no built-in tools (CC cli-reference)
  --disallowedTools "mcp__*"         # --tools does not cover MCP tools (CC cli-reference)
  --strict-mcp-config --mcp-config '{"mcpServers":{}}'   # ignore .mcp.json / ~/.claude.json servers
  --setting-sources ""               # load no user/project/local settings or hooks (PM §2, probed on the Mac)
  --disable-slash-commands --no-chrome   # PM §2, probed on the Mac
  --permission-mode dontAsk          # deny anything that would prompt (CC headless)
  --no-session-persistence           # print mode only (CC cli-reference)
```

- `--verbose` is **required** with `-p --output-format stream-json`: the shipped binary contains
  "Error: When using --print, --output-format=stream-json requires --verbose", and the Agent SDK always spawns with
  `--output-format stream-json --verbose --input-format stream-json` (`sdk.mjs` line 187).
- `--input-format stream-json` requires `--print` (binary string "Error: --input-format=stream-json requires --print.").
- `--include-partial-messages` "Requires `--print` and `--output-format stream-json`" (CC cli-reference).
- Do **not** use `--bare`: bare mode ignores the claude.ai login and needs `ANTHROPIC_API_KEY` (CC headless,
  authentication), which breaks `$0.00`.
- Without `--bare`, `claude -p` "runs the hooks in a project's `.claude/settings.json` and connects the MCP servers in
  its `.mcp.json`, even in a folder you've never trusted" (CC headless). Run with `cwd` = an empty private directory,
  plus `--strict-mcp-config` and `--setting-sources`.
- Process stays alive across turns: each stdin user message starts a turn; exactly one `result` per turn.

### 2.2 Input (stdin, one JSON per line)

`SDKUserMessage` (`sdk.d.ts:7420`): `{type:"user", message: MessageParam, parent_tool_use_id: null, ...}`. Content is
a string or Anthropic content blocks; base64 images use the Messages API image block (CC streaming-input):

```json
{"type":"user","message":{"role":"user","content":[{"type":"image","source":{"type":"base64","media_type":"image/jpeg","data":"/9j/4AAQ"}},{"type":"text","text":"AX: #42 AXButton \"Checkout\" (912,640 88x32)\nUser: click checkout"}]},"parent_tool_use_id":null}
```

Interrupt the running turn without killing the process (`sdk.d.ts:5850-5862`):

```jsonl
{"type":"control_request","request_id":"int_1","request":{"subtype":"interrupt"}}
{"type":"control_response","response":{"subtype":"success","request_id":"int_1"}}
```

The interrupted turn "ends with an `error_during_execution` result" (CC streaming-input).

### 2.3 Output (stdout NDJSON)

Union `SDKMessage` (`sdk.d.ts:6264`, about 40 members). Consumers must ignore unknown `type`/`subtype`. The ones
OpenSkydive reads:

```jsonl
{"type":"system","subtype":"init","apiKeySource":"oauth","claude_code_version":"2.1.347","cwd":"/Users/me/.openskydive/claude-workdir","tools":[],"mcp_servers":[],"model":"claude-sonnet-5-5","permissionMode":"dontAsk","slash_commands":[],"output_style":"default","skills":[],"plugins":[],"uuid":"u0","session_id":"s1"}
{"type":"stream_event","event":{"type":"message_start","message":{"id":"msg_1","type":"message","role":"assistant","content":[],"model":"claude-sonnet-5-5","stop_reason":null,"usage":{"input_tokens":1830,"output_tokens":1}}},"parent_tool_use_id":null,"uuid":"u1","session_id":"s1"}
{"type":"stream_event","event":{"type":"content_block_start","index":0,"content_block":{"type":"text","text":""}},"parent_tool_use_id":null,"uuid":"u2","session_id":"s1"}
{"type":"stream_event","event":{"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"click #42\n"}},"parent_tool_use_id":null,"uuid":"u3","session_id":"s1","ttft_ms":412}
{"type":"stream_event","event":{"type":"content_block_stop","index":0},"parent_tool_use_id":null,"uuid":"u4","session_id":"s1"}
{"type":"stream_event","event":{"type":"message_delta","delta":{"stop_reason":"end_turn"},"usage":{"output_tokens":5}},"parent_tool_use_id":null,"uuid":"u5","session_id":"s1"}
{"type":"stream_event","event":{"type":"message_stop"},"parent_tool_use_id":null,"uuid":"u6","session_id":"s1"}
{"type":"assistant","message":{"id":"msg_1","type":"message","role":"assistant","model":"claude-sonnet-5-5","content":[{"type":"text","text":"click #42\n"}],"stop_reason":"end_turn","usage":{"input_tokens":1830,"output_tokens":5}},"parent_tool_use_id":null,"uuid":"u7","session_id":"s1"}
{"type":"result","subtype":"success","is_error":false,"result":"click #42\n","duration_ms":980,"duration_api_ms":905,"num_turns":1,"stop_reason":"end_turn","total_cost_usd":0.0,"usage":{"input_tokens":1830,"output_tokens":5},"modelUsage":{},"permission_denials":[],"uuid":"u8","session_id":"s1"}
```

| `type` / `subtype` | Key fields | Use |
|---|---|---|
| `system` / `init` (`sdk.d.ts:7014`) | `apiKeySource`, `model`, `tools`, `mcp_servers`, `permissionMode`, `session_id` | **auth proof**: refuse the lane unless `apiKeySource` is the subscription source (`"oauth"` expected (inferred); enum at `sdk.d.ts:140`) and `tools`/`mcp_servers` are empty |
| `stream_event` (`sdk.d.ts:6438`) | `event` = Anthropic raw stream event; optional `ttft_ms` | line assembly from `content_block_delta` with `delta.type == "text_delta"` (filter from CC headless) |
| `assistant` (`sdk.d.ts:4103`) | `message.content[]`, `message.stop_reason`, `error?` | final text; `error` enum `authentication_failed`, `rate_limit`, `overloaded`, ... (`sdk.d.ts:4198`) |
| `user` | `tool_result` content | should not appear with `--tools ""`; if it does, treat as lockdown breach |
| `system` / `api_retry` | `attempt`, `max_retries`, `retry_delay_ms`, `error_status` | telemetry; extend deadline by `retry_delay_ms` |
| `result` (`sdk.d.ts:6748`) | `subtype` `success` \| `error_during_execution` \| `error_max_turns` \| `error_max_budget_usd` \| `error_max_structured_output_retries`; `is_error`, `duration_ms`, `usage`, `errors[]` | turn complete; "exactly one result message per turn" (`sdk.d.ts:6746` comment) |

`total_cost_usd` is a client-side estimate even on a subscription (CC headless); it is not a charge.

### 2.4 Errors and exit

- Exit 0 success; non-zero on failure; SIGTERM → exit 143 with the turn unfinished; SIGINT or `interrupt` ends a turn
  cleanly (CC headless).
- A known startup failure in a stream-json run writes a zeroed `error_during_execution` result with
  `startup_failure_reason` before exiting (`sdk.d.ts:6678`).
- Find each `result` by type: "a message such as a task notification can follow a result and start another turn"
  (CC headless).

---------------------------------------------------------------------------------------------------------------------

## 3. `agy` (Google Antigravity CLI)

### 3.1 Headless stream-json (`AG headless`, `AG reference`)

```text
agy -p --input-format stream-json --output-format stream-json --model <slug from `agy models`>
```

- `-p` aliases `--print`, `--prompt`; stdout = protocol, stderr = diagnostics; `--print-timeout` default `0s`.
- stream-json input requires stream-json output.
- **Discriminator is `event`, not `type`**, and each payload is nested under a key named like the event:

```jsonl
{"event":"user","message":{"content":"Reply with exactly: banana"}}
{"event":"init","conversation_id":"c1","init":{"cwd":"/Users/me/.openskydive/agy-workdir","tools":[],"permission_mode":"default","model":"gemini-4-hydrogen"}}
{"event":"step_update","step_update":{"conversation_id":"c1","step_index":0,"state":"ACTIVE","step_type":"agent_response","text_delta":"scroll down 600\n"}}
{"event":"step_update","step_update":{"conversation_id":"c1","step_index":0,"state":"DONE","step_type":"agent_response","duration_seconds":0.41}}
{"event":"result","result":{"conversation_id":"c1","status":"SUCCESS","response":"scroll down 600\n","duration_seconds":0.44,"num_turns":1}}
```

The `user` line is verbatim from `AG headless`. The `init`/`step_update`/`result` prefixes are verbatim; inner field
values above are illustrative and the exact placement of `conversation_id` in `init` is (unconfirmed).

- `init`: `cwd`, `tools`, `permission_mode`; optional `model`, `agent`, `json_schema`.
- `step_update`: `conversation_id`, `step_index`, `state` (`ACTIVE` | `DONE`), `step_type` (`user_input` |
  `agent_response` | `tool` | `checkpoint`), optional `tool_name`, `text_delta`, `duration_seconds`, `usage`,
  `tool_info{name,parameters,output,error{type,message}}`, `subagent_info`.
- `result`: `conversation_id`, `status` (`SUCCESS` `ERROR` `CANCELED` `INTERRUPTED` `INVALID` `WAITING` `RUNNING`),
  `response`, `error`, `duration_seconds`, `num_turns`, `usage`; cumulative in streaming sessions.

Hard limits that shape OpenSkydive's design:

1. **Text-only input.** "Only `text` content blocks are supported"; a non-text block exits 1. Confirmed on the Mac
   binary: `stream input content block type "image" is not supported (only "text")` (PM §2, §3.1). PM also shows the
   array form `{"event":"user","message":{"role":"user","content":[{"type":"text","text":"..."}]}}` is accepted. A screenshot cannot be
   sent over agy stream-json. Use it for AX-text-only planning (the AX delta + SoM labels as text) or use
   `agy acp` (§3.2) when an image is needed.
2. **No in-stream interrupt.** `control_request`/`control_response` → `ERROR` result, session ends, exit `2`. Cancel
   = kill the process (and pre-warm a replacement), or use ACP `session/cancel`.
3. Exit codes: `0` success (an unapprovable permission is a soft deny, still 0); `1` unknown model, bad JSON, missing
   `event`, non-text block; `2` control events or slash commands in the stream.
4. Permissions: `--mode accept-edits|auto|plan`, rules in `~/.gemini/antigravity-cli/settings.json`
   `permissions.allow`; there is no `--allowed-tools`. OpenSkydive passes no tool permissions, so any tool use is
   soft-denied (inferred; verify with a mock-free smoke test on the Mac).

### 3.2 `agy acp` (Agent Client Protocol v1 over stdio)

`agy acp` "starts an ACP server that talks JSON-RPC over `stdin` and `stdout`" (`AG acp`), protocol version 1. PM
launches it as `agy acp --stdio --include-default-customizations=false` on the Mac.
Flags: `--sandbox`, `--disable-telemetry`, `--process-per-session`, `--log-file`, `--add-dir`, `--agent`,
`--dangerously-skip-permissions` (never pass this). Framing is JSON-RPC 2.0 **with** `"jsonrpc":"2.0"`, one message
per line (ACP).

```jsonl
{"jsonrpc":"2.0","id":0,"method":"initialize","params":{"protocolVersion":1,"clientCapabilities":{"fs":{"readTextFile":false,"writeTextFile":false},"terminal":false},"clientInfo":{"name":"openskydive","title":"OpenSkydive","version":"0.1.0"}}}
{"jsonrpc":"2.0","id":0,"result":{"protocolVersion":1,"agentCapabilities":{"loadSession":true,"promptCapabilities":{"image":true,"audio":true,"embeddedContext":true}},"agentInfo":{"name":"Antigravity ACP Server","version":"1"},"authMethods":[{"id":"oauth-personal","name":"Google login"},{"id":"gemini-api-key","name":"Gemini API key"}]}}
{"jsonrpc":"2.0","id":1,"method":"session/new","params":{"cwd":"/Users/me/.openskydive/agy-workdir","mcpServers":[]}}
{"jsonrpc":"2.0","id":1,"result":{"sessionId":"sess_1"}}
{"jsonrpc":"2.0","id":2,"method":"session/prompt","params":{"sessionId":"sess_1","prompt":[{"type":"image","mimeType":"image/jpeg","data":"/9j/4AAQ"},{"type":"text","text":"User: click checkout"}]}}
{"jsonrpc":"2.0","method":"session/update","params":{"sessionId":"sess_1","update":{"sessionUpdate":"agent_message_chunk","content":{"type":"text","text":"click #42\n"}}}}
{"jsonrpc":"2.0","id":2,"result":{"stopReason":"end_turn"}}
{"jsonrpc":"2.0","method":"session/cancel","params":{"sessionId":"sess_1"}}
```

- Client sets `fs.*` and `terminal` to `false` so the agent cannot read/write files or run commands through the
  client (ACP: those methods exist only if the client declares them).
- `session/new.mcpServers: []`.
- `session/prompt` content blocks: `text{text}`, `image{data,mimeType,uri?}` (needs `promptCapabilities.image`),
  `audio{data,mimeType}`, `resource_link`, `resource`. `AG acp` says prompts accept images, audio, video, PDFs and
  files.
- `session/update` variants: `agent_message_chunk`, `agent_thought_chunk`, `user_message_chunk`, `tool_call`,
  `tool_call_update`, `plan`, `available_commands_update`, `current_mode_update`, `usage_update`.
- `session/request_permission` (agent → client request): answer `{"outcome":{"outcome":"cancelled"}}` or select a
  `reject_once` option; never `allow_*`.
- `session/cancel` is a notification; the agent must then answer the pending `session/prompt` with
  `stopReason:"cancelled"`. `stopReason` ∈ `end_turn`, `max_tokens`, `max_turn_requests`, `refusal`, `cancelled`.
- Prompts sent mid-turn "steer that turn" and cancelling a turn "abandons pending permission requests" (`AG acp`).
- Auth methods: `oauth-personal` (subscription), `gemini-api-key` (reads `GEMINI_API_KEY`), `agent-platform` (ADC),
  `terminal-login`. Errors: "Authentication required" `-32000`, "Session not found" `-32002`.
- The exact `agentCapabilities` agy declares are (unconfirmed); the `initialize` result above is illustrative. Read
  the real one at startup and refuse the image path if `promptCapabilities.image` is false.

Recommendation: use `agy acp` as the warm lane (images, cancel, steer, one process, many turns) and keep
`agy -p --input-format stream-json` for text-only AX planning and for the mocks' contract tests.

---------------------------------------------------------------------------------------------------------------------

## 4. Environment lockdown (all lanes)

Build each child's environment from an **allowlist** (FF's approach, `FF:236-276`), never by deleting names from the
parent environment (OS's denylist, `OS:45-51`, lets every other secret through).

Keep: `HOME USER LOGNAME SHELL TMPDIR LANG TERM LC_* SSL_CERT_FILE SSL_CERT_DIR HTTPS_PROXY HTTP_PROXY NO_PROXY
ALL_PROXY` (+ lowercase proxy vars), `__CF_USER_TEXT_ENCODING`, a `PATH` rebuilt from trusted, non-writable
folders that contain the binary (and `node` for npm installs) (`FF:259-276`), plus per lane:

| Lane | Also keep | Must never be present | Add |
|---|---|---|---|
| codex | `CODEX_HOME` | `OPENAI_API_KEY`, `CODEX_API_KEY`, `OPENAI_BASE_URL` | — |
| claude | `CLAUDE_CONFIG_DIR` (if set) | `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `CLAUDE_CODE_USE_BEDROCK`, `CLAUDE_CODE_USE_VERTEX`, `CLAUDE_CODE_USE_FOUNDRY`, `ANTHROPIC_BASE_URL` | `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1`, `DISABLE_TELEMETRY=1`, `CLAUDE_CODE_SKIP_PROMPT_HISTORY=1`, `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1` |
| agy | — | `GEMINI_API_KEY`, `GOOGLE_API_KEY`, `GOOGLE_GENAI_USE_VERTEXAI`, `GOOGLE_APPLICATION_CREDENTIALS`, `GOOGLE_CLOUD_PROJECT` | (acp) `--disable-telemetry` |
| all | — | `OPENROUTER_API_KEY`, `AI_GATEWAY_API_KEY` and anything matching `*_API_KEY`, `*_TOKEN`, `*_SECRET` | — |

Why each matters:

- Claude: "In non-interactive mode (`-p`), the key is always used when present", and `ANTHROPIC_API_KEY` "is used
  instead of your Claude Pro, Max, Ultra, Team, or Enterprise subscription even if you are logged in"
  (CC authentication, env-vars). Precedence: cloud provider vars → `ANTHROPIC_AUTH_TOKEN` → `ANTHROPIC_API_KEY` →
  `apiKeyHelper` → `CLAUDE_CODE_OAUTH_TOKEN` → profile → `/login` OAuth. Also make sure no `apiKeyHelper` is set in
  loaded settings (inferred).
- agy: `gemini-api-key` auth "reads `GEMINI_API_KEY`" (`AG acp`); the reference says `GEMINI_API_KEY` is used when
  `modelProvider` is `"gemini"`. Headless uses cached credentials from a prior interactive `agy` login.
- Codex: FF never passes API keys; the authoritative check is `account/read` → `account.type == "chatgpt"`.

Runtime proof (fail closed, record in telemetry `tokens_or_calls.paid_api_env_present`):

| Lane | Proof |
|---|---|
| codex | `account/read` → `account.type == "chatgpt"`; `mcpServerStatus/list` → only disabled servers |
| claude | `system/init.apiKeySource` is the subscription source, `tools == []`, `mcp_servers == []` |
| agy acp | `initialize.authMethods` used = `oauth-personal`; no `GEMINI_API_KEY` in child env |
| agy -p | `init.tools == []`; child env check |

A unit test should assert the built child env for each lane contains none of the "must never" names even when the
parent environment has all of them.

---------------------------------------------------------------------------------------------------------------------

## 5. Line-assembly contract (all lanes → action lines)

The planner prompt asks for the grammar in `docs/COORDINATION.md` (one command per `\n`-terminated line). Each lane
delivers text in chunks; the runtime assembles lines the same way for all of them:

| Lane | Text chunk source | Turn end |
|---|---|---|
| codex | `item/agentMessage/delta.params.delta` | `turn/completed` |
| claude | `stream_event` with `event.type == "content_block_delta"` and `event.delta.type == "text_delta"` → `event.delta.text` | `result` |
| agy -p | `step_update.text_delta` where `step_type == "agent_response"` | `result` |
| agy acp | `session/update` `agent_message_chunk` → `content.text` | `session/prompt` response |

Rules:

1. Append chunks to a buffer; every time it contains `\n`, emit the completed line (strip `\r`, trim, drop empty and
   lines inside a code fence marker) to the parser **immediately**, before the turn ends.
2. At turn end, flush a non-empty tail as a final line.
3. A line is validated and gated before dispatch; a rejected line stops the rest of the turn (fail closed).
4. Lines after `done "..."` are ignored.
5. For Codex, prefer plain text deltas over a dynamic tool: tool arguments arrive only when the call is complete
   (`FF:798-818`), which removes streaming. Keep the dynamic tool only as a fallback, and still refuse any other tool.

---------------------------------------------------------------------------------------------------------------------

## 6. Warm daemon supervisor (shared state machine)

```text
            spawn(argv, allowlist env, empty cwd)
  STOPPED ──────────────────────────────────────▶ STARTING
                                                     │ handshake ok + auth proof ok + lockdown proof ok
                                                     ▼
            ┌──────────────────────────────── READY ◀──────────────────────────────┐
            │ send turn                         │                                   │ result / turn/completed /
            ▼                                   │ idle > 10 min: keep (warm)       │ stopReason
         IN_TURN ── first line ≤ deadline ──▶ STREAMING ────────────────────────────┘
            │  │                                  │
            │  └─ barge-in / Esc×2 / stale ───────┴──▶ CANCELLING ──(codex: turn/interrupt;
            │                                            claude: control_request interrupt;
            │                                            agy acp: session/cancel;
            │                                            agy -p: kill + respawn)──▶ READY | DEAD
            ▼
          DEAD  ◀── stdout EOF / EPIPE / exit / handshake timeout / auth proof fails
            │
            └── restart with backoff 250 ms, 1 s, 4 s; after 3 failures in 60 s: lane DISABLED (no fallback to a paid lane)
```

Deadlines (OpenSkydive choices, to be tuned from `benchmarks/latest.jsonl`): handshake 10 s; first action line 8 s
after send; turn 30 s; cancel acknowledgement 1 s, then kill. A cancelled turn's late lines are discarded by turn id
(codex `turnId`, claude: everything before the next `result`, acp `sessionId` + pending prompt id).

Leak rules (Wave 4 audit targets): every spawned child is registered in a pid table; on app exit or crash the
supervisor kills the whole process group; stdout and stderr are both drained continuously (a full stderr pipe can
deadlock the child, which OS avoids only by ignoring stderr); writes to stdin never block the UI thread.

---------------------------------------------------------------------------------------------------------------------

## 7. Not confirmed

- Codex: the full `initialize` result, `item.id`/`itemId` field names in item notifications, the exact `turn.status`
  after `turn/interrupt`, the `account.type` string for API-key login, and v1 approval params. Neither client reads
  them; the mock may choose values within these shapes.
- Claude: the `apiKeySource` value for a claude.ai subscription login (expected `"oauth"`).
- agy: §3 comes from the Antigravity docs as rendered by the fetch tool (the site refused direct downloads from this
  environment), cross-checked with PM's probes (image rejection on stream-json, `agy acp --stdio`,
  `--include-default-customizations=false`). The `agy` binary was not run here. Before the Mac runtime depends on it, capture
  one real session of each mode with a non-sensitive prompt and diff it against this section.
- Model slugs (`gemini-4-hydrogen`, `claude-sonnet-5-5`, `gpt-6.3-astra`) in examples are illustrative.
