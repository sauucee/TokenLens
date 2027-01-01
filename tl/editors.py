"""Local editor usage records; only usage metadata is retained in the cache."""
import glob
import json
import math
import os
from datetime import datetime

from .collector_utils import MAX_RECORD, UNKNOWN, ScanStats, SchemaError, minute_of

AGENTS = ("continue", "cline", "roo")
EXTENSIONS = {"cline": "saoudrizwan.claude-dev", "roo": "rooveterinaryinc.roo-cline"}
EDITORS = ("Code", "Code - Insiders", "VSCodium", "Code - OSS", "Cursor", "Windsurf")
COUNTERS = ("tokensIn", "tokensOut", "cacheReads", "cacheWrites")
MAX_SQLITE_INTEGER = 2 ** 63 - 1


def _dedup(items):
    seen, result = set(), []
    for agent, path in items:
        identity = (agent, os.path.normcase(os.path.realpath(path)))
        if identity not in seen:
            seen.add(identity)
            result.append((agent, path))
    return result


def _locations(home):
    isolated = bool(home or os.getenv("TOKENLENS_HOME"))
    root = home or os.getenv("TOKENLENS_HOME") or os.path.expanduser("~")
    config = (None if isolated else os.getenv("XDG_CONFIG_HOME")) or os.path.join(root, ".config")
    roaming = (None if isolated else os.getenv("APPDATA")) or os.path.join(root, "AppData", "Roaming")
    bases = (config, os.path.join(root, "Library", "Application Support"), roaming)
    users = [os.path.join(base, editor, "User") for base in bases for editor in EDITORS]
    users += [os.path.join(root, server, "data", "User")
              for server in (".vscode-server", ".vscode-server-insiders")]
    cont = None if isolated else os.getenv("CONTINUE_GLOBAL_DIR")
    cont = os.path.abspath(os.path.expanduser(cont)) if cont else os.path.join(root, ".continue")
    patterns = [("continue", os.path.join(glob.escape(cont), "dev_data", "*", "tokensGenerated.jsonl")),
                ("continue", os.path.join(glob.escape(cont), "dev_data", "tokens_generated.jsonl"))]
    for agent, extension in EXTENSIONS.items():
        override = None if isolated else os.getenv("TOKENLENS_" + agent.upper() + "_DIR")
        if override:
            base = glob.escape(os.path.abspath(os.path.expanduser(override)))
            patterns.extend((agent, pattern) for pattern in (
                os.path.join(base, "tasks", "*", "ui_messages.json"),
                os.path.join(base, "*", "ui_messages.json"),
                os.path.join(base, "ui_messages.json")))
            continue
        for user in users:
            base = glob.escape(user)
            patterns.extend((agent, os.path.join(storage, extension, "tasks", "*", "ui_messages.json"))
                            for storage in (os.path.join(base, "globalStorage"),
                                            os.path.join(base, "profiles", "*", "globalStorage")))
    return patterns


def discover(home=None):
    """Find local editor usage files, including VS Code profiles and remotes.

    TOKENLENS_CLINE_DIR and TOKENLENS_ROO_DIR accept an extension storage
    directory or its tasks directory. Explicit homes ignore all overrides.
    """
    return _dedup((agent, path) for agent, pattern in _locations(home)
                  for path in sorted(glob.glob(pattern)) if os.path.isfile(path))


def missing(home=None):
    found = {agent for agent, _ in discover(home)}
    patterns = _locations(home)
    return [(agent, next(path for name, path in patterns if name == agent),
             "no local usage files") for agent in AGENTS if agent not in found]


def _numbers(row, keys, stats):
    values = tuple(row.get(key, 0) for key in keys)
    if any(isinstance(value, bool) or not isinstance(value, (int, float))
           or value < 0 or value > MAX_SQLITE_INTEGER
           or not math.isfinite(value) or int(value) != value
           for value in values) or sum(values) > MAX_SQLITE_INTEGER:
        stats.bump("invalid_counters")
        return None
    return tuple(int(value) for value in values)


def _timestamp(value, stats, iso=False):
    try:
        if iso:
            if not isinstance(value, str):
                raise ValueError()
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                raise ValueError()
            ts = parsed.timestamp()
        else:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError()
            ts = value / 1000.0
        if not math.isfinite(ts):
            raise ValueError()
        minute_of(ts)
        return ts
    except (ValueError, OverflowError, OSError):
        stats.bump("missing_or_invalid_timestamp")
        return None


def _continue_events(path, stats):
    recognized = valid = malformed = 0
    with open(path, "rb") as stream:
        oversized = False
        while True:
            raw = stream.readline(MAX_RECORD)
            if not raw:
                break
            if oversized or (len(raw) == MAX_RECORD and not raw.endswith(b"\n")):
                if not oversized:
                    stats.bump("oversized_record")
                    malformed += 1
                oversized = not raw.endswith(b"\n")
                continue
            if not raw.strip():
                continue
            try:
                row = json.loads(raw)
            except (ValueError, RecursionError):
                stats.bump("invalid_json")
                malformed += 1
                continue
            if not isinstance(row, dict):
                continue
            if row.get("eventName") != "tokensGenerated" and not (
                    "promptTokens" in row and "generatedTokens" in row):
                continue
            recognized += 1
            if row.get("schema") != "0.2.0":
                stats.bump("unsupported_schema")
                continue
            if not all(key in row for key in ("promptTokens", "generatedTokens")):
                stats.bump("missing_counters")
                continue
            ts = _timestamp(row.get("timestamp"), stats, iso=True)
            if ts is None:
                continue
            values = _numbers(row, ("promptTokens", "generatedTokens"), stats)
            if values is None:
                continue
            valid += 1
            model = row.get("model")
            yield UNKNOWN, model if isinstance(model, str) and model else UNKNOWN, ts, (*values, 0, 0, 0)
    if not valid and (recognized or malformed):
        raise SchemaError("no valid Continue 0.2.0 usage; unknown schemas and untimed 0.1.0 logs are unsupported")


def _payload(row, stats):
    try:
        value = json.loads(row.get("text") or "{}")
        if isinstance(value, dict):
            return value
    except (ValueError, TypeError, RecursionError):
        pass
    stats.bump("invalid_usage_json")
    return None


def _messages(path):
    try:
        with open(path, encoding="utf-8") as stream:
            rows = json.load(stream)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise SchemaError("invalid or incomplete ui_messages.json array") from exc
    if not isinstance(rows, list):
        raise SchemaError("ui_messages.json must contain a message array")
    # A ts identifies a mutable UI message. Prefer its highest seq, then the
    # last representation. Equal usage on different messages is not a duplicate.
    result, indices = [], {}
    for row in rows:
        if not isinstance(row, dict) or row.get("type") != "say":
            continue
        if row.get("say") not in ("api_req_started", "api_req_finished",
                                  "deleted_api_reqs", "subagent_usage"):
            continue
        row = {key: row[key] for key in ("type", "say", "ts", "text", "seq", "modelInfo") if key in row}
        stamp = row.get("ts")
        key = (row.get("say"), stamp) if isinstance(stamp, (int, float)) else None
        if key is None or key not in indices:
            if key is not None:
                indices[key] = len(result)
            result.append(row)
        else:
            index = indices[key]
            seq = row.get("seq", 0)
            previous = result[index].get("seq", 0)
            if not isinstance(seq, (int, float)):
                seq = 0
            if not isinstance(previous, (int, float)):
                previous = 0
            if seq >= previous:
                result[index] = row
    return result


def _editor_events(agent, path, stats):
    rows = _messages(path)
    payloads = [_payload(row, stats) for row in rows]
    if agent == "roo":
        stack = []
        for index, row in enumerate(rows):
            if row["say"] == "api_req_started":
                stack.append(index)
            elif row["say"] == "api_req_finished" and stack:
                start = stack.pop()
                payloads[start] = {**(payloads[start] or {}), **(payloads[index] or {})}
    else:
        # Cline combines each start with the next finish, then resumes after
        # that finish. Intervening starts remain as their original UI records.
        index = 0
        while index < len(rows):
            if rows[index]["say"] == "api_req_started" and payloads[index] is not None:
                for finish in range(index + 1, len(rows)):
                    if rows[finish]["say"] == "api_req_finished":
                        payloads[index] = {**payloads[index], **(payloads[finish] or {})}
                        index = finish
                        break
            index += 1
    sid = os.path.basename(os.path.dirname(path)) or UNKNOWN
    valid = 0
    for row, usage in zip(rows, payloads):
        kind = row["say"]
        if kind == "api_req_finished" or (agent == "roo" and kind != "api_req_started"):
            continue
        if usage is None or not any(key in usage for key in COUNTERS):
            continue
        values = _numbers(usage, COUNTERS, stats)
        if values is None:
            continue
        inp, out, read, write = values
        if agent == "roo" and (read or write):
            # 3.29 stores provider input; 3.30 stores gross input. The persisted
            # payload shape (including apiProtocol) is identical across this
            # change, so cache-bearing rows cannot be normalized reliably.
            raise SchemaError("Roo cached-token accounting is ambiguous across unversioned histories")
        model = UNKNOWN
        info = row.get("modelInfo")
        if agent == "cline" and kind == "api_req_started" and isinstance(info, dict):
            mid = info.get("modelId")
            if isinstance(mid, str) and mid:
                model = mid
        # Deleted aggregates no longer carry the original requests or times.
        ts = None if kind == "deleted_api_reqs" else _timestamp(row.get("ts"), stats)
        if kind == "deleted_api_reqs":
            stats.notes = "deleted-request timing and models are unavailable; retained in unknown day"
        elif kind == "subagent_usage" and not stats.notes:
            stats.notes = "subagent totals have no model or reliable cache breakdown"
        valid += 1
        yield sid, model, ts, (inp, out, read, write, 0)
    if not valid and any(stats.anomalies.get(key) for key in ("invalid_usage_json", "invalid_counters")):
        raise SchemaError("no valid editor usage records; malformed accounting payloads")


def _aggregate(events, stats):
    daily, hours, minutes = {}, {}, {}
    totals = [0] * 7
    last_ts = None
    for sid, model, ts, counters in events:
        stats.rows += 1
        total = sum(counters)
        minute = minute_of(ts) if ts is not None else None
        key = (sid, model, minute[:10] if minute else UNKNOWN)
        values = daily.setdefault(key, [0] * 7)
        for index, amount in enumerate((*counters, total, 1)):
            values[index] += amount
            totals[index] += amount
        # Source-wide nonnegative sums also bound reports spanning dates.
        if max(totals) > MAX_SQLITE_INTEGER:
            raise SchemaError("editor usage exceeds SQLite integer range")
        if minute:
            for buckets, key in ((hours, minute[:13]), (minutes, minute)):
                values = buckets.setdefault(key, [0, 0])
                values[0] += total
                values[1] += 1
                if max(values) > MAX_SQLITE_INTEGER:
                    raise SchemaError("editor usage exceeds SQLite integer range")
            last_ts = max(last_ts if last_ts is not None else ts, ts)
    return daily, hours, minutes, last_ts


def scan(cache, agent, path, progress=None):
    """Rebuild one source atomically using its persisted usage counters.

    Cline stores uncached input. Roo is supported only without cache counters:
    unversioned cached histories have incompatible input semantics. Neither
    format exposes a separate reasoning counter.
    """
    if agent not in AGENTS:
        raise SchemaError("unsupported editor agent: " + agent)
    stats = ScanStats()
    events = _continue_events(path, stats) if agent == "continue" else _editor_events(agent, path, stats)
    daily, hours, minutes, last_ts = _aggregate(events, stats)
    cache.replace_usage(agent, path, daily, hours=hours, minutes=minutes, last_ts=last_ts)
    if progress:
        progress(f"  {agent} … {stats.rows} usage records")
    return stats


def check(agent, path):
    if agent not in AGENTS:
        return False, "unsupported editor agent: " + agent, {}
    stats = ScanStats()
    try:
        records = _continue_events(path, stats) if agent == "continue" else _editor_events(agent, path, stats)
        _aggregate(records, stats)
    except (SchemaError, OSError) as exc:
        return False, str(exc), {}
    detail = "Continue timestamped tokensGenerated JSONL" if agent == "continue" else "editor ui_messages.json usage array"
    if stats.anomaly_text:
        detail += "; " + stats.anomaly_text
    return True, detail, {"usage_events": stats.rows}
