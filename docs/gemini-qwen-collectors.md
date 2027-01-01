# Gemini CLI and Qwen Code collectors

These local collectors read recorded token counters and write only TokenLens's
cache. The contracts below are pinned to Gemini CLI
`4b0312ccb8e66991d2d927894b1baf2eaf4c3268` and Qwen Code
`b2c0c5dd36a6f49433df46afdcd824aec69ec7ce`; they do not establish compatibility
with every historical or future release. Fixtures are synthetic and contain no
personal conversation history.

## Discovery

| Collector | Default files | Runtime overrides |
| --- | --- | --- |
| Gemini CLI | `~/.gemini/tmp/*/chats/**/*.jsonl` and legacy `.json`, including nested subagents | A normal `SANDBOX=sandbox-exec` runtime uses `~/.cache/.gemini`. A matching `.jsonl` takes precedence over its migrated `.json`. |
| Qwen Code | `~/.qwen/projects/*/chats/*.jsonl` | `QWEN_RUNTIME_DIR` takes precedence over `QWEN_HOME`. The chosen runtime directory is expanded and made absolute. |

An explicit `home` or `TOKENLENS_HOME` isolates both collectors from real-home
runtime overrides and uses `<home>/.gemini` or `<home>/.qwen`. Qwen's older
recorder comments mention `tmp`, but the pinned executable storage code uses
`projects`; this collector does not guess at an old `tmp` schema.

When Gemini migrates a legacy `.json` conversation to its sibling `.jsonl`, a
successful JSONL scan atomically retires the old cached snapshot and provider
totals. A failed migration scan keeps the legacy cache until a successful retry.
An incomplete trailing JSONL record defers migration and preserves that cache.
An unchanged, previously validated JSONL scan also clears leftover legacy cache
entries, including registered path aliases. Source files are never removed.

## Gemini replay and counters

Gemini JSONL is an editable conversation replay log, rather than a request
ledger. The collector reports usage in the **surviving conversation**. A
rewind or removal can lower a previously scanned total; it cannot recover all
historical spend from a legacy JSON snapshot.

Repeated message IDs replace earlier accounting fields without changing order.
Plain metadata records merge embedded messages; `$set.messages` replaces the
message collection. `$patch.removeIds` removes IDs and `$patch.orderIds` moves
selected IDs to the end, matching upstream replay. `$rewindTo` removes the
target inclusively and all later messages. A missing rewind target clears the
conversation. The pinned content/tool-result patches cannot change token
counters or model identity. Final metadata must include `sessionId` and
`projectHash`.

For each surviving `type=gemini` message with tokens:

```text
input       = max(0, tokens.input - tokens.cached) + tokens.tool
output      = tokens.output + tokens.thoughts
cache_read  = tokens.cached
cache_write = 0
reasoning   = tokens.thoughts              # already included in output
total       = input + output + cache_read + cache_write
```

Prompt input includes cached tokens. Tool-use prompt tokens are additional
input; thoughts are separate from candidates and are added to output once.
`tokens.total` is required and retained separately as an observed provider
total. Missing other counters default to zero, with `missing_token_breakdown`
when input or output is absent.

## Qwen identities, branches and provider conventions

Qwen records require a nonempty `uuid`, `sessionId` and `type`. The last record
for `(sessionId, uuid)` wins. Assistant records with `usageMetadata` count once;
usage-less, user and tool records do not add usage. Calls on abandoned branches
remain recorded spend. Records with valid `forkedFrom` provenance are inherited
copies and are excluded, with `inherited_usage_skipped`. No cross-file identity
guessing is performed. Model attribution uses `model`, then `sessionModelId`,
then `unknown`.

The recorder stores normalized Gemini-shaped `usageMetadata`, not the original
provider response. A parent-chain search finds the closest persisted
`executionContext.authType` on the same session branch; a different branch's
most recent user record cannot change that convention.

```text
input       = max(0, promptTokenCount - cachedContentTokenCount)
              + toolUsePromptTokenCount
cache_read  = cachedContentTokenCount
cache_write = 0
reasoning   = thoughtsTokenCount
total       = input + output + cache_read + cache_write
```

For native `gemini` and `vertex-ai`, output is candidates plus thoughts. For
`openai`, `openai-responses`, `qwen-oauth`, `qwen-subscription` and `anthropic`,
candidates already contain reasoning and output equals candidates.

When provider context is unavailable and thoughts are nonzero, the collector
uses `totalTokenCount - promptTokenCount - toolUsePromptTokenCount` only when
the result lies between candidates and candidates plus thoughts, the pinned
upstream reconciliation band. It flags this as `inferred_reasoning_convention`.
An inconsistent total retains candidates and flags
`unknown_reasoning_convention`. This limit is visible in scan diagnostics.

Upstream may estimate reasoning in its OpenAI adapter. Cache-creation
provenance lives in an upstream `WeakMap` and does not survive JSON recording;
undisclosed cache writes remain in input. The collector cannot reconstruct that
detail. `totalTokenCount` is required; missing counters default to zero and
missing prompt or candidates flags `missing_token_breakdown`. A total-only
record therefore has zero canonical token counters, one event, and its
observed provider total retained separately. It is not an allocated estimate.

## Provider totals, validation and cache safety

Daily, hourly and minute rollups all use the canonical sum of the first four
counters. Reasoning is a detail already included in output, not another
addition to total. A differing provider total flags `provider_total_mismatch`.
The `provider_usage(agent, source, event_id, provider_total)` cache table keeps
the observed total for every included usage event, with `event_id` encoded as
the JSON pair `[sessionId, messageId]`. Gemini uses message `id`; Qwen uses
`uuid`. These rows replace the previous source snapshot atomically with its
rollups. Gemini provider rows follow the surviving replay too.

Counters must be nonnegative integers; booleans are rejected. Usage records
must keep source-wide sums of every normalized counter, canonical total, event
count and observed provider total below `2**63`, including across days. A
larger source fails without replacing the last good cache; SQLite report sums
within the source therefore remain integers. Usage records
need a valid timestamp; buckets follow TokenLens's local timezone. JSONL
records are limited to 2 MiB and legacy Gemini JSON to 64 MiB. An incomplete
malformed final JSONL write without a newline is ignored with
`incomplete_tail`; complete malformed JSON, invalid accounting, and
unrecognized schemas reject the source. Parsing completes before cache
replacement, and failed replacements roll back both rollups and provider
metadata. Conversation and tool bodies are never persisted in the cache.

Both modules expose `discover(home=None)`, `missing(home=None)`,
`check(path)` / `check_schema(path)`, and `scan(cache, path, progress=None)`.
Discovery returns paths; the shared discovery dispatcher labels agents.

## Evidence and verification

The pinned [Gemini recorder][gemini-recorder], [recording types][gemini-types]
and [storage implementation][gemini-storage] establish replay and paths. The
pinned [Qwen recorder][qwen-recorder], [storage implementation][qwen-storage],
[OpenAI converter][qwen-openai], [Anthropic usage adapter][qwen-anthropic] and
[usage reconciliation helper][qwen-usage] establish its recorded counters and
provider conventions.

Run the focused synthetic suite with:

```sh
python -m unittest tests.test_gemini tests.test_qwen
```

It covers normal/custom/isolated discovery, nested Gemini files, replay and
rewind, Qwen branch context and copied history, provider discrepancies,
total-only records, time buckets, idempotent rescans, privacy, truncated writes,
invalid and oversized records, and atomic rollback of provider metadata with
rollups. It does not exercise a live Gemini/Qwen installation or live Windows
filesystems.

[gemini-recorder]: https://github.com/google-gemini/gemini-cli/blob/4b0312ccb8e66991d2d927894b1baf2eaf4c3268/packages/core/src/services/chatRecordingService.ts
[gemini-types]: https://github.com/google-gemini/gemini-cli/blob/4b0312ccb8e66991d2d927894b1baf2eaf4c3268/packages/core/src/services/chatRecordingTypes.ts
[gemini-storage]: https://github.com/google-gemini/gemini-cli/blob/4b0312ccb8e66991d2d927894b1baf2eaf4c3268/packages/core/src/config/storage.ts
[qwen-recorder]: https://github.com/QwenLM/qwen-code/blob/b2c0c5dd36a6f49433df46afdcd824aec69ec7ce/packages/core/src/services/chatRecordingService.ts
[qwen-storage]: https://github.com/QwenLM/qwen-code/blob/b2c0c5dd36a6f49433df46afdcd824aec69ec7ce/packages/core/src/config/storage.ts
[qwen-openai]: https://github.com/QwenLM/qwen-code/blob/b2c0c5dd36a6f49433df46afdcd824aec69ec7ce/packages/core/src/core/openaiContentGenerator/converter.ts
[qwen-anthropic]: https://github.com/QwenLM/qwen-code/blob/b2c0c5dd36a6f49433df46afdcd824aec69ec7ce/packages/core/src/core/anthropicContentGenerator/usage.ts
[qwen-usage]: https://github.com/QwenLM/qwen-code/blob/b2c0c5dd36a6f49433df46afdcd824aec69ec7ce/packages/core/src/telemetry/gen-ai-usage.ts
