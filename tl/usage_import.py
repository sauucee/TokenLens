"""Versioned metadata-only usage exports for SDKs and custom harnesses."""
import hashlib
import json
import os
import re
import stat
import tempfile
from contextlib import nullcontext
from datetime import datetime, timezone

from . import discover as paths
from .collector_utils import MAX_RECORD, SchemaError, ScanStats, day_of, hour_of, minute_of

COUNTERS = ('input_tokens', 'output_tokens', 'cache_read_tokens',
            'cache_write_tokens', 'reasoning_tokens', 'provider_total_tokens')
FIELDS = {'schema_version', 'event_id', 'harness', 'session_id', 'model',
          'timestamp', 'input_includes_cache', 'output_includes_reasoning', 'usage'}


def root(home=None):
    if not home and not os.getenv('TOKENLENS_HOME'):
        if override := os.getenv('TOKENLENS_IMPORT_DIR'):
            return os.path.abspath(os.path.expanduser(override))
        if os.name == 'nt':
            return os.path.join(paths.windows_data_dir(), 'imports')
    return os.path.join(paths._home(home), '.local', 'share', 'tokenlens', 'imports')


def discover(home=None):
    directory = root(home)
    return [('sdk', directory)] if os.path.isdir(directory) else []


def missing(home=None):
    directory = root(home)
    return [] if os.path.isdir(directory) else [('sdk', directory, 'no imported usage exports')]


def _files(directory):
    if not stat.S_ISDIR(os.stat(directory).st_mode):
        raise NotADirectoryError(directory)
    def failed(error):
        raise error
    result = []
    for current, dirs, files in os.walk(directory, onerror=failed):
        dirs[:] = sorted(d for d in dirs if not d.startswith('.') and
                         not os.path.islink(os.path.join(current, d)))
        result.extend(os.path.join(current, name) for name in sorted(files)
                      if name.endswith('.jsonl') and not name.startswith('.') and
                      not os.path.islink(os.path.join(current, name)) and
                      stat.S_ISREG(os.stat(os.path.join(current, name)).st_mode))
    return result


def _record(value):
    if not isinstance(value, dict) or set(value) != FIELDS:
        raise SchemaError('usage event must contain only the required metadata fields')
    if type(value['schema_version']) is not int or value['schema_version'] != 1:
        raise SchemaError('unsupported usage event schema_version (expected 1)')
    for key in ('event_id', 'harness', 'session_id', 'model', 'timestamp'):
        item = value[key]
        if not isinstance(item, str) or not item.strip() or len(item) > 1024:
            raise SchemaError('invalid usage event identity or timestamp')
        try:
            item.encode('utf-8')
        except UnicodeEncodeError:
            raise SchemaError('usage event identity and timestamp must be valid UTF-8 strings') from None
    if not re.fullmatch(r'[a-z0-9][a-z0-9._-]{0,63}', value['harness']):
        raise SchemaError('harness must be a lowercase slug of at most 64 characters')
    for key in ('input_includes_cache', 'output_includes_reasoning'):
        if type(value[key]) is not bool:
            raise SchemaError('usage accounting flags must be booleans')
    usage = value['usage']
    if not isinstance(usage, dict) or set(usage) != set(COUNTERS):
        raise SchemaError('usage must declare every version 1 counter (null if unmeasured)')
    for count in usage.values():
        if count is not None and (type(count) is not int or not 0 <= count < 2**63):
            raise SchemaError('usage counters must be nonnegative 64-bit integers or null')
    try:
        dt = datetime.fromisoformat(value['timestamp'].replace('Z', '+00:00'))
        if dt.utcoffset() is None:
            raise ValueError
        epoch = dt.timestamp()
        # Check the local reporting clock now, before modifying cache rows.
        day_of(epoch)
        stamp = dt.astimezone(timezone.utc).isoformat()
    except (ValueError, TypeError, OverflowError, OSError):
        raise SchemaError('usage timestamp must be an ISO 8601 date with a timezone') from None
    i, o, cr, cw, r, provider = (usage[key] for key in COUNTERS)
    if value['input_includes_cache'] and i is not None:
        if cr is None or cw is None or cr + cw > i:
            raise SchemaError('inclusive input requires measured cache counters within input')
        i -= cr + cw
    if value['output_includes_reasoning']:
        if o is None:
            o = r  # Measured reasoning is a lower bound for inclusive output.
        elif r is not None and r > o:
            raise SchemaError('reasoning exceeds inclusive output')
    elif r is not None:
        o = (o or 0) + r
    observed = tuple(0 if count is None else count for count in (i, o, cr, cw, r))
    total = sum(observed[:4])
    if total >= 2**63:
        raise SchemaError('normalized usage total exceeds the supported range')
    canonical = dict(value, timestamp=stamp)
    missing_counts = [key for key in COUNTERS if usage[key] is None]
    return canonical, epoch, (*observed, total, 1), missing_counts


def _unique_fields(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise SchemaError('duplicate JSON field in usage event')
        value[key] = item
    return value


def _events(files):
    events = {}
    for path in files:
        with open(path, 'rb') as stream:
            while True:
                line = stream.readline(MAX_RECORD + 1)
                if not line:
                    break
                if len(line) > MAX_RECORD:
                    raise SchemaError('usage event exceeds the 2 MiB record limit')
                if not line.strip():
                    continue
                try:
                    value = json.loads(line, object_pairs_hook=_unique_fields)
                except (ValueError, UnicodeError, RecursionError):
                    raise SchemaError('invalid usage event JSON') from None
                record = _record(value)
                key = (value['harness'], value['event_id'])
                if key in events and events[key][0] != record[0]:
                    raise SchemaError('conflicting metadata for a repeated usage event identity')
                events[key] = record
    return events


def _aggregate(events):
    """Build report buckets and bound all sums over this import source."""
    agg, hours, minutes = {}, {}, {}
    totals = [0] * 7
    latest = None
    for (harness, _), (record, epoch, counters, _) in events.items():
        key = (harness + ':' + record['session_id'], record['model'], day_of(epoch))
        previous = agg.setdefault(key, [0] * 7)
        for index, count in enumerate(counters):
            previous[index] += count
            # Nonnegative source totals bound every report window and subset.
            totals[index] += count
            if totals[index] >= 2**63:
                raise SchemaError('usage aggregate exceeds the supported range')
        for buckets, bucket in ((hours, hour_of(epoch)), (minutes, minute_of(epoch))):
            entry = buckets.setdefault(bucket, [0, 0])
            entry[0] += counters[5]
            entry[1] += 1
            if any(count >= 2**63 for count in entry):
                raise SchemaError('usage aggregate exceeds the supported range')
        latest = epoch if latest is None else max(latest, epoch)
    return agg, hours, minutes, latest


def _check(files, require_events=False):
    try:
        events = _events(files)
        if require_events and not events:
            raise SchemaError('usage export contains no events')
        _aggregate(events)
    except (SchemaError, OSError) as exc:
        return False, str(exc), {}
    incomplete = sum(bool(record[3]) for record in events.values())
    return True, ('version 1 usage events; partial counters' if incomplete else
                  'version 1 usage events'), {'usage_events': len(events),
                                             'incomplete_events': incomplete}


def check(directory):
    try:
        return _check(_files(directory))
    except OSError as exc:
        return False, str(exc), {}


def check_file(path):
    return _check([path], require_events=True)


def scan(cache, directory, progress=None):
    events = _events(_files(directory))
    agg, hours, minutes, latest = _aggregate(events)
    metadata = []
    stats = ScanStats()
    for (harness, event_id), (record, epoch, _, unmeasured) in events.items():
        metadata.append((directory, harness, event_id, epoch,
                         record['usage']['provider_total_tokens'], json.dumps(unmeasured)))
        stats.rows += 1
        if unmeasured:
            stats.bump('incomplete_events')
    with nullcontext() if cache._batch else cache.source_transaction():
        cache.replace_usage('sdk', directory, agg, hours, latest, minutes)
        cache.con.execute('DELETE FROM import_events WHERE source=?', (directory,))
        cache.con.executemany('INSERT INTO import_events VALUES(?,?,?,?,?,?)', metadata)
    stats.notes = 'request events; provider totals retained separately'
    return stats


def install(path, directory):
    """Validate first, then atomically install canonical metadata JSONL."""
    incoming = _events([path])
    if not incoming:
        raise SchemaError('usage export contains no events')
    existing = _events(_files(directory)) if os.path.exists(directory) else {}
    for key in incoming.keys() & existing.keys():
        if incoming[key][0] != existing[key][0]:
            raise SchemaError('conflicting metadata for a repeated usage event identity')
    existing.update(incoming)
    _aggregate(existing)
    payload = ''.join(json.dumps(incoming[key][0], sort_keys=True, separators=(',', ':'))
                      + '\n' for key in sorted(incoming)).encode('utf-8')
    name = hashlib.sha256(payload).hexdigest() + '.jsonl'
    os.makedirs(directory, mode=0o700, exist_ok=True)
    target = os.path.join(directory, name)
    fd, temporary = tempfile.mkstemp(prefix='.import-', dir=directory)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return target
