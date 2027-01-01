# TokenLens — FINDINGS (agent database accounting)

Date: 2026-12-23 · Scope v1: Hermes, OpenCode, ZCode · Python stdlib only
Method: every database opened read-only (`mode=ro`, busy_timeout 2000 ms). Only schema,
row counts, token columns, ids and timestamps were read. Prompt/message bodies, auth
tables and keys were never selected. Evidence = probe scripts in `tools/`
(`inspect_db.py`, `probe_accounting{,2,3,4,5}.py`), all rerunnable.

## Paths found (verified, not assumed)

| Agent    | Path                                          | Size   | Notes |
|----------|-----------------------------------------------|--------|-------|
| hermes   | `~/.hermes/state.db`                          | 921 MB | WAL, **live** (gateway writes while we read); sessions=795, session_model_usage=1170, messages=104622 |
| hermes   | `~/.hermes/profiles/*/state.db`               | —      | **none exist** (profiles/ contains only a `.deleted` marker) |
| zcode    | `~/.zcode/cli/db/db.sqlite`                   | 562 MB | WAL; model_usage=14792, session=276, turn_usage=884 |
| opencode | `~/.local/share/opencode/opencode.db`         | 254 MB | WAL, dormant since Dec 8; session_v2=164 |
| opencode | `~/.local/share/opencode/opencode-.db`        | 2.4 MB | **old leftover** (Nov 2): old schema, table `session`, 1 session (784,893 input tokens, 2026-11-02), zero id overlap with session_v2 → included as a separate legacy source |
| opencode | `~/.config/opencode/*.db`                     | —      | none (config JSON only) |

Timestamp units: hermes = epoch **seconds** (REAL); zcode & opencode = epoch **millis** (INTEGER).
All day bucketing converts to **local** dates (+06).

## 1. Hermes — source: `session_model_usage` (the ledger)

Each row is an **append-only delta batch** for one (session_id, model): e.g. session
`20261104_003909_4100e18a` has two claude-sonnet-4-6 rows 1 s apart (11310/100 then
225/10, each api_call_count=1) — deltas, not cumulative snapshots. Summing rows is correct.

Counters (all present, 0 NULLs in 1170 rows): `input_tokens`, `output_tokens`,
`cache_read_tokens`, `cache_write_tokens`, `reasoning_tokens`.

- **input is NET (excludes cache read AND cache write).** No subtraction needed. Proof:
  - Source: `hermes-agent/agent/usage_pricing.py:737-741` (`normalize_usage`) —
    "Codex/Chat totals INCLUDE cached tokens, so the cache buckets are subtracted back
    out": stored `input_tokens = prompt_total − cache_read − cache_write` (Anthropic shape
    reports uncached input directly).
  - Data: 526 sessions with `cache_read_tokens > input_tokens` and 215 with
    `cache_write_tokens > input_tokens` — impossible if input were gross.
- **reasoning is a SUBSET of output** (output-side detail fields:
  `output_tokens_details.reasoning_tokens` / `completion_tokens_details.reasoning_tokens` /
  `thinking_tokens`). Proof: 0 of 1170 ledger rows (and 0 of 795 sessions) have
  reasoning > output. → reported separately, **never added** to totals.
- **total = input + output + cache_read + cache_write.**
- Day attribution: per-row `last_seen` date (epoch s → local). Batch spans: avg 1.8 h,
  max 4.1 d, 234/1170 rows > 1 h → long batches land on their completion date
  (documented approximation; affects day split, not session totals).
- **Why not the `sessions` table:** 224 *settled* (ended > 1 h ago) sessions have
  `sessions.input_tokens` < ledger sum — always the same direction (sessions smaller,
  e.g. `local-6b11e6a5…`: 249,945 vs 715,131 input). The sessions row is a
  denormalized aggregate that drifts (resets/flush); the ledger is the raw per-call
  record. On the proof session `local-e6dafb7b…` (ended 2026-12-16) **both agree
  exactly**: 241570 / 34794 / 4154624 / 0 / 19460.
- **Why not `messages.token_count`:** single counter, no input/output/cache breakdown.
  Not used. `messages.content` etc. never read.
- 70 sessions use >1 model → the ledger gives the true per-model split
  (`sessions.model` would misattribute).

**Status: collector GO.**

## 2. ZCode — source: `model_usage` (per-request rows)

One row per API call: `input_tokens`, `output_tokens`, `reasoning_tokens`,
`cache_creation_input_tokens`, `cache_read_input_tokens`, `provider_total_tokens`,
`computed_total_tokens`, `session_id`, `model_id`, `started_at`/`completed_at` (epoch ms),
`status`. 0 NULLs in 14792 rows. `attempt_index` = 0 everywhere (no retry rows today;
formula tolerates them — every row is one call's usage).

- **input is GROSS (includes cache read).** → TokenLens **subtracts**:
  `net_input = input_tokens − cache_read_input_tokens` (per row, clamped at 0). Proof:
  - **10733 / 10733** rows with cache_read > 0 satisfy
    `provider_total_tokens == input_tokens + output_tokens`; **0** rows satisfy the net
    equation `provider_total == input + output + cache_read`.
  - Example row: input=104061, cache_read=103804, output=434, provider_total=104495.
  - 0 rows have cache_read > input (consistent, clamp never fires today).
- **cache_creation:** 0 across all 14792 rows → mapped to our `cache_write` column and
  reported, but **not subtracted** from input (inclusion unproven while always zero).
  If it ever becomes non-zero, re-verify with the provider_total identity.
- **reasoning ⊆ output** (never added): 0 rows reasoning > output; all 6309 rows with
  reasoning > 0 satisfy provider_total == input + output.
- **total = net_input + cache_read + cache_write + output** (= gross input + output
  = provider_total where present; 14449/14792 rows — the rest are cancelled/error with
  provider_total NULL and **zero tokens**: 126 cancelled + 137 error rows, all 0/0).
- **Why not `turn_usage`:** incomplete — its input sum is 3,398,804,211 vs the ledger's
  3,576,655,676 (177.9 M missing, ~5%); per-session: `sess_73aeec9b…` 5,216,428 vs
  5,221,249. The ledger is the complete record.
- Day attribution: per-row `started_at` (epoch ms → local date). **Exact** per request.
- Subagent sessions (`sess_subagent_agent_…`) are included — real consumption.

**Status: collector GO (with the documented subtraction).**

## 3. OpenCode — sources: `session_v2` (+ legacy `session` in `opencode-.db`)

Session-cumulative store (164 rows; 0 NULL counters): `tokens_input`, `tokens_output`,
`tokens_reasoning`, `tokens_cache_read`, `tokens_cache_write`, `model` (JSON
`{"id":…,"providerID":…}`; 15 NULL → `(unknown)`), `time_created`/`time_updated` (epoch ms).
`time_archived` is NULL for all 164 rows → finished-ness cannot be detected from it.

- **All five counters are independent — no subtraction, total = sum of all 5.** Proof:
  - input excludes cache_read: 129 rows with `tokens_cache_read > tokens_input`.
  - cache_write independent of input: 16 rows with cache_write > 0, e.g. input=11,078
    vs cache_write=1,080,747.
  - reasoning is **not** a subset of output (89 rows reasoning > output), not of input
    (11 rows), not of input+output (7 rows) → it must be added, unlike Hermes/ZCode.
- `cost` column exists but is **ignored** (no dollar cost anywhere in TokenLens).
- **Day attribution needs delta tracking** (cumulative store, no per-day history):
  the cache keeps last-seen counters per (session, model); each scan adds
  `delta = max(0, now − seen)` to the usage row for `date(time_updated)`; a session's
  **first sight** attributes its full cumulative to `date(time_created)`. Counter
  decreases (resets) clamp to 0 and are counted as anomalies. Session totals therefore
  always equal the current cumulative (proof-verifiable with one SQL row).
- Legacy `opencode-.db`: same five columns in table `session`, same JSON model shape
  (verified), 1 session, no id overlap → scanned as its own source with the same rules.
- **Never read:** `session_message.data`, `session_part.data`, `session_search.*`
  (message-body-adjacent), and `account`/`control_account`/`credential` tables — their
  "*token*" columns are **auth tokens**, not usage. Excluded by design.

**Status: collector GO.**

## 4. Codex rollout accounting

Codex writes JSONL files beneath the active and archived session directories.
The first session_meta record identifies the thread. A fork may also contain its
parent’s header. A child may share a parent session_id while retaining its own id.
The next turn_context supplies a model label for subsequent token events.

Each event_msg of type token_count can contain an info object with cumulative
and per-request counters. Equal consecutive totals are refreshes. TokenLens
attributes the difference to the event’s local minute. For a fork or resumed
subagent with inherited history the first last_token_usage is the attributable
request. If that field is absent the first snapshot establishes the baseline.
Resumed subagents can have a parent_thread_id and a positive
subagent_history_start_ordinal without a forked_from_id. A parent ID alone
does not imply inherited counters. Missing usage and incomplete lines are ignored.
Files are revisited when their size or modification time changes. The inventory
version also triggers a one-time rebuild of Codex usage after an accounting change.

Cache version 3 adds a per-file checkpoint for append-only updates. It preserves
the last model, fork flag and cumulative counters at the recorded byte offset.
The scanner checks the file identity and samples the first and last 4 KiB of
the old prefix before resuming. A missing checkpoint, partial final line,
shorter file or failed boundary check triggers a full read of that file.
An edit entirely inside the old prefix followed by an append can escape those
samples. Use a full rescan after manually editing the logs. Updates to the
checkpoint, minute, hour and day buckets share a single transaction.

The total is gross input plus output. Fresh input is input less cached input and
cache writes. Reasoning is already included in output. The regression tests cover
both fork shapes, archived copies, duplicate snapshots, resets and partial writes.

## Total formulas (verified from source fields — not guessed)

Canonical counters per agent: `input` (net), `output`, `cache_read`,
`cache_write`, `reasoning`. What TokenLens sums, and the verification behind
each:

- **hermes: `total = input + output + cache_read + cache_write`** —
  `reasoning` NOT added (subset of output).
  Source: `hermes-agent/agent/usage_pricing.py:743-750` (`normalize_usage`)
  reads reasoning exclusively from **output-side** detail fields:
  `output_tokens_details.reasoning_tokens` (Responses API),
  `completion_tokens_details.reasoning_tokens` (Chat Completions),
  `output_tokens_details.thinking_tokens` (Anthropic) — code comment:
  "Hidden thinking dominates output spend on reasoning models, so read all
  three." Data: 0 of 1177 ledger rows have reasoning > output.
- **zcode: `total = (input − cache_read) + cache_read + cache_write + output`
  (= gross input + output)** — `reasoning` NOT added (subset of output).
  Verification: no readable CLI source on disk (compiled binary; the
  `rollout/model-io-*` logs contain request bodies and were never read), so
  the verification is the DB identities: `provider_total == input + output`
  for **10733/10733** cache rows and all **6309** reasoning>0 rows; **0** rows
  with reasoning > output. Consistent with the OpenAI-compatible usage shape
  (reasoning lives in `completion_tokens_details`, i.e. inside output).
- **opencode: `total = input + output + reasoning + cache_read + cache_write`** —
  `reasoning` IS added (independent counter).
  Verification: compiled binary (no local source), so the verification is the
  stored schema + violation rows: `tokens_reasoning` is a separate `session_v2`
  column; **7** rows have reasoning > input+output, **89** reasoning > output,
  **11** reasoning > input — a subset relation is arithmetically impossible
  for those rows, so the five counters are independent and all five are summed.

## 5. Claude Code — source: `~/.claude/projects/*/*.jsonl` transcripts

Per-request usage on `type: "assistant"` lines:

```json
{"type":"assistant","sessionId":"…","timestamp":"2026-12-23T21:19:04.298Z",
 "requestedModel":"…","message":{"model":"…","usage":{…}}}
```

| usage key | maps to | note |
|---|---|---|
| `input_tokens` | input | NET of cache — not subtracted |
| `output_tokens` | output | |
| `cache_read_input_tokens` | cache_read | |
| `cache_creation_input_tokens` | cache_write | when the granular keys are absent |
| `claude_cache_creation_1_h_tokens` + `claude_cache_creation_5_m_tokens` | cache_write | summed; some proxies emit these alongside a zeroed `cache_creation_input_tokens` |
| `output_tokens_details.reasoning_tokens` | reasoning | recorded, **never added** to total |

- Day attribution: assistant line timestamp (ISO-8601, converted to local time).
- Session id: top-level `sessionId` (fallback `session_id`); model: `message.model`
  (fallback top-level `requestedModel`).
- Lines whose usage totals zero are skipped (a transcript has many: an
  assistant line is written before its usage is filled in).
- Compaction: Claude Code rewrites old transcripts, so compacted requests are
  physically gone. A stateless replace then drops those days from the cache —
  documented, same stance as Codex's deleted logs.
- Observed on this machine (4 transcripts): 88 counted events, 153 usage-bearing
  assistant lines in the largest transcript, 84 aggregated rows after zero-total
  lines are skipped.

## 6. DeepSeek Harness — source: `~/.dsh/sessions/*/*/session.v*.jsonl.zstd`

A single zstd frame of JSONL, each line `{type, seq, time (epoch ms), data}`.

| line type | carries |
|---|---|
| `session` | top-level `id`, `createdAt`, `cwd`, `version` |
| `assistant/message` | `data.usage` = {`inputTokens`, `outputTokens`, `cacheReadTokens`, `cacheWriteTokens`, `totalTokens`} |
| `request/header` | `data.header.config` = {`provider`, `model`, …} |
| `model/selection` | `data` = {`provider`, `model`} |
| `assistant/attempt`, `llm/retry`, `session/title-llm-request` | no countable usage (title generation records no token counters) |

- `inputTokens` is NET; cache read/write are separate counters; **no reasoning
  counter exists** (reasoning is inside output).
- Total is the sum of the four counters. `totalTokens` is recorded but if it
  disagrees with the sum, the sum wins and a `total_mismatch` anomaly is bumped.
- The model is **not** on the message: walk lines in `seq` order and let
  `request/header.config.model` / `model/selection.model` set the current model;
  attribute each usage event to the last seen value, `(unknown)` if none.
- Day attribution: `assistant/message` line `time` (epoch ms).
- Only zstd files under `sessions/` are source data; `storages/`,
  `cache/session-search/*.sqlite`, attachments and skills are ignored.
- zstd support: `compression.zstd` (Python 3.14+) or the `zstandard` package,
  imported lazily; neither available → `SchemaError` for that source only.
- Observed on this machine (10 sessions): 71 counted events, 6 models across
  three days (2026-12-28 → 12-30).

## 7. Cross-agent identity checks (measured, not assumed)

For both new agents on real data: `total == input + output + cache_read +
cache_write` on every row (0 violations), and the sum of the daily `usage` rows
equals the `usage_hour` and `usage_minute` bucket sums exactly. Claude's
reasoning column never exceeds output (0 rows), consistent with reasoning being
a subset of output.

## Cross-agent summary

| Agent    | Source (table)            | input        | output      | cache_read | cache_write        | reasoning   | total (what TokenLens sums) |
|----------|---------------------------|--------------|-------------|------------|--------------------|-------------|-----------------------------|
| hermes   | `session_model_usage`     | net (proof: source + 526 rows) | incl. reasoning | separate | separate (215 rows prove exclusion) | ⊆ output (0 violations) | in + out + cr + cw |
| zcode    | `model_usage`             | **gross → subtract cache_read** (10733/10733 identity) | incl. reasoning | separate | = cache_creation (always 0 today) | ⊆ output (0 violations) | net_in + cr + cw + out |
| opencode | `session_v2` / `session`  | net (129 rows prove) | excl. reasoning (89 rows prove) | separate (129 rows prove) | independent (16 rows prove) | **independent** (7 rows prove) | in + out + reasoning + cr + cw |

The table above documents the original three SQLite collectors. Codex uses the
rollout accounting described in section 4.

## Scope of the original database investigation

- Agent DBs: read-only (`mode=ro`), busy_timeout 2000 ms, WAL-safe against the live
  gateway. The only writable file TokenLens creates is its own cache
  (`~/tokenlens/.cache/tokenlens.db`, gitignored).
- Streaming row iteration (`fetchmany`), sample/proof queries capped at LIMIT ≤ 20,
  no database ever loaded into RAM (aggregates only).
- No network, no installs, no API keys, no dollar costs, no GUI.
