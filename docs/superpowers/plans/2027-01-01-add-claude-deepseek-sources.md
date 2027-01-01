# Add Claude Code and DeepSeek Harness sources — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** TokenLens tracks local token usage for Claude Code (`~/.claude/projects/**/` transcripts) and DeepSeek Harness (`~/.dsh/sessions/**/session.v*.jsonl.zstd`), following the existing stateless-hermes collector pattern, on branch `feature/add-claude-deepseek-sources`.

**Architecture:** Two new stateless collectors in `tl/collectors.py` (full re-aggregation per scan, `cache.replace_usage`), one new path discovery each in `tl/discover.py`, agent keys `claude` + `deepseek` wired through the known-agent surfaces (`AGENT_NAMES`, palettes, event units, win32 index, generated icons), README + FINDINGS updated, version bumped to 1.2.0.

**Tech Stack:** Python stdlib only; zstd via `compression.zstd` (3.14+) or `zstandard` (lazy import, skip-guarded tests). unittest.

**Spec:** Approved design in session (2027-01-01); verified source formats in `~/.hermes/skills/software-development/tokenlens/references/agent-sources.md` and FINDINGS.md (updated in Task 6).

## Global Constraints

- Agent DBs/data read-only; only token counters, ids, timestamps, model names — never message bodies.
- Canonical counter order everywhere: `(input, output, cache_read, cache_write, reasoning)`.
- Agent keys short + stable: `claude`, `deepseek` (display "Claude Code", "DeepSeek").
- Total formula (both agents): `total = input + output + cache_read + cache_write`; reasoning ⊆ output, never added.
- Zero-total usage events are skipped; truncated/invalid lines bump anomalies, never counted.
- zstd imports lazy: `compression.zstd` then `zstandard`; missing both → `SchemaError` with clear message. CI runs Python 3.11 AND 3.14 — dsh tests `skipUnless` a decompressor exists.
- Tests: unittest, synthetic fixtures only, temp homes via `TOKENLENS_HOME`.
- Windows CI matrix must stay green (3.11 + 3.14).

## Review Focus

- Claude transcript written live (partial trailing line mid-write) → must skip the partial line, not fail the whole scan.
- Claude compaction: transcript shrinks after Claude Code compacts a session → stateless replace drops those days; must be documented, not crash.
- dsh `totalTokens` may disagree with the four counters → anomaly bump, sum wins.
- dsh model attribution when no `request/header`/`model/selection` precedes a message → UNKNOWN model, still counted.
- Zero-usage assistant lines (all four counters 0) in both formats → skip silently, no anomaly spam.

---

### Task 1: Discovery for claude + deepseek

**Files:**
- Modify: `tl/discover.py`
- Test: `tests/test_discover.py`

**Interfaces:**
- Produces: `claude_files(home=None) -> list[str]`, `dsh_files(home=None) -> list[str]`, extended `all_sources(home) -> [(agent, path), ...]` and `expected_but_missing(home) -> [(agent, path, why), ...]`.

- [ ] **Step 1: Write failing tests** — temp `TOKENLENS_HOME` with `~/.claude/projects/<enc>/a.jsonl` (+ hidden `.x.jsonl`, + artifact jsonl in a session subdir) and `~/.dsh/sessions/ws/sid/session.v4.jsonl.zstd` (+ non-zstd sibling, + no `session` line file); assert `all_sources` lists them in order after codex, hidden/artifacts excluded; `expected_but_missing` reports absent claude/dsh roots.
- [ ] **Step 2: Run to verify they fail** (`python3 -m unittest tests.test_discover -v`).
- [ ] **Step 3: Implement** in `tl/discover.py`: `claude_files` = sorted `glob(projects/*/*.jsonl)` excluding dotfiles; `dsh_files` = sorted `glob(sessions/*/*/session.v*.jsonl.zstd)`; append `('claude', ...)` then `('deepseek', ...)` in `all_sources`; add both to `expected_but_missing`. Keep windows realpath dedup behavior for the new paths too.
- [ ] **Step 4: Run tests to verify they pass.**
- [ ] **Step 5: Commit** `feat: discover Claude Code and DeepSeek Harness sources`

### Task 2: Claude Code collector

**Files:**
- Modify: `tl/collectors.py`
- Test: `tests/test_claude.py` (new)

**Interfaces:**
- Produces: `scan_claude(cache, path, progress=None) -> ScanStats` (collector contract; raises `SchemaError` for unusable files; uses `cache.replace_usage(agent='claude', path, agg, hours, minutes)`).

- [ ] **Step 1: Write failing tests** — fixture transcripts covering: usage mapping (net input, cache_read, cache_creation→cache_write, `claude_cache_creation_*` fallback sum, `output_tokens_details.reasoning_tokens` → reasoning column), model from `message.model` fallback `requestedModel`, sessionId/session_id, ISO-8601 Z timestamps → local day/hour/minute buckets, zero-total skip, non-assistant lines skipped, truncated trailing line → `invalid_json` anomaly, negative counters clamped + `negative_counters` anomaly, bad timestamp → `invalid_timestamp` anomaly, replace semantics (second scan with fewer usage lines removes stale rows).
- [ ] **Step 2: Run to verify failures.**
- [ ] **Step 3: Implement** `scan_claude` in `tl/collectors.py`: stream lines with bounded reads; parse `assistant` lines; build `(sid, model, day)` aggregates + hour/minute buckets; `cache.replace_usage('claude', path, agg, hours, minutes)`.
- [ ] **Step 4: Run to verify passes.**
- [ ] **Step 5: Commit** `feat: scan Claude Code transcripts`

### Task 3: DeepSeek Harness collector

**Files:**
- Modify: `tl/collectors.py`
- Test: `tests/test_dsh.py` (new)

**Interfaces:**
- Produces: `scan_dsh(cache, path, progress=None) -> ScanStats`; helper `_zstd_decompress(data: bytes) -> bytes` (lazy import; `SchemaError` if no decompressor).

- [ ] **Step 1: Write failing tests** (skipUnless a decompressor imports) — synthetic zstd fixture built in-test via the available compressor: usage mapping (inputTokens/outputTokens/cacheReadTokens/cacheWriteTokens), total = our sum when `totalTokens` differs (`total_mismatch` anomaly), model attribution from `request/header.data.header.config.model` and `model/selection.data.model`, UNKNOWN fallback, `session` line id (fallback dir name), epoch-ms `time` → local buckets, zero-total skip, `assistant/attempt` + `llm/retry` + `session/title-llm-request` ignored, missing zstd support → SchemaError (patched import).
- [ ] **Step 2: Run to verify failures.**
- [ ] **Step 3: Implement** `scan_dsh` + `_zstd_decompress` in `tl/collectors.py`; cap: refuse files > `DSH_MAX_COMPRESSED = 32 MiB` with SchemaError.
- [ ] **Step 4: Run to verify passes.**
- [ ] **Step 5: Commit** `feat: scan DeepSeek Harness sessions (zstd)`

### Task 4: Wire into CLI, doctor, status

**Files:**
- Modify: `tl/cli.py`, `tl/collectors.py` (check_schema)
- Test: `tests/test_cli_scan.py`, `tests/test_status.py`

**Interfaces:**
- Consumes: `scan_claude`, `scan_dsh` (Tasks 2–3).
- Produces: `check_schema('claude'|'deepseek', path) -> (ok, detail, counts)`; `_scan_one` dispatch covers both agents.

- [ ] **Step 1: Write failing tests** — `_scan_one` scans a claude transcript and a dsh zstd fixture into the cache (rows + source state 'ok'); `check_schema` returns ok for well-formed fixtures and false with detail for garbage files; `doctor` exits 0 with both present.
- [ ] **Step 2: Run to verify failures.**
- [ ] **Step 3: Implement** — `_scan_one` branch to the new collectors; `check_schema` claude = first-line JSON parse + counts usage lines (bounded); deepseek = zstd magic check (`28 B5 2F FD`) + decompress-and-count usage lines; missing decompressor → `(False, 'zstd support required ...', {})`.
- [ ] **Step 4: Run to verify passes.**
- [ ] **Step 5: Commit** `feat: scan and doctor support for claude and deepseek sources`

### Task 5: Surfaces (names, palette, units, win32, icons)

**Files:**
- Modify: `tl/report.py`, `tl/plots.py`, `tl/ui.py`, `tl/win32.py`, `tl/icons.py` (regenerated), `tools/build_icons.py` (only if it can't handle new sources), `tl/panel.py` (icon guard only if AGENT_ICONS lacks an entry)
- Test: `tests/test_ui.py`, `tests/test_panel.py`, `tests/test_wintray.py`, `tests/test_report.py` (if present)

- [ ] **Step 1: Write failing tests** — `AGENT_NAMES` contains claude/deepseek; `summary_text`/CSV rows accept them; palette has keys; event_count units for both agents; win32 `AGENTS` index round-trip includes both.
- [ ] **Step 2: Run to verify failures.**
- [ ] **Step 3: Implement** — add names, palette colors (claude: `#d97757`-family, deepseek: `#4d6bfe`-family — both dark/light), `event_count` units (`request/requests`), extend `win32.AGENTS` in the same order, regenerate `tl/icons.py` via `tools/build_icons.py` (find claude + deepseek source icons on the machine; if a source icon is missing, leave that agent out of AGENT_ICONS and make `panel.py` gate the iconName attribute on `AGENT_ICONS` membership).
- [ ] **Step 4: Run full test suite; fix data-driven expectation drift.**
- [ ] **Step 5: Commit** `feat: surface claude and deepseek in UI, panel, tray and icons`

### Task 6: Docs + version

**Files:**
- Modify: `README.md`, `FINDINGS.md`, `tl/__init__.py`

- [ ] **Step 1: Update README** — "What the counts mean" table rows, sources paragraph, dsh zstd + claude compaction limitations.
- [ ] **Step 2: Update FINDINGS.md** — claude + deepseek sections with the verified counter evidence (net input, cache mapping, reasoning, total formula, per-request semantics, model attribution, compaction caveat, title-LLM/retry not countable).
- [ ] **Step 3: Bump `__version__` to `1.2.0`.**
- [ ] **Step 4: Run full suite once more.**
- [ ] **Step 5: Commit** `feat: document claude and deepseek sources; bump to 1.2.0`

### Task 7: Real-data verification + branch wrap

- [ ] **Step 1: Run the real scan** — `./tokenlens scan` on the actual machine (claude + dsh sources present); compare a known session's totals by spot-checking the cache (tools/inspect_db.py) and eyeball `./tokenlens status`.
- [ ] **Step 2: `./tokenlens doctor`** — both new sources OK.
- [ ] **Step 3: `./tokenlens audit`** — bucket/counter identities pass for the new agents.
- [ ] **Step 4: Full clean-tree check** — `git status`, suite green, no stray files.
- [ ] **Step 5: Report to user** — branch, commits, verified numbers; no push, no merge (per instruction).