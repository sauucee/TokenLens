"""Local Gemini CLI usage, pinned to upstream 4b0312ccb8e66991d2d927894b1baf2eaf4c3268.

Source: packages/core/src/services/chatRecording{Service,Types}.ts and
config/storage.ts in google-gemini/gemini-cli. JSONL is an editable replay
log, not an append-only request ledger. We report the surviving conversation;
rewound/deleted usage cannot reliably be recovered from legacy JSON.

Google prompt includes cached tokens; tool-use prompt tokens are additional
input. Candidates and thoughts are separate output counters. Canonical total
is the sum of the normalized first four counters; observed provider totals are
retained separately. No message content is saved or kept in replay state.
"""
import glob
import json
import os
from contextlib import nullcontext
from datetime import datetime

from .collector_utils import MAX_RECORD, SchemaError, ScanStats, SourceTotals, UNKNOWN, minute_of

LEGACY_LIMIT = 64 * 1024 * 1024


def _runtime(home=None):
    isolated = home or os.environ.get('TOKENLENS_HOME')
    base = isolated or os.path.expanduser('~')
    if not isolated and os.environ.get('SANDBOX') == 'sandbox-exec':
        return os.path.join(base, '.cache', '.gemini')
    return os.path.join(base, '.gemini')


def discover(home=None):
    """Conversation files, including nested subagents; prefer migrated JSONL."""
    root = os.path.join(_runtime(home), 'tmp')
    paths = set()
    for extension in ('jsonl', 'json'):
        paths.update(glob.glob(os.path.join(glob.escape(root), '*', 'chats',
                                            '**', '*.' + extension), recursive=True))
    return sorted(p for p in paths if os.path.isfile(p)
                  and not (p.endswith('.json') and p + 'l' in paths))


def missing(home=None):
    if discover(home):
        return []
    return [('gemini', os.path.join(_runtime(home), 'tmp', '*', 'chats'),
             'no JSONL or legacy JSON conversation files')]


def _records(path, stats):
    if os.fspath(path).endswith('.json'):
        with open(path, 'rb') as stream:
            raw = stream.read(LEGACY_LIMIT + 1)
        if len(raw) > LEGACY_LIMIT:
            raise SchemaError('Gemini legacy JSON exceeds 64 MiB safety limit')
        try:
            yield json.loads(raw)
        except (ValueError, RecursionError) as exc:
            raise SchemaError('invalid Gemini legacy JSON') from exc
        return
    with open(path, 'rb') as stream:
        for number, raw in enumerate(iter(lambda: stream.readline(MAX_RECORD + 1), b''), 1):
            if len(raw) > MAX_RECORD:
                raise SchemaError(f'Gemini record {number} exceeds 2 MiB safety limit')
            if not raw.strip():
                continue
            try:
                yield json.loads(raw)
            except (ValueError, RecursionError) as exc:
                if not raw.endswith(b'\n'):
                    stats.bump('incomplete_tail')
                    break
                raise SchemaError(f'invalid Gemini JSON on line {number}') from exc


def _message(row):
    if not isinstance(row, dict) or not isinstance(row.get('id'), str) or not row['id']:
        raise SchemaError('Gemini message requires an id')
    if not isinstance(row.get('type'), str):
        raise SchemaError('Gemini message requires a type')
    # Keep only accounting fields, even while replaying an entire conversation.
    return {key: row.get(key) for key in ('type', 'timestamp', 'model', 'tokens')}


def _load(path, stats):
    metadata, messages = {}, {}
    for row in _records(path, stats):
        if not isinstance(row, dict):
            raise SchemaError('Gemini record must be an object')
        if '$rewindTo' in row:
            target = row['$rewindTo']
            if not isinstance(target, str):
                raise SchemaError('Gemini rewind id must be a string')
            keys = list(messages)
            removed = keys[keys.index(target):] if target in messages else keys
            for key in removed:
                del messages[key]
        elif '$patch' in row:
            patch = row['$patch']
            if not isinstance(patch, dict):
                raise SchemaError('Gemini patch must be an object')
            # Pinned upstream patches modify content/tool results, not tokens.
            for key in ('removeIds', 'orderIds'):
                if key in patch and not isinstance(patch[key], list):
                    raise SchemaError(f'Gemini {key} must be an array')
            for key in patch.get('removeIds', []):
                if isinstance(key, str):
                    messages.pop(key, None)
            ordered = [(key, messages[key]) for key in patch.get('orderIds', [])
                       if isinstance(key, str) and key in messages]
            for key, _ in ordered:
                messages.pop(key, None)
            messages.update(ordered)
        elif isinstance(row.get('id'), str):
            messages[row['id']] = _message(row)
        else:
            update = row.get('$set', row)
            if not isinstance(update, dict) or not ('$set' in row or any(
                    key in update for key in ('sessionId', 'projectHash', 'startTime',
                                              'lastUpdated', 'messages'))):
                raise SchemaError('unrecognized Gemini conversation record')
            if 'messages' in update:
                if not isinstance(update['messages'], list):
                    raise SchemaError('Gemini messages must be an array')
                if '$set' in row:
                    messages.clear()
                for message in update['messages']:
                    reduced = _message(message)
                    messages[message['id']] = reduced
            for key in ('sessionId', 'projectHash'):
                if key in update:
                    metadata[key] = update[key]
    if not all(isinstance(metadata.get(key), str) and metadata[key]
               for key in ('sessionId', 'projectHash')):
        raise SchemaError('Gemini conversation requires sessionId and projectHash')
    return metadata['sessionId'], messages.items()


def _counter(tokens, key):
    value = tokens.get(key, 0)
    if type(value) is not int or value < 0:
        raise SchemaError(f'Gemini {key} must be a nonnegative integer')
    return value


def _aggregate(path):
    stats = ScanStats()
    sid, messages = _load(path, stats)
    daily, hours, minutes, last_ts, observed = {}, {}, {}, None, []
    totals = SourceTotals()
    for message_id, row in messages:
        tokens = row['tokens']
        if row['type'] != 'gemini' or tokens is None:
            continue
        if not isinstance(tokens, dict) or 'total' not in tokens:
            raise SchemaError('Gemini tokens requires a total counter')
        i, o, cr, r, tool, total = (_counter(tokens, key) for key in
                                   ('input', 'output', 'cached', 'thoughts', 'tool', 'total'))
        if 'input' not in tokens or 'output' not in tokens:
            stats.bump('missing_token_breakdown')
        try:
            ts = datetime.fromisoformat(row['timestamp'].replace('Z', '+00:00')).timestamp()
            minute = minute_of(ts)
        except (ValueError, TypeError, AttributeError, OverflowError, OSError) as exc:
            raise SchemaError('invalid Gemini usage timestamp') from exc
        model = row['model'] or UNKNOWN
        if not isinstance(model, str):
            raise SchemaError('Gemini model must be a string')
        if i < cr:
            stats.bump('net_input_negative')
        normalized = (max(0, i - cr) + tool, o + r, cr, 0)
        canonical = sum(normalized)
        totals.add((*normalized, r), canonical, total)
        if canonical != total:
            stats.bump('provider_total_mismatch')
        observed.append((json.dumps([sid, message_id], separators=(',', ':')), total))
        values = (*normalized, r, canonical, 1)
        bucket = daily.setdefault((sid, model, minute[:10]), [0] * 7)
        for index, value in enumerate(values):
            bucket[index] += value
        for buckets, key in ((hours, minute[:13]), (minutes, minute)):
            bucket = buckets.setdefault(key, [0, 0])
            bucket[0] += canonical
            bucket[1] += 1
        last_ts = ts if last_ts is None else max(last_ts, ts)
        stats.rows += 1
    stats.notes = ('Surviving conversation usage; canonical total sums normalized counters; '
                   'provider totals retained separately; output includes thoughts.')
    return stats, daily, hours, minutes, last_ts, observed


def check(path):
    try:
        stats, *_ = _aggregate(path)
    except SchemaError as exc:
        return False, str(exc), {}
    return True, 'Gemini CLI conversation replay', {'usage_events': stats.rows}


check_schema = check


def retire_legacy(cache, path, stats=None):
    """Retire a migrated JSON snapshot inside a successful JSONL transaction."""
    if not os.fspath(path).endswith('.jsonl'):
        return
    sibling = os.fspath(path)[:-1]
    legacy = os.path.normcase(os.path.realpath(sibling))
    # The literal sibling also covers standalone scans without a registry row.
    candidates = {sibling}
    candidates.update(row[0] for row in cache.con.execute(
        "SELECT path FROM sources WHERE agent='gemini' AND substr(path,-5)='.json'"))
    tables = ('usage', 'usage_hour', 'usage_minute', 'provider_usage')
    for previous in candidates:
        if (not previous.endswith('.json')
                or os.path.normcase(os.path.realpath(previous)) != legacy):
            continue
        if cache.source_state('gemini', previous) is None and not any(
                cache.con.execute(
                    f"SELECT 1 FROM {table} WHERE agent='gemini' AND source=? LIMIT 1",
                    (previous,)).fetchone() for table in tables):
            continue
        # Even an unchanged JSONL may have been accepted before its migration
        # finished. Validate it before discarding the retained legacy snapshot.
        if stats is None:
            stats, *_ = _aggregate(path)
        if stats.anomalies.get('incomplete_tail'):
            raise SchemaError('Gemini migration is incomplete; kept cached legacy history')
        for table in tables:
            cache.con.execute(f"DELETE FROM {table} WHERE agent='gemini' AND source=?",
                              (previous,))
        cache.con.execute("DELETE FROM sources WHERE agent='gemini' AND path=?", (previous,))


def scan(cache, path, progress=None):
    stats, daily, hours, minutes, last_ts, observed = _aggregate(path)
    with nullcontext() if cache._batch else cache.source_transaction():
        cache.replace_usage('gemini', path, daily, hours, last_ts, minutes)
        cache.con.execute('DELETE FROM provider_usage WHERE agent=? AND source=?',
                          ('gemini', path))
        cache.con.executemany(
            'INSERT INTO provider_usage(agent,source,event_id,provider_total) VALUES(?,?,?,?)',
            (('gemini', path, event_id, total) for event_id, total in observed))
        retire_legacy(cache, path, stats)
    if progress:
        progress(f'  gemini … {stats.rows} usage events')
    return stats
