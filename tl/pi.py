"""Read Pi session usage, including summaries and auxiliary provider calls.

Format and fork semantics are pinned to pi-mono
1b2b86ba26ee0624c9538c14824562798e45b07b. A fork copies every entry, including
usage, into a new file. One sessions directory is therefore one atomic source.
Only identifiers, timestamps, model names and token counters enter the cache.
"""
import hashlib
import json
import os
import stat
from datetime import datetime

from .collector_utils import BATCH, MAX_RECORD, PROGRESS_EVERY, UNKNOWN, ScanStats, SchemaError, SourceTotals, minute_of

FIELDS = ("input", "output", "cacheRead", "cacheWrite", "reasoning")


def _path(home=None, *, read_settings=True):
    isolated = bool(home or os.environ.get("TOKENLENS_HOME"))
    root = home or os.environ.get("TOKENLENS_HOME") or os.path.expanduser("~")
    root = os.path.abspath(root)

    def resolve(path):
        if path == "~":
            path = root
        elif path.startswith("~/") or (os.name == "nt" and path.startswith("~\\")):
            path = os.path.join(root, path[2:])
        return os.path.abspath(path)

    if not isolated:
        if path := os.environ.get("PI_CODING_AGENT_SESSION_DIR"):
            return resolve(path)
    agent = os.path.join(root, ".pi", "agent")
    if not isolated and (path := os.environ.get("PI_CODING_AGENT_DIR")):
        agent = resolve(path)
    if not read_settings:
        return os.path.join(agent, "sessions")
    # Pi's global setting is below its environment override. Invalid global
    # settings fall back to defaults; project settings are never searched.
    try:
        with open(os.path.join(agent, "settings.json"), "rb") as stream:
            raw = stream.read(MAX_RECORD + 1)
        if len(raw) <= MAX_RECORD:
            settings = json.loads(raw)
            if isinstance(settings, dict):
                path = settings.get("sessionDir")
                if isinstance(path, str) and path:
                    return resolve(path)
    except (OSError, ValueError, RecursionError):
        pass
    return os.path.join(agent, "sessions")


def discover(home=None, *, read_settings=True):
    path = _path(home, read_settings=read_settings)
    return [path] if os.path.isdir(path) else []


def missing(home=None, *, read_settings=True):
    path = _path(home, read_settings=read_settings)
    return [] if os.path.isdir(path) else [("pi", path, "no sessions directory")]


def _raise(error):
    raise error


def _validate_header(row):
    if (not isinstance(row, dict) or row.get("type") != "session"
            or not isinstance(row.get("id"), str) or not row["id"]):
        raise SchemaError("Pi session has no valid session header")
    version = row.get("version", 1)
    if type(version) is not int or not 1 <= version <= 3:
        raise SchemaError(f"unsupported Pi session version: {version!r}")
    parent = row.get("parentSession")
    if parent is not None and not isinstance(parent, str):
        raise SchemaError("invalid Pi parentSession path")
    return row


def _header(path):
    with open(path, "rb") as stream:
        while raw := stream.readline(MAX_RECORD):
            if not raw.strip():
                continue
            if len(raw) == MAX_RECORD and not raw.endswith(b"\n"):
                raise SchemaError("oversized Pi session header")
            try:
                row = json.loads(raw)
            except (ValueError, RecursionError) as exc:
                raise SchemaError("invalid Pi session header JSON") from exc
            return _validate_header(row)
    raise SchemaError("empty Pi session file")


def _inventory(root):
    if not stat.S_ISDIR(os.stat(root).st_mode):
        raise NotADirectoryError(root)
    files = {}
    for directory, dirs, names in os.walk(root, onerror=_raise):
        dirs[:] = sorted(name for name in dirs
                         if not name.startswith(".")
                         and not os.path.islink(os.path.join(directory, name)))
        for name in sorted(names):
            if name.startswith(".") or not name.endswith(".jsonl"):
                continue
            path = os.path.join(directory, name)
            snapshot = os.stat(path, follow_symlinks=False)
            if not stat.S_ISREG(snapshot.st_mode):
                continue
            header = _header(path)
            key = os.path.normcase(os.path.realpath(path))
            parent = header.get("parentSession")
            if parent:
                if not os.path.isabs(parent):
                    parent = os.path.join(directory, parent)
                parent = os.path.normcase(os.path.realpath(parent))
            files[key] = (path, snapshot, header, parent or None)
    # The graph is formed only from headers inside the selected source.
    # Resolving an external parent never opens its session or other files.
    resolved = {}
    for key in files:
        trail, visiting, current = [], set(), key
        while current not in resolved:
            if current in visiting:
                raise SchemaError("cycle in Pi parentSession ancestry")
            visiting.add(current)
            if current not in files or files[current][3] is None:
                resolved[current] = (current, 0)
                break
            trail.append(current)
            current = files[current][3]
        family, depth = resolved[current]
        for ancestor in reversed(trail):
            depth += 1
            resolved[ancestor] = (family, depth)
    return [(resolved[key][0], *files[key][:3]) for key in
            sorted(files, key=lambda key: (*resolved[key], key))]


def check_schema(path):
    try:
        files = _inventory(path)
    except SchemaError as exc:
        return False, str(exc), {}
    return True, "Pi session JSONL v1–v3", {"session_files": len(files)}


def _records(path, snapshot, header, stats):
    with open(path, "rb") as stream:
        opened = os.fstat(stream.fileno())
        if (opened.st_dev, opened.st_ino) != (snapshot.st_dev, snapshot.st_ino):
            raise OSError("Pi session replaced during scan")
        remaining, oversized, have_header = snapshot.st_size, False, False
        while remaining:
            raw = stream.readline(min(MAX_RECORD, remaining))
            if not raw:
                raise OSError("Pi session shortened during scan")
            remaining -= len(raw)
            if oversized or (len(raw) == MAX_RECORD and not raw.endswith(b"\n")):
                if not oversized:
                    stats.bump("oversized_records")
                oversized = not raw.endswith(b"\n")
                continue
            if not raw.strip():
                continue
            try:
                row = json.loads(raw)
            except (ValueError, RecursionError):
                stats.bump("invalid_json")
                continue
            if not have_header:
                if _validate_header(row) != header:
                    raise OSError("Pi session header changed during scan")
                have_header = True
                continue
            if isinstance(row, dict):
                yield row
        if not have_header:
            raise SchemaError("Pi session has no valid session header")


def _name(value, fallback=UNKNOWN):
    if not isinstance(value, str):
        return fallback
    value = "".join(ch for ch in value[:256] if ch.isprintable()).strip()
    return value or fallback


def _counters(usage, stats):
    if not any(key in usage for key in FIELDS):
        stats.bump("invalid_counters")
        return None
    values = tuple(usage.get(key, 0) for key in FIELDS)
    if any(value is None for value in values):
        stats.bump("null_counters")
    values = tuple(0 if value is None else value for value in values)
    if not all(type(value) is int and abs(value) < 2**60 for value in values):
        stats.bump("invalid_counters")
        return None
    if min(values) < 0:
        stats.bump("negative_counters")
        values = tuple(max(value, 0) for value in values)
    return values


def _parent_without_labels(parent, labels):
    seen = set()
    while isinstance(parent, str) and parent in labels and parent not in seen:
        seen.add(parent)
        parent = labels[parent]
    return parent


def _events(path, snapshot, header, stats):
    model = UNKNOWN
    labels = {}
    for row in _records(path, snapshot, header, stats):
        kind = row.get("type")
        if kind == "label":
            if isinstance(row.get("id"), str) and row["id"]:
                labels[row["id"]] = row.get("parentId")
            continue
        if kind == "model_change":
            model = _name(row.get("modelId"), model)
            continue
        if kind == "message":
            message = row.get("message")
            if not isinstance(message, dict) or message.get("role") != "assistant":
                continue
            model = _name(message.get("model"), model)
            usage, event_model = message.get("usage"), model
        elif kind in ("usage", "compaction", "branch_summary"):
            usage = row.get("usage")
            event_model = _name(row.get("model"), model)
        else:
            continue
        if not isinstance(usage, dict):
            continue
        stats.rows += 1
        counters = _counters(usage, stats)
        if counters is None:
            continue
        stamp = row.get("timestamp")
        try:
            if not isinstance(stamp, str):
                raise ValueError("missing timestamp")
            ts = datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
            minute = minute_of(ts)
        except (ValueError, OverflowError, OSError):
            stats.bump("invalid_timestamp")
            continue
        identity = None
        if isinstance(row.get("id"), str) and row["id"]:
            # IDs are only eight hex digits and unique within one session.
            # Include the original event details to preserve colliding new
            # calls, and scope the set to its verified parentSession family.
            # createBranchedSession strips labels and rewrites parent IDs.
            parent = _parent_without_labels(row.get("parentId"), labels)
            value = (row["id"], parent, kind, row.get("kind"),
                     stamp, event_model, counters)
            identity = hashlib.blake2b(json.dumps(value, sort_keys=True).encode(),
                                       digest_size=24).digest()
        else:
            stats.bump("missing_entry_id")
        yield identity, event_model, counters, ts, minute


def _batches(files, stats, progress):
    daily, hours, minutes = {}, {}, {}
    totals = SourceTotals()
    family, seen, last_ts, count, report = None, set(), None, 0, 0
    for current, path, snapshot, header in files:
        if current != family:
            family, seen = current, set()
        sid = _name(header["id"])
        for identity, model, counters, ts, minute in _events(path, snapshot, header, stats):
            if progress and stats.rows // PROGRESS_EVERY > report:
                report = stats.rows // PROGRESS_EVERY
                progress(f"  pi … {stats.rows} usage entries")
            if identity is not None:
                if identity in seen:
                    continue
                seen.add(identity)
            # Pi input is net; cacheWrite1h and reasoning are subsets of
            # cacheWrite and output, respectively, so neither is added.
            total = sum(counters[:4])
            totals.add(counters, total)
            values = daily.setdefault((sid, model, minute[:10]), [0] * 7)
            for index, value in enumerate((*counters, total, 1)):
                values[index] += value
            for buckets, bucket in ((hours, minute[:13]), (minutes, minute)):
                pair = buckets.setdefault(bucket, [0, 0])
                pair[0] += total
                pair[1] += 1
            last_ts = ts if last_ts is None else max(last_ts, ts)
            count += 1
            if count >= BATCH:
                yield daily, hours, minutes, last_ts
                daily, hours, minutes, last_ts, count = {}, {}, {}, None, 0
    yield daily, hours, minutes, last_ts


def scan(cache, path, progress=None):
    files = _inventory(path)
    stats = ScanStats()
    cache.replace_usage_batches("pi", path, _batches(files, stats, progress))
    return stats


check = check_schema
