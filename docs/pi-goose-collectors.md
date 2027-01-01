# Pi and Goose collector contracts

These local collectors were implemented against pinned upstream source, with
synthetic fixtures. They do not query provider usage APIs or read message bodies
into the TokenLens cache.

| Collector | Upstream revision | Format evidence |
| --- | --- | --- |
| Pi | `badlogic/pi-mono@1b2b86ba26ee0624c9538c14824562798e45b07b` | `packages/coding-agent/src/core/session-manager.ts`, `core/settings-manager.ts`, `main.ts`, `utils/paths.ts`; `packages/ai/src/types.ts` and `api/anthropic-messages.ts` |
| Goose | `block/goose@9bbd8136fd893031fddde06e3b11a19f8c8e0c77` | `crates/goose/src/session/session_manager.rs` schema 18; `crates/goose/src/config/paths.rs`; `crates/oi-kit-provider-types/src/conversation/token_usage.rs`; pinned `etcetera` 0.11.0 |

## Pi

The source is one recursive sessions directory. Its path is selected in this
order:

1. `PI_CODING_AGENT_SESSION_DIR`.
2. Global `sessionDir` in `<agent-dir>/settings.json`.
3. `<agent-dir>/sessions`, where the agent directory is
   `PI_CODING_AGENT_DIR` or `~/.pi/agent`.

An explicit `home` argument or `TOKENLENS_HOME` suppresses both inherited Pi
environment overrides. Global settings are then read only inside that selected
home. Leading `~` or `~/` uses the selected home. Relative paths resolve against
the current directory. The settings reader accepts a UTF-8 BOM, bounds its read
to 2 MiB, and falls back to the default for missing, unreadable, malformed or
oversized settings. It does not search project settings.

`discover(..., read_settings=False)` and `missing(..., read_settings=False)`
provide metadata-only discovery for status paths that must not open files.
They retain environment/default path handling and skip the global setting.
Previously cached custom sources can still be checked by their registered path.

The inventory contains nonhidden `*.jsonl` files, recursively, excluding symlink
files and nested symlink directories. Session headers must identify a session
and use version 1, 2 or 3. A future, invalid or empty session header fails the
whole scan rather than replacing cached history with partial results.

Usage includes assistant messages, compaction summaries, branch summaries and
auxiliary `usage` entries. All persisted branches are counted; selecting a
different active branch does not undo provider usage. Pi input is already net
of cache reads and writes:

```text
total = input + output + cacheRead + cacheWrite
```

`reasoning` is a subset of output; `cacheWrite1h` is a subset of cache writes.
Neither is added again. Compaction and branch summaries inherit the latest
model change or assistant model when they do not carry a model themselves.
Missing model attribution stays `(unknown)`.

A Pi fork copies prior entries into another session file. The collector builds
an ancestry graph from headers inside the selected source and scans ancestors
before descendants. It deduplicates an entry only within that ancestry family
using its ID, parent ID, type, usage kind, timestamp, model and token counters.
Parent IDs resolve through label entries: Pi's branched-session operation
removes labels and re-chains the copied path, which does not create new usage.
Short entry IDs reused in unrelated sessions, or reused with different counters,
remain separate calls. Copies are attributed to the earliest available ancestor
that contains them. Orphan siblings sharing the same parent path form one
family; the external parent is never opened. An ancestry cycle fails safely.

Older entries without IDs remain separate and receive a `missing_entry_id`
diagnostic. Their copied fork usage can therefore overcount; the collector does
not invent an identity that could discard unrelated calls.

The reader bounds each JSONL record to 2 MiB, skips an oversized or malformed
record with a diagnostic, and continues on the next line. It reads at most the
inventoried file size, detects replacement or shortening, and retries fresh on
the next scan. A completed former partial tail and a truncated or rewritten
session are recovered by replacing the source's prior buckets.

## Goose

Goose reads only the `usage_ledger` table from `sessions.db`. The required
columns are `session_id`, `created_timestamp`, `model`, `input_tokens`,
`output_tokens`, `cache_read_tokens` and `cache_write_tokens`. Compaction ledger
rows are included. Session aggregates are never a fallback: they duplicate
ledger spend and cannot recover individual request timing reliably. A database
without the ledger or required columns is reported as unsupported.

The default path is:

| Platform | Path |
| --- | --- |
| Linux and macOS | `$XDG_DATA_HOME/goose/sessions/sessions.db`, or `~/.local/share/goose/sessions/sessions.db` |
| Windows | `%APPDATA%/Block/goose/data/sessions/sessions.db`, or `~/AppData/Roaming/Block/goose/data/sessions/sessions.db` |

An absolute `GOOSE_PATH_ROOT` selects
`<root>/data/sessions/sessions.db`. Relative values, including an unexpanded
`~`, are ignored, matching the pinned Goose path resolver. Explicit `home` or
`TOKENLENS_HOME` suppresses Goose, XDG and APPDATA overrides. The macOS default
uses XDG because the pinned Goose dependency selects that strategy there.

Goose input includes both cache subsets. TokenLens normalizes it as:

```text
input_net = max(0, input_tokens - cache_read_tokens - cache_write_tokens)
total = input_net + output_tokens + cache_read_tokens + cache_write_tokens
reasoning = 0
```

The ledger timestamp is epoch seconds, not milliseconds. The collector ignores
the optional upstream total rather than adding overlapping values. It opens
the source with SQLite `mode=ro`, uses one read transaction and closes the
connection even when validation or scanning fails. It never creates a missing
source database.

## Shared replacement and validation behavior

Both collectors replace all prior daily, hourly and minute buckets for one
source in a transaction, using bounded aggregation batches. A late read or
callback failure rolls back every batch. Rescanning unchanged data is
idempotent; deleting events removes their previous contribution. An existing
empty Pi directory or Goose ledger authoritatively clears prior usage. A missing
or unreadable source raises and preserves its cached contribution. Shared CLI
source registration determines how unavailable sources are presented.

Buckets use local wall time. Invalid timestamps are skipped and diagnosed.
Counters must be integers with magnitude below `2**60`; invalid values skip
the event. Null counters become zero with a diagnostic; negative counters are
clamped with a diagnostic. Goose additionally diagnoses cache subsets exceeding
gross input. `ScanStats.rows` counts candidate usage records, including invalid
and duplicate records; cached `events` counts accepted, deduplicated calls.
Each accepted source's cumulative counters, canonical total and event count
must stay below `2**63`, across all days and aggregation batches. A larger
source fails the entire replacement and preserves the last good cache, keeping
SQLite's per-source report sums as integers.

Validation on January 1, 2027:

```bash
python -W error::ResourceWarning -m unittest tests.test_pi tests.test_goose
```

Result: 21 tests passed. Cases cover accounting, custom roots and home isolation,
global Pi settings and metadata-only discovery, fork identities and collisions,
outside-root parents, local midnight, malformed/oversized JSONL records,
rewrites, source loss, source immutability, schema rejection, idempotency and
rollback after a first batch. These are synthetic, pinned-format tests; live
Windows/macOS filesystem behavior and future upstream formats were not tested.
