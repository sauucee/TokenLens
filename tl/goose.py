"""Read Goose request usage from its SQLite ledger.

Pinned contract: block/goose 9bbd8136fd893031fddde06e3b11a19f8c8e0c77,
session/session_manager.rs and oi-kit-provider-types/conversation/token_usage.rs.
The ledger includes compaction; session aggregates duplicate these requests.
"""
import math
import os
import sys

from .collector_utils import BATCH, PROGRESS_EVERY, UNKNOWN, ScanStats, SchemaError, SourceTotals, minute_of
from .db import ro_open

NEED = ("session_id", "created_timestamp", "model", "input_tokens",
        "output_tokens", "cache_read_tokens", "cache_write_tokens")


def _path(home=None):
    isolated = bool(home or os.environ.get("TOKENLENS_HOME"))
    root = home or os.environ.get("TOKENLENS_HOME") or os.path.expanduser("~")
    override = os.environ.get("GOOSE_PATH_ROOT") if not isolated else None
    if override and os.path.isabs(override):
        return os.path.join(override, "data", "sessions", "sessions.db")
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA") if not isolated else None
        base = appdata or os.path.join(root, "AppData", "Roaming")
        return os.path.join(base, "Block", "goose", "data", "sessions", "sessions.db")
    # Goose pins etcetera 0.11, whose default is XDG even on macOS.
    data = os.environ.get("XDG_DATA_HOME") if not isolated else None
    if not data or not os.path.isabs(data):
        data = os.path.join(root, ".local", "share")
    return os.path.join(data, "goose", "sessions", "sessions.db")


def discover(home=None):
    path = _path(home)
    return [path] if os.path.isfile(path) else []


def missing(home=None):
    path = _path(home)
    return [] if os.path.isfile(path) else [("goose", path, "not found")]


def _schema(con):
    names = {row[0] for row in con.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    if "usage_ledger" not in names:
        raise SchemaError("no usage_ledger table; session aggregates cannot provide request usage")
    columns = {row[1] for row in con.execute("PRAGMA table_info(usage_ledger)")}
    absent = [name for name in NEED if name not in columns]
    if absent:
        raise SchemaError(f"usage_ledger missing columns: {absent}")


def check_schema(path):
    con = ro_open(path)
    try:
        try:
            _schema(con)
        except SchemaError as exc:
            return False, str(exc), {}
        count = con.execute("SELECT COUNT(*) FROM usage_ledger").fetchone()[0]
        return True, "usage_ledger request rows", {"ledger_rows": count}
    finally:
        con.close()


def _counters(values, stats):
    if any(value is None for value in values):
        stats.bump("null_counters")
    values = tuple(0 if value is None else value for value in values)
    # SQLite permits arbitrary types in INTEGER columns. Do not truncate or
    # reinterpret malformed values as paid token counts.
    if not all(type(value) is int and abs(value) < 2**60 for value in values):
        stats.bump("invalid_counters")
        return None
    if min(values) < 0:
        stats.bump("negative_counters")
        values = tuple(max(0, value) for value in values)
    gross, output, read, write = values
    if gross < read + write:
        stats.bump("net_input_negative")
    return max(0, gross - read - write), output, read, write, 0


def _batches(cursor, stats, progress):
    report = 0
    totals = SourceTotals()
    while rows := cursor.fetchmany(BATCH):
        daily, hours, minutes = {}, {}, {}
        last_ts = None
        for sid, stamp, model, gross, output, read, write in rows:
            stats.rows += 1
            counters = _counters((gross, output, read, write), stats)
            if counters is None:
                continue
            try:
                if type(stamp) not in (int, float) or not math.isfinite(stamp):
                    raise ValueError("not an epoch timestamp")
                minute = minute_of(stamp)
            except (ValueError, OSError, OverflowError, TypeError):
                stats.bump("invalid_timestamp")
                continue
            total = sum(counters[:4])
            totals.add(counters, total)
            key = (str(sid) if sid is not None else UNKNOWN, model or UNKNOWN, minute[:10])
            values = daily.setdefault(key, [0] * 7)
            for index, value in enumerate((*counters, total, 1)):
                values[index] += value
            for buckets, bucket in ((hours, minute[:13]), (minutes, minute)):
                pair = buckets.setdefault(bucket, [0, 0])
                pair[0] += total
                pair[1] += 1
            if last_ts is None or stamp > last_ts:
                last_ts = stamp
        if progress and stats.rows // PROGRESS_EVERY > report:
            report = stats.rows // PROGRESS_EVERY
            progress(f"  goose … {stats.rows} ledger rows")
        yield daily, hours, minutes, last_ts


def scan(cache, path, progress=None):
    stats = ScanStats()
    con = ro_open(path)
    try:
        con.execute("BEGIN")
        _schema(con)
        cursor = con.execute("SELECT " + ",".join(NEED) + " FROM usage_ledger")
        cache.replace_usage_batches("goose", path, _batches(cursor, stats, progress))
    finally:
        con.close()
    return stats


check = check_schema
