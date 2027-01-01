# Continue, Cline and Roo local collectors

These collectors read saved usage counters. They do not connect to provider
accounts, query editor telemetry, or estimate tokens from conversation text.
Only usage metadata reaches the TokenLens cache. The fixtures in
`tests/test_editors.py` are synthetic.

## Discovery

Continue uses `~/.continue/dev_data/*/tokensGenerated.jsonl`. Its native
`CONTINUE_GLOBAL_DIR` override replaces `~/.continue`. The legacy
`dev_data/tokens_generated.jsonl` path is discovered so unsupported untimed
logs can be diagnosed.

Cline and Roo use `User/globalStorage/<extension>/tasks/*/ui_messages.json`:

| Collector | Extension storage ID | TokenLens override |
| --- | --- | --- |
| Cline | `saoudrizwan.claude-dev` | `TOKENLENS_CLINE_DIR` |
| Roo | `rooveterinaryinc.roo-cline` | `TOKENLENS_ROO_DIR` |

The search includes default and named VS Code profiles under Code, Code
Insiders, VSCodium, Code OSS, Cursor and Windsurf. It checks Linux
`~/.config`, macOS `~/Library/Application Support` and Windows
`~/AppData/Roaming`, respecting `XDG_CONFIG_HOME` and `APPDATA` when present.
It also checks `~/.vscode-server/data/User` and
`~/.vscode-server-insiders/data/User`. A TokenLens editor override can name
the extension storage directory, its `tasks` directory, or one task
directory. Paths resolving to the same file are counted once per collector.

An explicit `home` argument or nonempty `TOKENLENS_HOME` isolates discovery:
all paths are derived from that home and inherited application overrides
are ignored. The collectors do not search another machine's remote disk.
Run TokenLens where the extension's files are stored.

## Continue contract

The supported format is `tokensGenerated` schema `0.2.0`, pinned to
Continue commit `5522c6f44ca0ac3528b37244818fbfa39b5af470`. Each row is an
additive event, including two otherwise identical rows:

```text
input       = promptTokens
output      = generatedTokens
cache_read  = 0
cache_write = 0
reasoning   = 0
total       = input + output
```

The source has no session identity or cache/reasoning breakdown. The model
comes from `model`; session is `(unknown)`. `selectedProfileId` is an editor
configuration profile and is never treated as a conversation. A valid
timezone-aware ISO `timestamp` and both token fields are required.

Schema `0.1.0` lacks timestamps and is unsupported. TokenLens does not assign
it the scan time or file modification time. Unknown schema versions are
also unsupported. Discovery of a Continue install does not guarantee that
the configured data logging destination produces this local file.

Evidence: [logging implementation][continue-log], [paths][continue-paths],
[0.2.0 schema][continue-schema], and [0.1.0 schema][continue-legacy].

## Cline contract

The saved UI-message contract is pinned to Cline `4.1.30`, commit
`9989d14323e87ca176c90916100e9437751b9129`. Its accounting fields are
disjoint buckets:

```text
input       = tokensIn
output      = tokensOut
cache_read  = cacheReads
cache_write = cacheWrites
reasoning   = 0
total       = input + output + cache_read + cache_write
```

The SDK-to-UI translator explicitly removes cache reads and writes from
gross SDK input before populating `tokensIn`. Missing optional token fields
default to zero.

The collector follows the UI accounting path: `api_req_started` is merged
with its next `api_req_finished`, and finish fields override start fields.
Only the merged start counts; it retains its original timestamp and
`modelInfo.modelId`. An invalid start payload cannot acquire a finish's
usage. If multiple stored representations share a message kind and
timestamp, the highest `seq`, then the last representation, wins. Equal
usage on distinct messages remains additive. Task-directory names supply
session identity; unknown models remain `(unknown)`.

`deleted_api_reqs` aggregates count alongside surviving request rows. No
separate task-history total is imported, so it cannot overlap these rows.
Deleted aggregates no longer contain the requests' original time/model:
they appear under day `(unknown)` and contribute no hourly or minute
activity. `subagent_usage` batches count once; `subagent` status rows do not
count. The SDK's subagent batches do not retain a reliable cache/model
breakdown, so those details cannot be recovered.

This integration covers persisted `ui_messages.json` files. Cline's newer
SDK session store can render equivalent UI messages dynamically; reading
that separate store is outside this collector's contract. Current Cline
activity without a saved UI-message file will not be discovered here.

Evidence: [accounting][cline-metrics], [request pairing][cline-pairing],
[SDK translation][cline-translator], and [saved task messages][cline-storage].

## Roo contract and cached-history limit

Roo support is limited to requests with zero or absent cache counters. The
current UI contract is pinned to Roo `3.53.0`, commit
`b867ec9145750d0ae1ff7f02d35406e9bf2a0b16`. Requests are additive after
pairing a finish with the most recent unmatched start. Input is `tokensIn`,
output is `tokensOut`, and total is their sum for these cache-free rows.
The task-directory name supplies session identity; model remains
`(unknown)` because the evidenced per-request format does not retain it.
Context-condensation size estimates do not count as request usage.

Cached histories are ambiguous. Roo `3.29.0` stores provider `inputTokens`
directly. Roo `3.30.0` stores `costResult.totalInputTokens`, which includes
cache reads/writes. Both persist the same usage field names and
`apiProtocol`; no per-record schema marker distinguishes the conventions.
Subtracting cache tokens unconditionally would undercount older Anthropic
histories, while adding them unconditionally would double-count newer
histories.

If any included Roo request has nonzero cache counters, the entire source
is reported as unsupported and its last successful cache snapshot is
retained. A protocol name or a recent file timestamp is insufficient to
infer the recorded convention. Supporting cached Roo histories requires
additional trustworthy version provenance.

Evidence: [current accounting][roo-metrics], [current pairing][roo-pairing],
[3.29 task writer][roo-legacy-writer], [3.30 task writer][roo-new-writer],
and [current task writer][roo-current-writer].

## Validation and recovery

Counters must be finite, nonnegative integers within SQLite's signed
64-bit range; booleans are invalid. Per-event totals obey the same bound.
Aggregated buckets and source-wide all-time counter sums exceeding that range
reject the source before cache replacement.
Timestamped events use TokenLens's local timezone for daily, hourly and
minute buckets. A missing editor timestamp retains counters under day
`(unknown)` without manufacturing hourly/minute activity.

Continue reads bounded JSONL records with a 2 MiB record limit. Malformed
or oversized rows are skipped with scan anomalies if valid events remain;
an entirely invalid or unsupported usage file rejects the source. Cline and
Roo parse the complete JSON array before replacing a source. An incomplete
array or entirely malformed accounting payloads reject the source and
preserve the last successful scan. Valid retained accounting can coexist
with reported malformed-row anomalies. Empty valid sources can replace an
old snapshot. All parsing and normalization precede cache replacement,
and rescanning the same source is idempotent.

The collector API is `discover(home=None)`, `missing(home=None)`,
`check(agent, path)` and `scan(cache, agent, path, progress=None)` for agent
names `continue`, `cline` and `roo`. Run the focused suite with:

```sh
python -m unittest tests.test_editors -v
```

The suite verifies counter contracts, pairing, mutable-message identity,
deleted/subagent handling, time buckets, ambiguous Roo rejection, repeated
scans, truncated writes, recovery, integer overflow and discovery isolation. It does not
exercise a live editor installation or native Windows filesystems.

[continue-log]: https://github.com/continuedev/continue/blob/5522c6f44ca0ac3528b37244818fbfa39b5af470/core/data/log.ts
[continue-paths]: https://github.com/continuedev/continue/blob/5522c6f44ca0ac3528b37244818fbfa39b5af470/core/util/paths.ts
[continue-schema]: https://github.com/continuedev/continue/blob/5522c6f44ca0ac3528b37244818fbfa39b5af470/packages/config-yaml/src/schemas/data/tokensGenerated/v0.2.0.ts
[continue-legacy]: https://github.com/continuedev/continue/blob/5522c6f44ca0ac3528b37244818fbfa39b5af470/packages/config-yaml/src/schemas/data/tokensGenerated/v0.1.0.ts
[cline-metrics]: https://github.com/cline/cline/blob/9989d14323e87ca176c90916100e9437751b9129/apps/vscode/src/shared/getApiMetrics.ts
[cline-pairing]: https://github.com/cline/cline/blob/9989d14323e87ca176c90916100e9437751b9129/apps/vscode/src/shared/combineApiRequests.ts
[cline-translator]: https://github.com/cline/cline/blob/9989d14323e87ca176c90916100e9437751b9129/apps/vscode/src/sdk/message-translator.ts
[cline-storage]: https://github.com/cline/cline/blob/9989d14323e87ca176c90916100e9437751b9129/apps/vscode/src/core/storage/disk.ts
[roo-metrics]: https://github.com/RooCodeInc/Roo-Code/blob/b867ec9145750d0ae1ff7f02d35406e9bf2a0b16/packages/core/src/message-utils/consolidateTokenUsage.ts
[roo-pairing]: https://github.com/RooCodeInc/Roo-Code/blob/b867ec9145750d0ae1ff7f02d35406e9bf2a0b16/packages/core/src/message-utils/consolidateApiRequests.ts
[roo-legacy-writer]: https://github.com/RooCodeInc/Roo-Code/blob/v3.29.0/src/core/task/Task.ts
[roo-new-writer]: https://github.com/RooCodeInc/Roo-Code/blob/v3.30.0/src/core/task/Task.ts
[roo-current-writer]: https://github.com/RooCodeInc/Roo-Code/blob/b867ec9145750d0ae1ff7f02d35406e9bf2a0b16/src/core/task/Task.ts
