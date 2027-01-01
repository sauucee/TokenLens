"""Local Qwen Code usage at b2c0c5dd36a6f49433df46afdcd824aec69ec7ce.

Source: packages/core/src/services/chatRecordingService.ts, config/storage.ts,
core/openaiContentGenerator/converter.ts, anthropicContentGenerator/usage.ts
and telemetry/gen-ai-usage.ts.
The recorder persists usageMetadata, not the provider's original usage.
Prompt includes cached input; candidates include OpenAI/Anthropic reasoning,
while native Gemini reports thoughts separately. Resolve provider context
along each record's parent chain. When context is missing, a total within the
upstream reconciliation band can disambiguate; otherwise retain candidates
and flag the unknown convention. Reasoning may be an upstream estimate.
Cache-creation provenance lives in an upstream WeakMap, so it is absent from
JSON and undisclosed writes remain in input, not cache_write. Canonical total
sums the normalized first four counters. Provider total is retained separately,
including total-only reports whose missing normalized breakdown remains zero.

Count calls on abandoned branches, but exclude inherited /branch copies with
forkedFrom provenance. No cross-file guessing or message content persistence.
"""
import glob
import json
import os
from contextlib import nullcontext
from datetime import datetime

from .collector_utils import MAX_RECORD, SchemaError, ScanStats, SourceTotals, UNKNOWN, minute_of


def _runtime(home=None):
    isolated = home or os.environ.get('TOKENLENS_HOME')
    if not isolated:
        for key in ('QWEN_RUNTIME_DIR', 'QWEN_HOME'):
            if os.environ.get(key):
                return os.path.abspath(os.path.expanduser(os.environ[key]))
    return os.path.join(isolated or os.path.expanduser('~'), '.qwen')


def discover(home=None):
    root = os.path.join(_runtime(home), 'projects')
    return sorted(path for path in glob.glob(os.path.join(glob.escape(root), '*',
                                                         'chats', '*.jsonl'))
                  if os.path.isfile(path))


def missing(home=None):
    if discover(home):
        return []
    return [('qwen', os.path.join(_runtime(home), 'projects', '*', 'chats', '*.jsonl'),
             'no Qwen Code session files')]


def _records(path, stats):
    with open(path, 'rb') as stream:
        for number, raw in enumerate(iter(lambda: stream.readline(MAX_RECORD + 1), b''), 1):
            if len(raw) > MAX_RECORD:
                raise SchemaError(f'Qwen record {number} exceeds 2 MiB safety limit')
            if not raw.strip():
                continue
            try:
                row = json.loads(raw)
            except (ValueError, RecursionError) as exc:
                if not raw.endswith(b'\n'):
                    stats.bump('incomplete_tail')
                    break
                raise SchemaError(f'invalid Qwen JSON on line {number}') from exc
            if not isinstance(row, dict) or not all(
                    isinstance(row.get(key), str) and row[key]
                    for key in ('uuid', 'sessionId', 'type')):
                raise SchemaError('Qwen record requires uuid, sessionId and type')
            yield row


def _counter(tokens, key):
    value = tokens.get(key, 0)
    if type(value) is not int or value < 0:
        raise SchemaError(f'Qwen {key} must be a nonnegative integer')
    return value


def _provider(key, records, providers):
    """Nearest persisted execution context on this branch, without content."""
    trail, seen = [], set()
    while key in records and key not in providers:
        if key in seen:
            raise SchemaError('cyclic Qwen parentUuid chain')
        seen.add(key)
        trail.append(key)
        row = records[key]
        context = row['executionContext']
        if context is not None:
            if not isinstance(context, dict):
                raise SchemaError('Qwen executionContext must be an object')
            auth = context.get('authType')
            if auth is not None and not isinstance(auth, str):
                raise SchemaError('Qwen authType must be a string')
            break
        parent = row['parentUuid']
        if parent is None:
            auth = None
            break
        if not isinstance(parent, str):
            raise SchemaError('Qwen parentUuid must be a string or null')
        key = (row['sessionId'], parent)
    else:
        auth = providers.get(key)
    for item in trail:
        providers[item] = auth
    return auth


def _output(prompt, candidates, thoughts, tool, total, auth, stats):
    if auth in ('gemini', 'vertex-ai'):
        return candidates + thoughts
    if auth in ('openai', 'openai-responses', 'qwen-oauth',
                'qwen-subscription', 'anthropic') or not thoughts:
        return candidates
    # Pinned upstream reconciles a total in this band before falling back to
    # provider convention. Old transcripts may omit that provider convention.
    derived = total - prompt - tool
    if total > 0 and candidates <= derived <= candidates + thoughts:
        stats.bump('inferred_reasoning_convention')
        return derived
    stats.bump('unknown_reasoning_convention')
    return candidates


def _aggregate(path):
    stats = ScanStats()
    records = {}
    for row in _records(path, stats):
        # Full UUID revisions replace earlier records. Retain accounting only.
        records[(row['sessionId'], row['uuid'])] = {key: row.get(key) for key in (
            'sessionId', 'type', 'timestamp', 'model', 'sessionModelId',
            'usageMetadata', 'forkedFrom', 'parentUuid', 'executionContext')}
    if not records:
        raise SchemaError('no Qwen Code records')
    daily, hours, minutes, last_ts, providers, observed = {}, {}, {}, None, {}, []
    totals = SourceTotals()
    for key, row in records.items():
        tokens = row['usageMetadata']
        if row['type'] != 'assistant' or tokens is None:
            continue
        if row['forkedFrom'] is not None:
            origin = row['forkedFrom']
            if not isinstance(origin, dict) or not all(
                    isinstance(origin.get(key), str) and origin[key]
                    for key in ('sessionId', 'messageUuid')):
                raise SchemaError('invalid Qwen forkedFrom provenance')
            stats.bump('inherited_usage_skipped')
            continue
        if not isinstance(tokens, dict) or 'totalTokenCount' not in tokens:
            raise SchemaError('Qwen usageMetadata requires totalTokenCount')
        i, o, cr, r, tool, total = (_counter(tokens, key) for key in (
            'promptTokenCount', 'candidatesTokenCount', 'cachedContentTokenCount',
            'thoughtsTokenCount', 'toolUsePromptTokenCount', 'totalTokenCount'))
        if 'promptTokenCount' not in tokens or 'candidatesTokenCount' not in tokens:
            stats.bump('missing_token_breakdown')
        if i < cr:
            stats.bump('net_input_negative')
        model = row['model'] or row['sessionModelId'] or UNKNOWN
        if not isinstance(model, str):
            raise SchemaError('Qwen model must be a string')
        try:
            ts = datetime.fromisoformat(row['timestamp'].replace('Z', '+00:00')).timestamp()
            minute = minute_of(ts)
        except (ValueError, TypeError, AttributeError, OverflowError, OSError) as exc:
            raise SchemaError('invalid Qwen usage timestamp') from exc
        output = _output(i, o, r, tool, total, _provider(key, records, providers), stats)
        normalized = (max(0, i - cr) + tool, output, cr, 0)
        canonical = sum(normalized)
        totals.add((*normalized, r), canonical, total)
        if canonical != total:
            stats.bump('provider_total_mismatch')
        observed.append((json.dumps(key, separators=(',', ':')), total))
        values = (*normalized, r, canonical, 1)
        bucket = daily.setdefault((row['sessionId'], model, minute[:10]), [0] * 7)
        for index, value in enumerate(values):
            bucket[index] += value
        for buckets, key in ((hours, minute[:13]), (minutes, minute)):
            bucket = buckets.setdefault(key, [0, 0])
            bucket[0] += canonical
            bucket[1] += 1
        last_ts = ts if last_ts is None else max(last_ts, ts)
        stats.rows += 1
    stats.notes = ('Canonical total sums normalized counters; provider totals retained separately; '
                   'reasoning convention follows branch provider '
                   'context or an identifiable total. Missing context with inconsistent '
                   'totals retains candidates and flags ambiguity. Reasoning may be '
                   'estimated upstream; cache-write detail is unavailable in the JSONL.')
    return stats, daily, hours, minutes, last_ts, observed


def check(path):
    try:
        stats, *_ = _aggregate(path)
    except SchemaError as exc:
        return False, str(exc), {}
    return True, 'Qwen Code session JSONL', {'usage_events': stats.rows}


check_schema = check


def scan(cache, path, progress=None):
    stats, daily, hours, minutes, last_ts, observed = _aggregate(path)
    with nullcontext() if cache._batch else cache.source_transaction():
        cache.replace_usage('qwen', path, daily, hours, last_ts, minutes)
        cache.con.execute('DELETE FROM provider_usage WHERE agent=? AND source=?',
                          ('qwen', path))
        cache.con.executemany(
            'INSERT INTO provider_usage(agent,source,event_id,provider_total) VALUES(?,?,?,?)',
            (('qwen', path, event_id, total) for event_id, total in observed))
    if progress:
        progress(f'  qwen … {stats.rows} usage events')
    return stats
