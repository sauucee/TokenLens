# SDK and custom usage-event imports

TokenLens 1.2.0 accepts version 1 metadata-only JSONL exports from SDKs and custom
harnesses. An application must write the export explicitly; TokenLens does not
instrument SDKs, receive OTLP, or reconstruct usage that was never saved. The
implementation is [tl/usage_import.py](../tl/usage_import.py).

## Import a file

```sh
./tokenlens import usage.jsonl
./tokenlens doctor
./tokenlens sessions --limit 20
```

On Windows use `tokenlens-cli.exe` from the [1.2.0 packages](https://github.com/sauucee/TokenLens/releases/tag/v1.2.0).
Version 1.1.0 predates this importer; upgrade before importing usage.

The command validates the incoming file, existing imports and their combined
report buckets before installing a canonical copy atomically. It then scans
the imports directory. Installed files have SHA-256 filenames. Repeating an
import does not add the same event twice. No provider authentication is needed.

Default import locations are:

| Environment | Directory |
| --- | --- |
| Linux/macOS | `~/.local/share/tokenlens/imports` |
| Windows | `%LOCALAPPDATA%/TokenLens/imports` |
| Explicit override | `TOKENLENS_IMPORT_DIR` |

`TOKENLENS_IMPORT_DIR` expands `~` and resolves relative paths against the
current directory. An explicit collector `home` or `TOKENLENS_HOME` ignores
that override and uses `<home>/.local/share/tokenlens/imports`, including on
Windows. Use a separate `TOKENLENS_CACHE` for isolated testing.

## Version 1 record

Each nonblank line is one JSON object representing **one final request's
available usage counters**. Do not emit streaming chunks, intermediate updates,
cumulative run/session snapshots, or both parent aggregates and their child
requests. Convert those formats into independent request events in the exporter.

The following object is formatted across lines for readability; a JSONL file
must place it on one line:

```json
{
  "schema_version": 1,
  "event_id": "req-1",
  "harness": "my-agent",
  "session_id": "session-1",
  "model": "model-1",
  "timestamp": "2026-12-01T12:34:56Z",
  "input_includes_cache": true,
  "output_includes_reasoning": false,
  "usage": {
    "input_tokens": 100,
    "output_tokens": 20,
    "cache_read_tokens": 30,
    "cache_write_tokens": 10,
    "reasoning_tokens": 5,
    "provider_total_tokens": 127
  }
}
```

All shown fields are required. Extra fields and duplicate JSON keys are rejected
at both the event and `usage` levels; do not include prompts, messages, responses,
tool output, API keys or arbitrary application data. The importer stores
identifiers, model, time, accounting flags and counters.

| Field | Contract |
| --- | --- |
| `schema_version` | Integer `1`; booleans are invalid. |
| `event_id` | Stable nonempty request identity; do not generate a new ID on re-export. |
| `harness` | Lowercase slug matching `[a-z0-9][a-z0-9._-]{0,63}`. |
| `session_id`, `model` | Nonempty strings. Use an explicit unknown label if the source has no value. |
| `timestamp` | ISO 8601 date/time with a timezone; canonicalized to UTC and bucketed in local reporting time. |
| `input_includes_cache` | Boolean describing whether input already contains both cache subsets. |
| `output_includes_reasoning` | Boolean describing whether output already contains reasoning. |
| Every `usage` counter | Nonnegative integer below `2**63`, or `null` if unmeasured. Booleans and fractional values are invalid. |

Identity, session, model and timestamp strings must contain nonwhitespace
characters and are limited to 1,024 characters each. Lines are limited to
2 MiB. Blank lines are ignored; an imported file must contain at least one
event.

## Counter normalization

The four displayed categories are fresh input, output, cache read and cache
write. Reasoning is a detail within normalized output. For the example:

```text
fresh input = 100 - 30 - 10 = 60
output      = 20 + 5       = 25
cache read  = 30
cache write = 10
reasoning   = 5            # already included in normalized output
total       = 60 + 25 + 30 + 10 = 125
```

When `input_includes_cache` is true and input is measured, both cache counters
must be measured and their sum cannot exceed input. When
`output_includes_reasoning` is true and both counters are measured, reasoning
cannot exceed output. When the flag is false, measured reasoning is added to
output once. If output is unmeasured, measured reasoning supplies a lower bound
for normalized output under either flag. Normalized totals, daily, hourly and
minute aggregates, and source-wide all-time counter sums must remain below
`2**63`.

`provider_total_tokens` is preserved separately in import metadata. It is not
added to the normalized total or allocated to missing categories. A provider
total may use a different accounting convention, as the example deliberately
shows.

Use `null` for unavailable detail rather than asserting a measured zero. The
reporting rollup substitutes zero for an unavailable category and diagnoses
the event as incomplete; `doctor` exposes incomplete-event counts and the
`import_events` cache table retains the missing-counter names. Such a total
can be a lower bound. Even an unavailable provider total is retained as
unmeasured metadata.

## Identity, conflicts and recovery

`(harness, event_id)` is unique across the whole import directory, including
nested files. Identical copies count once. The same identity with different
metadata or counters is a conflict and rejects the source; do not reuse a
request ID for a correction or a later request. Timestamps are compared in
their canonical UTC representation. Session IDs appear in reports as
`<harness>:<session_id>` under the **SDK / custom** agent (`sdk` internally).

The directory scan includes nonhidden regular `*.jsonl` files recursively;
symlink files and nested symlink directories are excluded. Parsing and
deduplication finish before cache replacement. Invalid input or a failed scan
preserves the last successful cache snapshot. Validation failures leave the
installed exports unchanged. If installation succeeds but the cache scan fails,
the installed file remains available for a later `tokenlens scan` retry. A valid
empty directory clears the prior imported snapshot. To remove exported history,
remove its installed files and rescan; keep a backup if that history cannot be
regenerated.

Imports do not deduplicate against native collectors or another independently
instrumented harness. Exporting the same provider call through both routes
will count it twice. Choose one route for each request, and make that choice
in the exporter.

Tests use synthetic request events and temporary directories:

```sh
python3 -m unittest tests.test_usage_import tests.test_import_cli
```
