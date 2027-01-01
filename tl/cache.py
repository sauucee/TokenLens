"""Our writable cache: source registry, usage rollups, delta state.

Collectors write only to this cache. Agent databases stay read-only.
Canonical counter order everywhere: (input, output, cache_read, cache_write,
reasoning).
"""
import os
import sqlite3
import time
from contextlib import contextmanager, nullcontext
from .db import readonly_uri

SCHEMA_VERSION = "4"


class Cache:
    def __init__(self, path, *, readonly=False):
        self.path = path
        self._batch = False
        if readonly and os.path.isfile(path) and os.path.getsize(path):
            # A report reads one consistent snapshot even during a scan. It
            # must not take a write lock just to check the schema version.
            self.con = sqlite3.connect(readonly_uri(path), uri=True, timeout=5.0)
            self.con.execute('BEGIN')
            return
        if readonly:
            path = ':memory:'  # no cache yet, report honest zeroes
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, mode=0o700, exist_ok=True)
        if path != ':memory:':
            # The cache contains local file paths and session IDs. Create it
            # privately, even with a permissive user umask.
            try:
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                pass
            else:
                os.close(fd)
        self.con = sqlite3.connect(path, timeout=5.0)
        self.con.execute("PRAGMA journal_mode = WAL")
        self.con.execute("PRAGMA synchronous = NORMAL")
        self._create()

    def _create(self):
        self.con.executescript("""
            CREATE TABLE IF NOT EXISTS meta(
                key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS sources(
                agent TEXT NOT NULL, path TEXT NOT NULL,
                mtime REAL, size INTEGER, scanned_at REAL,
                rows_seen INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'ok', error TEXT,
                PRIMARY KEY(agent, path));
            CREATE TABLE IF NOT EXISTS usage(
                agent TEXT NOT NULL, source TEXT NOT NULL,
                session_id TEXT NOT NULL, model TEXT NOT NULL, day TEXT NOT NULL,
                input INTEGER NOT NULL, output INTEGER NOT NULL,
                cache_read INTEGER NOT NULL, cache_write INTEGER NOT NULL,
                reasoning INTEGER NOT NULL, total INTEGER NOT NULL,
                events INTEGER NOT NULL,
                PRIMARY KEY(agent, source, session_id, model, day));
            CREATE INDEX IF NOT EXISTS usage_day ON usage(day);
            CREATE INDEX IF NOT EXISTS usage_agent_day ON usage(agent, day);
            CREATE INDEX IF NOT EXISTS usage_session ON usage(agent, session_id);
            CREATE TABLE IF NOT EXISTS seen(
                agent TEXT NOT NULL, source TEXT NOT NULL,
                session_id TEXT NOT NULL, model TEXT NOT NULL,
                input INTEGER NOT NULL, output INTEGER NOT NULL,
                cache_read INTEGER NOT NULL, cache_write INTEGER NOT NULL,
                reasoning INTEGER NOT NULL, seen_at REAL NOT NULL,
                PRIMARY KEY(agent, source, session_id, model));
            CREATE TABLE IF NOT EXISTS usage_hour(
                agent TEXT NOT NULL, source TEXT NOT NULL,
                hour TEXT NOT NULL,
                total INTEGER NOT NULL, events INTEGER NOT NULL,
                PRIMARY KEY(agent, source, hour));
            CREATE INDEX IF NOT EXISTS usage_hour_hour ON usage_hour(hour);
            CREATE TABLE IF NOT EXISTS usage_minute(
                agent TEXT NOT NULL, source TEXT NOT NULL,
                minute TEXT NOT NULL,
                total INTEGER NOT NULL, events INTEGER NOT NULL,
                PRIMARY KEY(agent, source, minute));
            CREATE INDEX IF NOT EXISTS usage_minute_minute
                ON usage_minute(minute);
            CREATE TABLE IF NOT EXISTS activity(
                agent TEXT PRIMARY KEY, last_ts REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS codex_files(
                root TEXT NOT NULL, path TEXT NOT NULL, session_id TEXT NOT NULL,
                mtime_ns INTEGER NOT NULL, size INTEGER NOT NULL,
                last_ts REAL, events INTEGER NOT NULL, checkpoint TEXT,
                PRIMARY KEY(root, path));
            CREATE TABLE IF NOT EXISTS import_events(
                source TEXT NOT NULL, harness TEXT NOT NULL,
                event_id TEXT NOT NULL, timestamp REAL NOT NULL,
                provider_total INTEGER, missing_counters TEXT NOT NULL,
                PRIMARY KEY(source, harness, event_id));
            CREATE TABLE IF NOT EXISTS provider_usage(
                agent TEXT NOT NULL, source TEXT NOT NULL,
                event_id TEXT NOT NULL, provider_total INTEGER NOT NULL,
                PRIMARY KEY(agent, source, event_id));
        """)
        # Serialize upgrades with a simultaneous manual or scheduled scan.
        self.con.execute('BEGIN IMMEDIATE')
        version = self.con.execute(
            "SELECT value FROM meta WHERE key='schema_version'").fetchone()
        if version == ('1',):
            # Recompute incorrect ZCode time buckets and backfill OpenCode on
            # the next scan, retaining every cumulative session baseline.
            self.con.execute("UPDATE sources SET mtime=NULL WHERE agent IN ('zcode','opencode')")
        if version == ('2',):
            # Keep existing rollups. Each active file gets a checkpoint on
            # its first subsequent change, without rescanning old sessions.
            if 'checkpoint' not in {r[1] for r in self.con.execute('PRAGMA table_info(codex_files)')}:
                self.con.execute('ALTER TABLE codex_files ADD COLUMN checkpoint TEXT')
        if not version or version in (('1',), ('2',), ('3',)):
            self.con.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES('schema_version', ?)",
                (SCHEMA_VERSION,))
        self.con.commit()

    def close(self):
        self.con.close()

    def commit(self):
        if not self._batch:
            self.con.commit()

    @contextmanager
    def source_transaction(self):
        """Publish a source's rollups, delta state and fingerprint together."""
        with self.con:
            self.con.execute('BEGIN IMMEDIATE')
            self._batch = True
            try:
                yield
            finally:
                self._batch = False

    # --- source registry ---------------------------------------------------
    def source_state(self, agent, path):
        """(mtime, size, scanned_at, rows_seen, status, error) or None."""
        return self.con.execute(
            "SELECT mtime, size, scanned_at, rows_seen, status, error"
            " FROM sources WHERE agent=? AND path=?", (agent, path)).fetchone()

    def match_sources(self, discovered):
        """Return stable source keys and any missing entries with saved history."""
        registered = set(self.con.execute('SELECT agent, path FROM sources'))
        missing = registered.difference(discovered)
        if not missing:
            return discovered, []
        # A Windows short name, junction or symlink can change the spelling
        # without changing the source. Verify identity only for a new path,
        # and keep the existing key (including its incremental checkpoints).
        matched = []
        for agent, path in discovered:
            if (agent, path) not in registered:
                for prior_agent, old in sorted(missing):
                    if agent != prior_agent:
                        continue
                    try:
                        if os.path.samefile(old, path):
                            path = old
                            missing.remove((agent, old))
                            break
                    except OSError:
                        pass  # No longer accessible. Keep its history separate.
            matched.append((agent, path))
        return matched, sorted(missing)

    def mark_source(self, agent, path, mtime, size, rows_seen,
                    status="ok", error=None):
        self.con.execute(
            "INSERT OR REPLACE INTO sources(agent, path, mtime, size, scanned_at,"
            " rows_seen, status, error) VALUES(?,?,?,?,?,?,?,?)",
            (agent, path, mtime, size, time.time(), rows_seen, status, error))
        self.commit()

    # --- usage rollup -------------------------------------------------------
    def replace_usage(self, agent, path, agg, hours=None, last_ts=None,
                      minutes=None):
        """Atomically replace all usage rows for one source.

        agg: {(session_id, model, day): (i, o, cr, cw, r, total, events)}
        hours: {hour_bucket: (total, events)} — same accounting as usage.
        minutes: {minute_bucket 'YYYY-MM-DDTHH:MM': (total, events)} — same
        accounting, finer grain for the actual last-60-minutes burn.
        last_ts: newest source timestamp seen (epoch seconds) for the
        activity dot. Used by the stateless agents (hermes ledger, zcode
        per-request rows): a full re-aggregation per scan keeps past days
        stable and idempotent.
        """
        self.replace_usage_batches(agent, path, [(agg, hours, minutes, last_ts)])

    def replace_usage_batches(self, agent, path, batches):
        """Replace one source once, merging repeated keys across bounded batches."""
        # The CLI transaction also covers the source fingerprint. Standalone
        # collectors need the same rollback guarantee if a later batch fails.
        with nullcontext() if self._batch else self.con:
            for table in ('usage', 'usage_hour', 'usage_minute'):
                self.con.execute(f'DELETE FROM {table} WHERE agent=? AND source=?', (agent, path))
            for agg, hours, minutes, last_ts in batches:
                self.append_usage(agent, path, agg, hours, minutes)
                if last_ts is not None:
                    self._touch_activity(agent, last_ts)

    def append_usage(self, agent, path, agg, hours, minutes):
        """Add a batch of new events inside the caller's source transaction."""
        self.con.executemany(
            "INSERT INTO usage(agent, source, session_id, model, day, input,"
            " output, cache_read, cache_write, reasoning, total, events)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(agent, source, session_id, model, day) DO UPDATE SET"
            " input=input+excluded.input, output=output+excluded.output,"
            " cache_read=cache_read+excluded.cache_read,"
            " cache_write=cache_write+excluded.cache_write,"
            " reasoning=reasoning+excluded.reasoning,"
            " total=total+excluded.total, events=events+excluded.events",
            ((agent, path, sid, model, day, *values)
             for (sid, model, day), values in agg.items()))
        for unit, pairs in (('hour', hours), ('minute', minutes)):
            if pairs:
                self.con.executemany(
                    f"INSERT INTO usage_{unit}(agent,source,{unit},total,events)"
                    " VALUES(?,?,?,?,?)"
                    f" ON CONFLICT(agent,source,{unit}) DO UPDATE SET"
                    " total=total+excluded.total,events=events+excluded.events",
                    ((agent, path, key, *values) for key, values in pairs.items()))

    def _touch_activity(self, agent, last_ts):
        self.con.execute(
            "INSERT INTO activity(agent, last_ts) VALUES(?,?)"
            " ON CONFLICT(agent) DO UPDATE SET last_ts=excluded.last_ts"
            " WHERE excluded.last_ts > activity.last_ts", (agent, last_ts))

    def add_usage_delta(self, agent, path, key, deltas, hour=None, ts=None,
                        minute=None):
        """Accumulate one delta into the rollup (opencode incremental mode).

        key: (session_id, model, day); deltas: (i, o, cr, cw, r).
        hour: hour bucket for this delta; minute: minute bucket for the
        actual last-60-minutes burn; ts: its epoch seconds.
        total = sum of all five (opencode counters are independent).
        """
        sid, model, day = key
        i, o, cr, cw, r = deltas
        total = i + o + cr + cw + r
        self.con.execute(
            "INSERT INTO usage(agent, source, session_id, model, day, input,"
            " output, cache_read, cache_write, reasoning, total, events)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,1)"
            " ON CONFLICT(agent, source, session_id, model, day) DO UPDATE SET"
            " input=input+excluded.input, output=output+excluded.output,"
            " cache_read=cache_read+excluded.cache_read,"
            " cache_write=cache_write+excluded.cache_write,"
            " reasoning=reasoning+excluded.reasoning,"
            " total=total+excluded.total, events=events+1",
            (agent, path, sid, model, day, i, o, cr, cw, r, total))
        self.add_buckets(agent, path, hour, minute, total, ts)

    def add_buckets(self, agent, path, hour, minute, total, ts):
        """Record one event's time breakdown without modifying daily totals."""
        if hour is not None and total:
            self.con.execute(
                "INSERT INTO usage_hour(agent, source, hour, total, events)"
                " VALUES(?,?,?,?,1)"
                " ON CONFLICT(agent, source, hour) DO UPDATE SET"
                " total=total+excluded.total, events=events+1",
                (agent, path, hour, total))
        if minute is not None and total:
            self.con.execute(
                "INSERT INTO usage_minute(agent, source, minute, total, events)"
                " VALUES(?,?,?,?,1)"
                " ON CONFLICT(agent, source, minute) DO UPDATE SET"
                " total=total+excluded.total, events=events+1",
                (agent, path, minute, total))
        if ts is not None:
            self._touch_activity(agent, ts)

    # --- seen (delta state for cumulative sources) --------------------------
    def session_baseline(self, agent, path, sid):
        """Pick the newest counters even if a legacy cache kept multiple models."""
        row = self.con.execute(
            "SELECT input, output, cache_read, cache_write, reasoning, model FROM seen"
            " WHERE agent=? AND source=? AND session_id=?"
            " ORDER BY seen_at DESC, model DESC LIMIT 1", (agent, path, sid)).fetchone()
        return (row[:5], row[5]) if row else None

    def all_seen(self, agent, path):
        out = {}
        for sid, model, i, o, cr, cw, r, seen_at in self.con.execute(
                "SELECT session_id, model, input, output, cache_read,"
                " cache_write, reasoning, seen_at FROM seen"
                " WHERE agent=? AND source=?", (agent, path)):
            out[(sid, model)] = ((i, o, cr, cw, r), seen_at)
        return out

    def set_seen(self, agent, path, sid, model, counters, seen_at=None):
        i, o, cr, cw, r = counters
        self.con.execute(
            "INSERT OR REPLACE INTO seen(agent, source, session_id, model, input,"
            " output, cache_read, cache_write, reasoning, seen_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (agent, path, sid, model, i, o, cr, cw, r, seen_at or time.time()))

    # --- reporting queries ----------------------------------------------------
    def day_summary(self, day):
        """All totals computed INSIDE SQLite (SUM/GROUP BY) — never by
        fetching rows and looping in Python. Returns a dict."""
        total = self.con.execute(
            "SELECT COALESCE(SUM(total), 0) FROM usage WHERE day=?",
            (day,)).fetchone()[0]
        sessions = self.con.execute(
            "SELECT COUNT(*) FROM (SELECT DISTINCT agent, session_id FROM usage"
            " WHERE day=? AND total>0)", (day,)).fetchone()[0]
        agents = self.con.execute(
            "SELECT agent, COUNT(DISTINCT session_id), SUM(total)"
            " FROM usage WHERE day=? AND total>0 GROUP BY agent ORDER BY SUM(total) DESC",
            (day,)).fetchall()
        models = self.con.execute(
            "SELECT agent, model, COUNT(DISTINCT session_id), SUM(input),"
            " SUM(output), SUM(cache_read), SUM(cache_write), SUM(reasoning),"
            " SUM(total)"
            " FROM usage WHERE day=? AND total>0 GROUP BY agent, model"
            " ORDER BY agent, SUM(total) DESC", (day,)).fetchall()
        return {"total": total, "sessions": sessions,
                "agents": agents, "models": models}

    def day_usage(self, day):
        """(agent_rows, model_rows, session_count) for one local day."""
        s = self.day_summary(day)
        return s["agents"], s["models"], s["sessions"]

    # --- window/history queries (all SQLite SUM/GROUP BY) -------------------
    def history(self):
        """(agent, min_day, max_day, distinct_days, rows) for dated usage."""
        return self.con.execute(
            "SELECT agent, MIN(day), MAX(day), COUNT(DISTINCT day), COUNT(*)"
            " FROM usage WHERE total>0 AND day BETWEEN '0001-01-01' AND '9999-12-31'"
            " GROUP BY agent ORDER BY agent").fetchall()

    def window_totals(self, start_day, end_day):
        """(total, sessions) for an inclusive day range."""
        total = self.con.execute(
            "SELECT COALESCE(SUM(total), 0) FROM usage"
            " WHERE day >= ? AND day <= ?", (start_day, end_day)).fetchone()[0]
        sessions = self.con.execute(
            "SELECT COUNT(*) FROM (SELECT DISTINCT agent, session_id FROM usage"
            " WHERE day >= ? AND day <= ? AND total>0)", (start_day, end_day)).fetchone()[0]
        return total, sessions

    def daily_totals(self, start_day, end_day):
        """[(day, total)] — days with no rows are absent (fill in caller)."""
        return self.con.execute(
            "SELECT day, SUM(total) FROM usage WHERE day >= ? AND day <= ?"
            " GROUP BY day", (start_day, end_day)).fetchall()

    def agent_window_totals(self, start_day, end_day):
        """[(agent, sessions, total, distinct_days)] ordered by total DESC."""
        return self.con.execute(
            "SELECT agent, COUNT(DISTINCT session_id), SUM(total),"
            " COUNT(DISTINCT day)"
            " FROM usage WHERE day >= ? AND day <= ? AND total>0 GROUP BY agent"
            " ORDER BY SUM(total) DESC", (start_day, end_day)).fetchall()

    def recent_agent_totals(self, today):
        """Rank positive token counts for both menu periods in one pass.

        Only today's menu needs distinct sessions. Avoid building temporary
        session and day indexes for the longer, overlapping periods.
        """
        from datetime import timedelta
        week = (today - timedelta(days=6)).isoformat()
        month = (today - timedelta(days=29)).isoformat()
        rows = self.con.execute(
            "SELECT agent, SUM(CASE WHEN day >= ? THEN total ELSE 0 END), SUM(total)"
            " FROM usage WHERE day BETWEEN ? AND ? AND total > 0 GROUP BY agent",
            (week, month, today.isoformat())).fetchall()
        return {
            days: sorted(((row[0], row[column]) for row in rows if row[column]),
                         key=lambda pair: (pair[1], pair[0]), reverse=True)
            for days, column in ((7, 1), (30, 2))
        }

    def top_sessions(self, limit, start_day='', end_day='9999-12-31'):
        """Rank whole sessions. Label each with its highest-usage model."""
        return self.con.execute('''
            WITH models AS (
                SELECT agent, session_id, model,
                       MIN(CASE WHEN day BETWEEN '0001-01-01' AND '9999-12-31'
                                THEN day END) AS first,
                       MAX(CASE WHEN day BETWEEN '0001-01-01' AND '9999-12-31'
                                THEN day END) AS last,
                       SUM(input) AS i, SUM(output) AS o, SUM(cache_read) AS cr,
                       SUM(cache_write) AS cw, SUM(reasoning) AS r, SUM(total) AS amount,
                       ROW_NUMBER() OVER (PARTITION BY agent, session_id
                                          ORDER BY SUM(total) DESC, model) AS pos
                FROM usage WHERE day BETWEEN ? AND ? AND total > 0
                GROUP BY agent, session_id, model
            )
            SELECT agent, session_id, MAX(CASE WHEN pos=1 THEN model END),
                   COALESCE(MIN(first), '(unknown)'), COALESCE(MAX(last), '(unknown)'),
                   SUM(i), SUM(o), SUM(cr), SUM(cw), SUM(r), SUM(amount)
            FROM models GROUP BY agent, session_id
            ORDER BY SUM(amount) DESC, MAX(last) DESC, agent, session_id LIMIT ?
        ''', (start_day, end_day, limit)).fetchall()

    def session_usage(self, agent, session_id):
        """All usage rows for one session (proof support)."""
        return self.con.execute(
            "SELECT model, day, input, output, cache_read, cache_write,"
            " reasoning, total, events FROM usage"
            " WHERE agent=? AND session_id=? ORDER BY day, model",
            (agent, session_id)).fetchall()

    def usage_row_count(self):
        return self.con.execute("SELECT COUNT(*) FROM usage").fetchone()[0]

    def last_scan_at(self):
        return self.con.execute("SELECT MAX(scanned_at) FROM sources").fetchone()[0]

    # --- hourly / activity / breakdown queries ------------------------------
    def hour_totals(self, start_hour, end_hour):
        """[(hour, total)] GROUP BY hour over an inclusive bucket range
        (hour buckets are 'YYYY-MM-DDTHH')."""
        return self.con.execute(
            "SELECT hour, SUM(total) FROM usage_hour"
            " WHERE hour >= ? AND hour <= ? GROUP BY hour ORDER BY hour",
            (start_hour, end_hour)).fetchall()

    def minute_total(self, start_minute, end_minute):
        """SUM(total) over minute buckets in an inclusive range — the
        actual (non-extrapolated) burn for a 60-minute window. Buckets are
        'YYYY-MM-DDTHH:MM' local time; the caller picks exactly 60 buckets
        ending at the current minute."""
        return self.con.execute(
            "SELECT COALESCE(SUM(total), 0) FROM usage_minute"
            " WHERE minute >= ? AND minute <= ?",
            (start_minute, end_minute)).fetchone()[0]

    def window_counters(self, start_day, end_day):
        """(input, output, cache_read, cache_write, reasoning, total) summed
        over ALL agents for an inclusive day range — the aggregated
        input/cache/output split (cache = cache_read + cache_write)."""
        return self.con.execute(
            "SELECT COALESCE(SUM(input),0), COALESCE(SUM(output),0),"
            " COALESCE(SUM(cache_read),0), COALESCE(SUM(cache_write),0),"
            " COALESCE(SUM(reasoning),0), COALESCE(SUM(total),0)"
            " FROM usage WHERE day >= ? AND day <= ?",
            (start_day, end_day)).fetchone()

    def top_model_agent(self, start_day, end_day):
        """(agent, model, sessions, total) — top (agent, model) pair in a
        window, grouped by BOTH so a model name can never be confused with
        an agent name. None when the window is empty."""
        return self.con.execute(
            "SELECT agent, model, COUNT(DISTINCT session_id), SUM(total)"
            " FROM usage WHERE day >= ? AND day <= ? AND total>0"
            " GROUP BY agent, model ORDER BY SUM(total) DESC LIMIT 1",
            (start_day, end_day)).fetchone()

    def best_hour(self):
        """(hour, total) — best hour ever recorded, or None."""
        return self.con.execute(
            "SELECT hour, SUM(total) FROM usage_hour GROUP BY hour"
            " ORDER BY SUM(total) DESC LIMIT 1").fetchone()

    def agent_activity(self):
        """{agent: last_seen_epoch_seconds} — newest source timestamp."""
        return dict(self.con.execute(
            "SELECT agent, last_ts FROM activity").fetchall())

    def agent_window_counters(self, start_day, end_day):
        """[(agent, i, o, cr, cw, r, total)] GROUP BY agent — counter
        breakdown for a window. Counter semantics are PER AGENT (see
        FINDINGS.md): hermes/zcode input stored NET, reasoning subset of
        output; opencode all five independent."""
        return self.con.execute(
            "SELECT agent, SUM(input), SUM(output), SUM(cache_read),"
            " SUM(cache_write), SUM(reasoning), SUM(total) FROM usage"
            " WHERE day >= ? AND day <= ? AND total>0 GROUP BY agent"
            " ORDER BY SUM(total) DESC", (start_day, end_day)).fetchall()

    def top_models(self, start_day, end_day, limit=1):
        """[(model, sessions, total)] ordered by total DESC."""
        return self.con.execute(
            "SELECT model, COUNT(*), SUM(amount) FROM ("
            " SELECT model, SUM(total) AS amount FROM usage"
            " WHERE day BETWEEN ? AND ? AND total>0 GROUP BY agent,session_id,model)"
            " GROUP BY model ORDER BY SUM(amount) DESC, model LIMIT ?",
            (start_day, end_day, limit)).fetchall()

    def biggest_session(self, start_day, end_day):
        """(agent, session_id, model, total) — biggest single session in the
        window, or None. Duration unavailable in cache (honest omission)."""
        rows = self.top_sessions(1, start_day, end_day)
        return (*rows[0][:3], rows[0][-1]) if rows else None

    def record_day(self):
        """(day, total) — biggest dated day over cached history, or None."""
        return self.con.execute(
            "SELECT day, SUM(total) FROM usage"
            " WHERE day BETWEEN '0001-01-01' AND '9999-12-31' GROUP BY day"
            " ORDER BY SUM(total) DESC LIMIT 1").fetchone()

    def daily_totals_all(self):
        """[(day, total)] over all history, chronological — streaks/recap."""
        return self.con.execute(
            "SELECT day, SUM(total) FROM usage"
            " WHERE day BETWEEN '0001-01-01' AND '9999-12-31' GROUP BY day ORDER BY day"
        ).fetchall()
