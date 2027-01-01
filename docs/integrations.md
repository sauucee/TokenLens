# Harness and agent integration coverage

Updated January 1, 2027. This inventory distinguishes implemented collectors in this source checkout, feasible additions, and formats that still need evidence. It covers the named tools below; it is not a claim of universal support for every agent or product version. The released Windows 1.1.0 binaries have not been rebuilt with these additions.

The checkout includes PR #1's Claude Code and DeepSeek collectors, fixes both reproduced Claude discovery gaps, and adds **Gemini CLI, Qwen Code, Pi, Goose, Continue, Cline, and Roo Code** collectors with the limits below. SDK/custom exporters can write the [version 1 usage-event import format](usage-import.md). No automatic framework instrumentation, OTLP receiver or authenticated usage API connector is implemented.

## Implemented local sources

| Agent | Status in this workspace | Source and accounting boundary |
| --- | --- | --- |
| Codex | Implemented | `CODEX_HOME` or `~/.codex/{sessions,archived_sessions}`. Usage snapshots become deltas; inherited fork/resume usage is excluded. |
| Hermes | Implemented | `~/.hermes/state.db` and profile databases. Usage ledger batches; input already excludes cache. |
| OpenCode | Implemented | Databases under `~/.local/share/opencode` and `~/.config/opencode`, or `OPENCODE_DB`. Cumulative session counters become deltas; historical request times may be unavailable. |
| ZCode | Implemented | `~/.zcode/cli/db/db.sqlite`. Request rows; subtract cache reads from gross input. |
| Claude Code | [PR #1][pr1] integrated locally, with discovery fixes | Assistant usage in project transcript JSONL. Parent and documented nested subagent paths are discovered; `CLAUDE_CONFIG_DIR` is honored outside isolated homes. See the historical [PR review](pr-1-review.md) for remaining accounting questions. |
| DeepSeek Harness | [PR #1][pr1] integrated locally | `~/.dsh/sessions/*/*/session.v*.jsonl.zstd`. Requires Python's `compression.zstd` or optional `zstandard`. |
| Gemini CLI | Implemented against pinned format | Editable JSONL replay and legacy JSON under the runtime chats directory, including subagents. Reports surviving conversation usage rather than reconstructing removed spend. [Contract](gemini-qwen-collectors.md). |
| Qwen Code | Implemented against pinned format | `projects/*/chats/*.jsonl`; request identities, inherited forks and branch provider conventions are handled explicitly. Cache-write detail may be unavailable. [Contract](gemini-qwen-collectors.md). |
| Pi | Implemented against pinned format | Recursive sessions directory, including custom roots and global settings. Assistant, compaction and branch-summary spend; copied fork entries deduplicated within their ancestry family. [Contract](pi-goose-collectors.md). |
| Goose | Implemented ledger contract | Read-only `sessions.db` usage ledger, including compaction. Databases without required ledger columns are unsupported; no aggregate fallback. [Contract](pi-goose-collectors.md). |
| Continue | Implemented schema 0.2.0 | Timestamped `tokensGenerated.jsonl`; no session ID or separate cache/reasoning counters. Untimed 0.1.0 is unsupported. [Contract](editor-integrations.md). |
| Cline | Implemented classic saved UI history | Supported editor profiles' `ui_messages.json`, including request pairing, deleted aggregates and subagent batches. The newer SDK session store is unsupported. [Contract](editor-integrations.md). |
| Roo Code | Implemented cache-free saved UI history | `ui_messages.json` with zero/absent cache counters. Nonzero cache counters reject the source because historical input conventions are indistinguishable. [Contract](editor-integrations.md). |
| SDK/custom exports | Implemented explicit request-event import | Versioned, metadata-only JSONL imported with `tokenlens import PATH`. Exporters must emit final request counters and stable identities; framework-specific adapters are not bundled. [Schema](usage-import.md). |

Implemented status comes from [discovery](../tl/discover.py), [collectors](../tl/collectors.py), [Codex collection](../tl/codex.py), the linked collector contracts and [accounting notes](../FINDINGS.md). PR #1 was inspected and integrated at `3fc34cbea318ae59facd0849c506d7cca9ac67f8`. Local integration does not change the PR's remote merge state.

## CLI and harness evidence and candidates

The first four rows document the evidence behind implemented collectors; the remaining rows are future candidates. Candidate findings are not supported-source declarations. Linked commit hashes pin inspected source where available.

| Tool | Collection route and evidence | Accounting boundary or remaining work |
| --- | --- | --- |
| Gemini CLI — implemented | Normally `~/.gemini/tmp/<project>/chats/`; current JSONL and legacy JSON, with nested subagent sessions. Assistant `tokens` records expose input/output/cached/thoughts/tool/total. [Types][gemini-types], [recorder][gemini-recorder], [storage][gemini-storage]. | Replays `$set`, `$patch`, and `$rewindTo`; provider totals retained separately. Removed conversation history cannot establish complete spend. [Contract](gemini-qwen-collectors.md). |
| Qwen Code — implemented | Current storage is `<runtimeBaseDir>/projects/<sanitized-root>/chats/<sessionId>.jsonl`, normally below `~/.qwen`. Records persist `usageMetadata` and model metadata. [Storage][qwen-storage], [recorder][qwen-recorder]. | Honors `QWEN_HOME`/`QWEN_RUNTIME_DIR`; normalizes reasoning by branch provider context. Older `tmp` formats are not inferred from comments. [Contract](gemini-qwen-collectors.md). |
| Pi coding agent — implemented | Normally `~/.pi/agent/sessions/<encoded-cwd>/<timestamp>_<sessionId>.jsonl`; custom directories supported. Assistant and auxiliary usage records expose input/output/cache/reasoning counters. [Sessions][pi-sessions], [usage types][pi-types]. | Compaction and branch summaries included. Reasoning and `cacheWrite1h` remain subsets. Fork copies need entry IDs; missing IDs are diagnosed and remain additive. [Contract](pi-goose-collectors.md). |
| Goose — implemented | `<Paths::data_dir()>/sessions/sessions.db` contains `usage_ledger`, with timestamps, session/model and input/output/cache counters. [Schema and writes][goose]. | Ledger only; no unsupported older-schema aggregate fallback. Gross input is normalized once; reasoning detail is unavailable. [Contract](pi-goose-collectors.md). |
| Kimi CLI | Partial local evidence. `~/.kimi` or `KIMI_SHARE_DIR`; sessions persist `context.jsonl` and `wire.jsonl`. `StatusUpdate` carries current-step `token_usage` and a sibling `message_id`. [Sessions][kimi-sessions], [wire types][kimi-wire]. | Verify the wire envelope, model attribution and deployed fixtures. Context `_usage.token_count` is context size, not cumulative spend. |
| Crush | Partial local evidence. Project data defaults to `.crush`, configurable through `data_directory`; SQLite sessions have prompt/completion counters. [Schema][crush-schema], [configuration][crush-config]. | Verify current migrations, DB discovery, model attribution, cache fields and update semantics. Session totals may not support precise daily history. |
| OpenHands CLI | Partial local candidate. Normally `~/.openhands/conversations`, with environment overrides. State snapshots retain SDK usage histories and cumulative metrics. [Paths][openhands-paths], [metrics][openhands-metrics]. | Pin deployed versions. Per-usage token histories lack their own timestamps in inspected code. Select history or cumulative metrics, and document daily attribution. |
| Aider | Opt-in local analytics JSONL via `--analytics-log <path> --no-analytics`. `message_send` events contain model and prompt/completion/total tokens. [Writer][aider-analytics], [accounting][aider-coder]. | Values can fall back to tokenizer estimates without a per-event exactness flag. Cache buckets are absent. Keep this separate from sources with exclusively recorded counters. |
| GitHub Copilot CLI | Fixture-dependent candidate. SDK contracts define durable `session.usage_checkpoint` and `session.shutdown` cumulative metrics. [Event contract][copilot-events]. | `assistant.usage` is explicitly ephemeral. Confirm shipped CLI paths and versions with fixtures; select the latest durable snapshot rather than summing checkpoints. SDK source alone does not establish installed CLI compatibility. |
| Amp | Authenticated external API: per-thread/model token usage at `GET /threads/{threadID}/usage`. [API][amp]. | M2M access required. No passive local usage schema verified. Avoid overlap with other collectors for the same calls. |
| Mistral Vibe | Session `messages.jsonl` exists. [Session source][vibe]. | Persisted billable-usage serialization remains unverified. Conversation text alone is insufficient. |
| Amazon Q / Kiro | Evidence gap. | No local raw-token persistence contract verified in this audit. Require an official schema or representative fixture before implementation. |

## IDE and editor agents

| Tool | Collection route and evidence | Accounting boundary or remaining work |
| --- | --- | --- |
| Continue — implemented | `~/.continue/dev_data/0.2.0/tokensGenerated.jsonl` supplies timestamp, provider/model, `promptTokens` and `generatedTokens`; honors `CONTINUE_GLOBAL_DIR`. [Logger][continue-log], [schema][continue-schema]. | No session ID or separate cache/reasoning counters; untimed 0.1.0 and unknown versions are unsupported. [Contract](editor-integrations.md). |
| Cline — implemented with limits | Persisted classic `ui_messages.json` request records contain input/output/cache metrics. [Metrics][cline], [storage][cline-storage]. | Pairs request updates, counts retained deleted aggregates/subagent batches, and keeps undated aggregates under `(unknown)`. New SDK session storage is unsupported. [Contract](editor-integrations.md). |
| Roo Code — implemented with limits | Persisted UI request metrics. [Metrics][roo-metrics], [request combining][roo-combine]. | Cache-free histories only. Identical persisted fields span incompatible cache accounting conventions, so cached sources fail safely and retain the last good snapshot. [Contract](editor-integrations.md). |
| Kilo Code | Legacy local format evidence; older versions used the Cline/Roo family of histories. [Current repository][kilo], [legacy repository][kilo-legacy]. | Current architecture has changed. Current persistence is unverified; a legacy parser is not evidence of current support. |
| Zed | Local candidate with more schema work. `threads/threads.db` stores JSON/zstd payloads with cumulative and request token usage. [Thread store][zed]. | Verify payload versions, per-request timestamps and model attribution. Choose request data or aggregate snapshots without duplication. |
| VS Code GitHub Copilot | Opt-in OpenTelemetry, including JSONL and SQLite exporters. [Monitoring documentation][vscode]. | Use LLM `chat` spans; agent spans can repeat aggregate totals. Current settings use `chat.agentHost.otel.*` / `github.copilot.chat.otel.*`. This is forward collection, not guaranteed passive historical recovery. |
| Cursor | Authenticated Admin API usage events expose timestamp/model and token/cache categories. [Admin API][cursor]. | Check account permissions, token-based event types and pagination. No passive local counter schema verified. |
| Augment | Enterprise preview Analytics API exposes input/output/cache read/cache write metrics, grouped by dimensions such as day/model/product/user. [Analytics][augment]. | Service-account authentication and documented query windows required. Account aggregates are not exact local-session records. |
| Windsurf | Account and enterprise analytics documented. [Analytics][windsurf]. | No raw-token schema verified here. Credits and action counts must not become token counts. |
| Antigravity | Usage/quota commands documented. [Usage][antigravity]. | No persisted per-request token schema verified here. Quota consumption is insufficient. |
| Trae | [Official documentation][trae] checked. | No usable raw-token export or local schema verified here. This is an evidence gap, not a claim that none exists. |

## SDKs and agent frameworks

These surfaces expose runtime usage. They require an application exporter, callback or wrapper; none is evidence of a universal pre-existing local usage file. This checkout accepts explicit [version 1 request-event exports](usage-import.md), but ships no framework-specific adapters or telemetry receiver. Export one final request event per stable identity; adapters must decompose any cumulative run snapshots before importing.

| Framework | Verified usage surface | Adapter requirements |
| --- | --- | --- |
| OpenAI Agents SDK | Python `result.context_wrapper.usage` and run hooks expose input/output/total usage and request entries. [Usage docs][agents-sdk]. | Export final request entries. Run aggregates must be decomposed before import; nested agents/tools can already be included. Missing provider usage remains unknown. |
| Claude Agent SDK | Assistant/result message usage and per-model running totals. [Cost tracking][claude-sdk]. | Deduplicate assistant IDs; per-step output is a placeholder. Result usage excludes subagents; `modelUsage` includes reported subagent activity and is cumulative until reset. Resumed history is included from Claude Code v2.1.277; older versions and stopped/background work can be incomplete. Preserve version and incompleteness. SDK stream semantics need separate validation from persisted CLI transcripts. |
| LangChain / LangGraph | `AIMessage.usage_metadata` and usage callbacks; LangGraph uses underlying model events. [Model usage][langchain]. | Normalize provider-dependent cache/reasoning details. Some streaming providers require usage opt-in. Do not add graph totals to child calls. |
| CrewAI | `crew.usage_metrics` after kickoff. [Crew metrics][crewai]. | Prompt/completion totals include their cache subsets. Export final measured request events; aggregate-only crew metrics need additional exporter work before import. |
| Microsoft AutoGen | Current AgentChat `models_usage`, model result usage and client totals. [Agents][autogen-agents], [model API][autogen-models]. | Use final/request counters, not textual stream chunks. Current AgentChat contracts do not establish legacy AutoGen/AG2 compatibility. |
| PydanticAI | `RequestUsage`, `RunUsage` and OpenTelemetry instrumentation. [Usage API][pydanticai]. | Cache details are inclusive input subsets. Preserve unmeasured requests in exporter diagnostics; incomplete totals are lower bounds. Export final `RequestUsage` events; decompose `RunUsage` before import. |
| smolagents | Full `RunResult.token_usage` or step callbacks. [Agent API][smolagents]. | Usage can be `None`. Export final request events from callbacks; aggregate run/step totals need additional exporter work to resolve individual requests. Saving agent code/config does not export usage history. |
| DSPy | Opt-in `track_usage=True`, then `Prediction.get_lm_usage()`. [Module docs][dspy]. | Export prediction/model usage explicitly. Local response-cache hits differ from provider prompt-cache tokens. |

## Delivered scope and remaining work

PR #1 is integrated locally with explicit Claude parent/subagent discovery and configuration-root isolation fixes. Gemini, Qwen, Pi, Goose, Continue, classic Cline and cache-free Roo collectors are wired through discovery, diagnostics, scans, reporting and packaging. Version 1 usage imports provide the explicit SDK/custom-export route.

Remaining work requires new evidence or a separate integration: Claude transcript accounting across additional versions and retained copies; trustworthy version provenance for cached Roo histories; Cline SDK storage; Kimi, Crush, OpenHands, Zed and Copilot CLI schemas; Aider's potentially estimated counters; framework exporters; an OTLP adapter; and authenticated connectors for Amp, Cursor and Augment. None of those capabilities is implied by the implemented parsers.

For a new local collector, wire discovery and missing-source diagnostics, schema checks, scan dispatch, transactional cache updates, reports, filters, charts, icons, Windows surfaces and documentation. The current code has agent lists in several modules; a shared registry would reduce omissions as coverage grows. This is a proposed refactor, not an existing abstraction.

## Accounting contract for additions

- Normalize fresh input, output, cache read, cache write and reasoning according to each source's inclusion rules. Record whether reasoning is included in output; preserve it as a detail when inclusive and add it only when the source proves it independent. Preserve provider totals separately. Never apply one unconditional sum across formats.
- Keep source/session/request identities, timestamp, model/provider, schema version, and whether values are deltas or cumulative snapshots. Deduplicate forks, copied history, repeated request updates and parent/child overlap.
- Preserve the distinction between provider-reported counts, source estimates, absent detail and unmeasured requests. Credits, context size and plan allowance are not token spend. New collectors expose anomalies and retain supported provider totals separately; they do not allocate missing detail to guessed token categories.
- Open agent databases read-only. Collectors write TokenLens's cache; the explicit import command also installs metadata-only exports in TokenLens's imports directory. Retain the last good snapshot on source failures. Avoid storing conversation or tool bodies.
- An explicit `home` or `TOKENLENS_HOME` must isolate discovery from inherited real-home overrides. Honor each agent's custom roots in normal discovery and diagnostics.
- Verify current and legacy fixtures, appends, truncated writes, corruption, resets, rescans, local time buckets, missing counters and subagent usage. Runtime-only exporters cannot recover usage that was never persisted.

## Evidence limits

The original PR's Python suite ran in an isolated copy: **246 tests, 42 skipped, no failures**. See the [PR review](pr-1-review.md) for that historical reproduction and test scope.

The reviewed checkout's suite completed with **362 tests run, 42 skipped, no failures** in an isolated delivery checkout. Compilation and whitespace checks passed. Another **37 GTK dashboard tests passed** on a private Broadway display. The remaining window-enlargement test requires more than Broadway's 1,024-pixel display width and fails identically on the pinned original PR. [Earlier Linux CI passed the full GUI suite under Xvfb](https://github.com/sauucee/TokenLens/actions/runs/53161153901). Earlier Windows CI also [built the packages](https://github.com/sauucee/TokenLens/actions/runs/53161153905/job/164622246743) and [passed installer, portable dashboard/tray and MSIX smoke tests](https://github.com/sauucee/TokenLens/actions/runs/53161153905/job/164622859645). New collector tests use synthetic fixtures; the linked contracts document their scope. Live editor installations and native Windows/macOS filesystems were not exercised locally for these additions.

Pinned source links identify inspected formats, not compatibility guarantees for every installed version. OpenHands, Aider, Copilot SDK and other future candidates below point to mutable branches; pin their deployed format and obtain fixtures before implementation. No authenticated usage APIs or personal agent histories were used for this inventory.

[pr1]: https://github.com/sauucee/TokenLens/pull/1
[gemini-types]: https://github.com/google-gemini/gemini-cli/blob/4b0312ccb8e66991d2d927894b1baf2eaf4c3268/packages/core/src/services/chatRecordingTypes.ts
[gemini-recorder]: https://github.com/google-gemini/gemini-cli/blob/4b0312ccb8e66991d2d927894b1baf2eaf4c3268/packages/core/src/services/chatRecordingService.ts
[gemini-storage]: https://github.com/google-gemini/gemini-cli/blob/4b0312ccb8e66991d2d927894b1baf2eaf4c3268/packages/core/src/config/storage.ts
[qwen-storage]: https://github.com/QwenLM/qwen-code/blob/b2c0c5dd36a6f49433df46afdcd824aec69ec7ce/packages/core/src/config/storage.ts
[qwen-recorder]: https://github.com/QwenLM/qwen-code/blob/b2c0c5dd36a6f49433df46afdcd824aec69ec7ce/packages/core/src/services/chatRecordingService.ts
[pi-sessions]: https://github.com/badlogic/pi-mono/blob/1b2b86ba26ee0624c9538c14824562798e45b07b/packages/coding-agent/src/core/session-manager.ts
[pi-types]: https://github.com/badlogic/pi-mono/blob/1b2b86ba26ee0624c9538c14824562798e45b07b/packages/ai/src/types.ts
[goose]: https://github.com/block/goose/blob/9bbd8136fd893031fddde06e3b11a19f8c8e0c77/crates/goose/src/session/session_manager.rs
[kimi-sessions]: https://github.com/MoonshotAI/kimi-cli/blob/9ab1286b8fe4e6bcd116949a27ce5e0ac3389c82/src/kimi_cli/session.py
[kimi-wire]: https://github.com/MoonshotAI/kimi-cli/blob/9ab1286b8fe4e6bcd116949a27ce5e0ac3389c82/src/kimi_cli/wire/types.py
[crush-schema]: https://github.com/charmbracelet/crush/blob/7a9360a1fa2f97482c221c8bc194081b91b9d29d/internal/db/migrations/20250424200609_initial.sql
[crush-config]: https://github.com/charmbracelet/crush/blob/7a9360a1fa2f97482c221c8bc194081b91b9d29d/internal/config/config.go
[openhands-paths]: https://github.com/OpenHands/OpenHands-CLI/blob/main/openhands_cli/locations.py
[openhands-metrics]: https://github.com/OpenHands/software-agent-sdk/blob/main/openhands-sdk/openhands/sdk/llm/utils/metrics.py
[aider-analytics]: https://github.com/Aider-AI/aider/blob/main/aider/analytics.py
[aider-coder]: https://github.com/Aider-AI/aider/blob/main/aider/coders/base_coder.py
[copilot-events]: https://github.com/microsoft/copilot-sdk/blob/main/nodejs/src/generated/session-events.ts
[amp]: https://ampcode.com/api/external
[vibe]: https://github.com/mistralai/mistral-vibe/blob/62b3b081172cc08bb6a4a74ae38aab9b51fba685/vibe/core/session/session_index.py
[continue-log]: https://github.com/continuedev/continue/blob/5522c6f44ca0ac3528b37244818fbfa39b5af470/core/data/log.ts
[continue-schema]: https://github.com/continuedev/continue/blob/5522c6f44ca0ac3528b37244818fbfa39b5af470/packages/config-yaml/src/schemas/data/tokensGenerated/v0.2.0.ts
[cline]: https://github.com/cline/cline/blob/9989d14323e87ca176c90916100e9437751b9129/apps/vscode/src/shared/getApiMetrics.ts
[cline-storage]: https://github.com/cline/cline/blob/9989d14323e87ca176c90916100e9437751b9129/apps/vscode/src/core/storage/disk.ts
[roo-metrics]: https://github.com/RooCodeInc/Roo-Code/blob/b867ec9145750d0ae1ff7f02d35406e9bf2a0b16/packages/core/src/message-utils/consolidateTokenUsage.ts
[roo-combine]: https://github.com/RooCodeInc/Roo-Code/blob/b867ec9145750d0ae1ff7f02d35406e9bf2a0b16/packages/core/src/message-utils/consolidateApiRequests.ts
[kilo]: https://github.com/Kilo-Org/kilocode
[kilo-legacy]: https://github.com/Kilo-Org/kilocode-legacy
[zed]: https://github.com/zed-industries/zed/blob/main/crates/agent/src/thread_store.rs
[vscode]: https://code.visualstudio.com/docs/agents/guides/monitoring-agents
[cursor]: https://cursor.com/docs/account/teams/admin-api
[augment]: https://docs.augmentcode.com/analytics/api-reference
[windsurf]: https://docs.windsurf.com/windsurf/accounts/analytics-api
[antigravity]: https://antigravity.google/docs/cli/commands/usage/
[trae]: https://docs.trae.ai/
[agents-sdk]: https://openai.github.io/openai-agents-python/usage/
[claude-sdk]: https://code.claude.com/docs/en/agent-sdk/cost-tracking
[langchain]: https://docs.langchain.com/oss/python/langchain/models#token-usage
[crewai]: https://docs.crewai.com/concepts/crews#crew-usage-metrics
[autogen-agents]: https://microsoft.github.io/autogen/stable/user-guide/agentchat-user-guide/tutorial/agents.html
[autogen-models]: https://microsoft.github.io/autogen/stable/reference/python/autogen_core.models.html
[pydanticai]: https://ai.pydantic.dev/api/usage/
[smolagents]: https://huggingface.co/docs/smolagents/reference/agents
[dspy]: https://github.com/stanfordnlp/dspy/blob/main/docs/docs/learn/programming/modules.md#how-do-i-track-lm-usage
