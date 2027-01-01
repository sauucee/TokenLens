"""TokenLens CLI: doctor · scan · today · sessions · status. Plain output, result first."""
import os
import sqlite3
import sys
import time
from contextlib import closing
from datetime import date, datetime, timedelta

from . import discover
from .cache import Cache
from .db import directory_state, file_state
from .report import AGENT_NAMES, daily_series, details, model_label as _model_label

MARKS = {"scanned": "ok  ", "skipped": "skip", "missing": "MISS",
         "schema-error": "ERR ", "busy": "BUSY"}

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCAN_CMD = os.path.join(ROOT, 'tokenlens')  # absolute path for Argos
CLI_NAME = 'tokenlens'
if sys.platform == 'win32':
    CLI_NAME = (r'.\tokenlens-cli.exe' if os.path.isfile(os.path.join(ROOT, 'tokenlens-cli.exe'))
                else 'python -m tl.cli')

STALE_AFTER_S = 360  # a cache older than 6 minutes is marked stale


def cache_path():
    if override := os.getenv('TOKENLENS_CACHE'):
        return override
    if sys.platform == 'win32':
        return os.path.join(discover.windows_data_dir(), 'tokenlens.db')
    return os.path.join(ROOT, '.cache', 'tokenlens.db')


def _short(path):
    return path.replace(os.path.expanduser("~"), "~")


def _trunc(s, n):
    s = str(s)
    return s if len(s) <= n else s[:max(0, n - 2)] + ".."


def _stamp(ts, fmt="%Y-%m-%d %H:%M:%S"):
    return time.strftime(fmt, time.localtime(ts)) if ts else "never"


def _source_fingerprint(agent, path):
    return directory_state(path) if agent in ('pi', 'sdk') else file_state(path)


def _source_states(cache):
    """Per detected or previously scanned source: (agent, path, state, registry_row).

    Check each source's own scan age and file stat fingerprint. Directory
    inventories are verified only by scan/doctor; status never walks them.
    """
    out = []
    detected = discover.all_sources(read_settings=False)
    # Pi can configure its session root in settings.json. Status deliberately
    # never opens that file; retain previously scanned custom roots by stat.
    detected.extend((agent, path) for agent, path in cache.con.execute(
        "SELECT agent, path FROM sources WHERE agent='pi'")
        if (agent, path) not in detected and os.path.isdir(path))
    sources, unavailable = cache.match_sources(detected)
    for agent, path in sources:
        row = cache.source_state(agent, path)
        try:
            mtime, size = file_state(path)
        except OSError:
            out.append((agent, path, "missing", row))
            continue
        if row is None:
            state = "never scanned"
        elif row[4] != "ok":
            state = f"scan {row[4]}"
        elif not row[2] or time.time() - row[2] > STALE_AFTER_S:
            state = "stale"
        elif agent not in ('codex', 'pi', 'sdk') and (row[0], row[1]) != (mtime, size):
            state = "changed"
        else:
            state = "fresh"
        out.append((agent, path, state, row))
    # A removed volume, profile or Codex directory shouldn't silently appear
    # as fresh usage. Keep its last good snapshot and call out the missing path.
    for agent, path in unavailable:
        out.append((agent, path, 'missing', cache.source_state(agent, path)))
    return out


def _staleness(cache):
    return [(a, p, s) for a, p, s, _ in _source_states(cache) if s != "fresh"]


def _scan_one(cache, agent, path, force=False, progress=None):
    """(status, detail). Agent DB read-only; only the cache is written."""
    from .collectors import (SchemaError, scan_claude, scan_dsh, scan_hermes,
                             scan_opencode, scan_zcode)
    try:
        mtime, size = _source_fingerprint(agent, path)
    except OSError as e:
        cache.mark_source(agent, path, None, None, 0, "missing", str(e))
        return "missing", str(e)
    t0 = time.monotonic()
    try:
        with cache.source_transaction():
            prev = cache.source_state(agent, path)
            if (agent != 'codex' and not force and prev and prev[:2] == (mtime, size)
                    and prev[4] == 'ok'):
                if agent == 'gemini':
                    from .gemini import retire_legacy
                    retire_legacy(cache, path)
                cache.mark_source(agent, path, mtime, size, prev[3])
                return 'skipped', 'unchanged'
            if agent == 'codex':
                from .codex import scan_codex
                stats = scan_codex(cache, path, progress, force=force)
            elif agent == 'hermes':
                stats = scan_hermes(cache, path, progress)
            elif agent == 'zcode':
                stats = scan_zcode(cache, path, progress)
            elif agent == 'opencode':
                stats = scan_opencode(cache, path, progress)
            elif agent == 'claude':
                stats = scan_claude(cache, path, progress)
            elif agent == 'deepseek':
                stats = scan_dsh(cache, path, progress)
            elif agent in ('gemini', 'qwen', 'pi', 'goose', 'sdk'):
                from importlib import import_module
                module = import_module('.usage_import' if agent == 'sdk' else '.' + agent, __package__)
                stats = module.scan(cache, path, progress)
            elif agent in ('continue', 'cline', 'roo'):
                from . import editors
                stats = editors.scan(cache, agent, path, progress)
            else:
                raise SchemaError(f'unknown agent {agent}')
            cache.mark_source(agent, path, mtime, size, stats.rows)
            if agent == 'codex' and not force and prev and not stats.changed:
                return 'skipped', stats.notes
    except (SchemaError, sqlite3.Error, OSError, ValueError, TypeError, OverflowError) as exc:
        if isinstance(exc, OSError):
            status, detail = 'missing', str(exc)
        elif isinstance(exc, sqlite3.OperationalError) and (
                'locked' in str(exc) or 'busy' in str(exc)):
            status, detail = 'busy', str(exc)
        elif isinstance(exc, (ValueError, TypeError, OverflowError)):
            status, detail = 'schema-error', 'Invalid timestamp or token counter'
        else:
            status, detail = 'schema-error', str(exc)
        cache.mark_source(agent, path, mtime, size, 0, status, detail)
        return status, detail
    dt = time.monotonic() - t0
    detail = f"{stats.rows} rows in {dt:.1f}s"
    if stats.notes:
        detail += f" ({stats.notes})"
    if stats.anomalies:
        detail += f" | anomalies: {stats.anomaly_text}"
    return "scanned", detail


# --- commands -----------------------------------------------------------------
def cmd_import(args):
    from . import usage_import
    from .collectors import SchemaError
    directory = usage_import.root()
    try:
        usage_import.install(args.path, directory)
    except SchemaError as exc:
        print(f'Invalid usage export: {exc}', file=sys.stderr)
        return 2
    with closing(Cache(cache_path())) as cache:
        sources, _ = cache.match_sources([('sdk', directory)])
        status, detail = _scan_one(cache, *sources[0])
    print(f'[{MARKS[status]}] sdk — {detail}')
    return 0 if status in ('scanned', 'skipped') else 2


def cmd_doctor(args):
    from .codex import inventory
    from .collectors import check_schema
    cache = Cache(cache_path(), readonly=True)
    sources, unavailable = cache.match_sources(discover.all_sources())
    results = []
    for agent, path in sources:
        changed = False
        try:
            if agent == 'codex':
                ok, detail = True, 'local session and archive JSONL'
                files, fingerprint = inventory(path)
                counts = {'rollouts': len(files)}
                stored = cache.con.execute('SELECT value FROM meta WHERE key=?',
                                           ('codex_inventory:' + path,)).fetchone()
                changed = stored != (fingerprint,)
            else:
                ok, detail, counts = check_schema(agent, path)
        except (sqlite3.Error, OSError) as e:
            ok, detail, counts = False, f"open/read error: {e}", {}
        row = cache.source_state(agent, path)
        try:
            mtime, size = _source_fingerprint(agent, path)
        except OSError:
            mtime, size = None, None
        if row is None:
            cinfo = "cache: never scanned"
        elif row[4] != 'ok':
            cinfo = f'cache: {row[4]} ({row[5]})'
        elif not ok:
            cinfo = 'cache: could not verify source'
        elif changed or (agent != 'codex' and row[:2] != (mtime, size)):
            cinfo = "cache: STALE (source changed since scan)"
        elif _age_s(row[2]) is None or _age_s(row[2]) > STALE_AFTER_S:
            cinfo = f'cache: STALE (last scan {_age_text(row[2])})'
        else:
            cinfo = (f"cache: scanned {_stamp(row[2], '%H:%M:%S')}"
                     f" ({row[3]} rows) · fresh")
        results.append((agent, path, ok, detail, counts, cinfo))
    n_ok = sum(1 for r in results if r[2])
    missing = discover.expected_but_missing()

    print(f"TokenLens doctor — {_stamp(time.time())}")
    print(f"RESULT: {len(results)} sources found · {n_ok} schema OK ·"
          f" {len(results) - n_ok} errors · cache: {cache.usage_row_count():,}"
          f" usage rows")
    print()
    for agent, path, ok, detail, counts, cinfo in results:
        extra = " · ".join(f"{k}={v:,}" if isinstance(v, int) else f"{k}={v}"
                           for k, v in counts.items())
        print(f"[{'OK ' if ok else 'ERR'}] {agent:<9} {_short(path)}")
        print(f"       {detail}" + (f" · {extra}" if extra else ""))
        print(f"       {cinfo}")
    for agent, path in unavailable:
        print(f'[MISS] {agent:<9} {_short(path)} — unavailable, showing cached history')
    if missing:
        print()
        for agent, path, why in missing:
            print(f"[MISS] {agent:<9} {_short(path)} — {why}")
    cache.close()
    return 0 if results and n_ok == len(results) and not unavailable else (1 if results else 2)


def cmd_scan(args):
    cache = Cache(cache_path())
    sources, unavailable = cache.match_sources(discover.all_sources())
    if not sources:
        print(f"no usage sources found — check paths with {CLI_NAME} doctor")
        cache.close()
        return 1
    t0 = time.time()
    progress = None if args.quiet else (lambda m: print(m, flush=True))
    print(f"scanning {len(sources)} source(s)"
          + (" [force]" if args.force else "") + "…")
    counts = {k: 0 for k in MARKS}
    for agent, path in sources:
        status, detail = _scan_one(cache, agent, path, force=args.force,
                                   progress=progress)
        counts[status] = counts.get(status, 0) + 1
        print(f"[{MARKS[status]}] {agent:<9} {_short(path)} — {detail}")
    for agent, path in unavailable:
        # A successful format migration can retire a superseded cache entry.
        if cache.source_state(agent, path) is None:
            continue
        counts['missing'] += 1
        print(f'[MISS] {agent:<9} {_short(path)} — unavailable, kept cached history')
    dt = time.time() - t0
    errs = counts["schema-error"] + counts["busy"] + counts["missing"]
    print(f"scan done in {dt:.1f}s — scanned={counts['scanned']}"
          f" skipped={counts['skipped']}" + (f" errors={errs}" if errs else ""))
    cache.close()
    return 0 if errs == 0 else 2


def cmd_today(args):
    day = args.date or time.strftime("%Y-%m-%d", time.localtime())
    try:
        if date.fromisoformat(day).isoformat() != day:
            raise ValueError
    except ValueError:
        print(f"bad --date {args.date!r} (want YYYY-MM-DD)")
        return 2
    cache = Cache(cache_path(), readonly=True)
    stale = _staleness(cache)
    agents, models, sessions = cache.day_usage(day)
    total = sum(a[2] for a in agents)

    print(f"TokenLens today — {day} (local)")
    ls = cache.last_scan_at()
    if stale:
        bits = ", ".join(f"{a}:{_short(os.path.basename(p))} {w}"
                         for a, p, w in stale)
        print(f"cache: STALE ({bits}) — run {CLI_NAME} scan")
    elif ls:
        print(f"cache: fresh — last scan {_stamp(ls)}")
    else:
        print(f"cache: empty — run {CLI_NAME} scan")
    print()
    if not agents:
        print(f"no usage recorded for {day}")
        cache.close()
        return 0
    print(f"TOTAL   {total:,} tokens · {sessions} sessions ·"
          f" {len(agents)} agents")
    print()
    cur_agent = None
    for agent, model, nsess, i, o, cr, cw, r, tot in models:
        if agent != cur_agent:
            cur_agent = agent
            a = next(x for x in agents if x[0] == agent)
            print(f"{agent:<10} {a[2]:>13,} · {_sess(a[1])}")
        print(f"  {_trunc(_model_label(model), 30):<30} {tot:>12,} · {nsess:>2} sess ·"
              f" in {i:>11,} · out {o:>10,} · cr {cr:>12,} · cw {cw:>9,}"
              f" · rsn {r:>10,}")
    print()
    print("rsn: subset of out (codex/hermes/zcode) or separate counter"
          " (opencode) — see FINDINGS.md")
    cache.close()
    return 0


def cmd_sessions(args):
    cache = Cache(cache_path(), readonly=True)
    rows = cache.top_sessions(args.limit)
    ls = cache.last_scan_at()
    print(f"TokenLens sessions — top {args.limit} by total tokens"
          f" (cache through {_stamp(ls, '%Y-%m-%d %H:%M')})")
    stale = _staleness(cache)
    if stale:
        print(f"cache: STALE — run {CLI_NAME} scan")
    print()
    if not rows:
        print(f"no sessions in cache — run {CLI_NAME} scan")
        cache.close()
        return 0
    print(f"{'#':>2}  {'agent':<9} {'session':<18} {'model':<24}"
          f" {'day(s)':<13} {'total':>11} {'in':>10} {'out':>9}"
          f" {'cr':>11} {'cw':>7} {'rsn':>9}")
    for n, (agent, sid, model, d0, d1, i, o, cr, cw, r, tot) in enumerate(
            rows, 1):
        if d0 == d1:
            days = d0
        elif d0[:4] == d1[:4]:
            days = f"{d0[5:]}..{d1[5:]}"
        else:
            days = f"{d0}..{d1}"
        print(f"{n:>2}  {agent:<9} {_trunc(sid, 18):<18}"
              f" {_trunc(_model_label(model), 26):<26} {days:<13} {tot:>11,}"
              f" {i:>10,} {o:>9,} {cr:>11,} {cw:>7,} {r:>9,}")
    cache.close()
    return 0


# --- status (cache-only bar feed) ----------------------------------------------
def _age_s(ts):
    return max(0.0, time.time() - ts) if ts else None


def _age_text(ts):
    s = _age_s(ts)
    if s is None:
        return "never"
    if s < 90:
        return "just now"
    if s < 5400:
        return f"{s / 60:.0f}m ago"
    if s < 86400:
        return f"{s / 3600:.1f}h ago"
    return f"{s / 86400:.1f}d ago"


def _clean(s):
    """Argos/JSON safety: '|' separates attributes, newlines break lines."""
    return str(s).replace("|", "/").replace("\n", " ").replace("\r", " ")


def _sess(n):
    return f"{n} session" if n == 1 else f"{n} sessions"


def _bar(v, vmax, width=10):
    """Fixed-width bar scaled to the max value; all-empty when vmax == 0.
    Clamped to [0, width] so pathological inputs can't break the column."""
    filled = int(round(width * v / vmax)) if vmax > 0 else 0
    filled = min(width, max(0, filled))
    return "█" * filled + "░" * (width - filled)


def _day_label(day_str):
    return date.fromisoformat(day_str).strftime("%a %d")


def _days_note(days):
    """Honest label when an agent has <30 days of data in the window."""
    return "" if days >= 30 else \
        f" ({days} day{'s' if days != 1 else ''} of data)"


def burn_and_projection(cur_hour_total, prev_hour_total, elapsed_min,
                        today_total, horizon_h=6.0, hour=0):
    """(rate/h, last-60-min, projection) from hour buckets. The projection
    extrapolates the last-60-min rate but is capped at `horizon_h` hours —
    no fantasy end-of-day numbers. Zero pace falls back to the previous
    hour for the rate."""
    em = max(0.0, min(60.0, float(elapsed_min)))
    if em > 0 and cur_hour_total > 0:
        rate = cur_hour_total / em * 60.0
    elif prev_hour_total > 0:
        rate = float(prev_hour_total)
    else:
        rate = 0.0
    last60 = (prev_hour_total * (60.0 - em) / 60.0 + cur_hour_total
              if em > 0 else float(prev_hour_total))
    remaining_h = max(0.0, 24.0 - hour - em / 60.0)
    proj = today_total + last60 * min(remaining_h, horizon_h)
    return rate, last60, proj


def delta_pct(cur, ref):
    """% change vs a reference total; None when the reference is empty."""
    return (cur - ref) / ref * 100.0 if ref > 0 else None


def streak_gt(pairs, threshold, today_d):
    """Consecutive days with total > threshold, ending today — or ending
    yesterday when today hasn't crossed the line yet. pairs: [(day, total)]
    chronological; a missing day breaks the streak."""
    by = dict(pairs)
    d = today_d
    if by.get(d.strftime("%Y-%m-%d"), 0) <= threshold:
        d -= timedelta(days=1)
    n = 0
    while by.get(d.strftime("%Y-%m-%d"), 0) > threshold:
        n += 1
        d -= timedelta(days=1)
    return n


def week_compare(pairs, today_d):
    """(this_week_total, last_week_total, pct_delta|None) — Mon-based."""
    by = dict(pairs)
    monday = today_d - timedelta(days=today_d.weekday())
    this = sum(by.get((monday + timedelta(days=i)).strftime("%Y-%m-%d"), 0)
               for i in range(7))
    last_mon = monday - timedelta(days=7)
    last = sum(by.get((last_mon + timedelta(days=i)).strftime("%Y-%m-%d"), 0)
               for i in range(7))
    pct = (this - last) / last * 100.0 if last > 0 else None
    return this, last, pct


def milestone(cur, step):
    """(next_round_target, progress_pct) for a round-number milestone."""
    target = (int(cur) // step + 1) * step
    return target, (cur / target * 100.0) if target else 0.0


def provider_split(model_rows):
    """[(provider, total)] guessed from the 'provider/model' name prefix —
    always labeled a guess in the UI. model_rows: [(model, sessions, total)]"""
    agg = {}
    for model, _s, total in model_rows:
        prov = model.split("/", 1)[0] if "/" in model else "(direct)"
        agg[prov] = agg.get(prov, 0) + total
    return sorted(agg.items(), key=lambda kv: -kv[1])


def _print_status(mode, *, days=30, end=None, include_details=False):
    with closing(Cache(cache_path(), readonly=True)) as cache:
        data = read_status(cache, mode=mode, days=days, end=end,
                           include_details=include_details)
    if mode == 'json':
        import json
        print(json.dumps(data, indent=None if include_details else 2))
    elif mode == 'argos':
        print(data)
    return 0


def cmd_status(args):
    mode = 'argos' if args.argos else 'json' if args.json else 'plain'
    return _print_status(mode, days=args.days, end=args.end, include_details=args.details)


def read_status(cache, *, mode='json', days=30, end=None, include_details=True):
    """One read-only snapshot shared by the CLI, desktop worker and panel."""
    t0 = time.monotonic()
    now = time.time()
    lt = time.localtime(now)
    today_d = date.fromtimestamp(now)
    day = today_d.isoformat()
    burn_end = time.strftime('%Y-%m-%dT%H:%M', lt)
    burn_start = time.strftime('%Y-%m-%dT%H:%M', time.localtime(now - 59 * 60))
    states = _source_states(cache)
    last_scan = cache.last_scan_at()
    age = _age_s(last_scan)

    stale_reasons = []
    if last_scan is None:
        stale_reasons = ["cache never scanned"]
    elif age > STALE_AFTER_S:
        stale_reasons.append(f"last scan {_age_text(last_scan)}")
    stale_reasons.extend(f'{agent}: {state}' for agent, _, state, _ in states
                         if state in ('missing', 'stale') or state.startswith('scan '))
    stale = bool(stale_reasons)

    if mode == 'argos':
        from . import panel
        return panel.render(cache, SCAN_CMD, today_d, now, states, last_scan,
                            stale, burn_start, burn_end)

    metadata = {
        "today": day,
        "generated_at": datetime.fromtimestamp(now).astimezone().isoformat(timespec="seconds"),
        "last_scan": (datetime.fromtimestamp(last_scan).astimezone().isoformat(timespec="seconds")
                      if last_scan else None),
        "last_scan_age_s": round(age, 1) if age is not None else None,
        "stale": stale,
        "stale_reasons": stale_reasons,
        "sources": [{"agent": a, "path": p, "state": s,
                     "scanned_at": row[2] if row else None,
                     "rows_seen": row[3] if row else None,
                     "scan_status": row[4] if row else None,
                     "error": row[5] if row else None}
                    for a, p, s, row in states],
    }
    if mode == 'desktop':
        # Keep queries bounded to the chosen range and the activity calendar.
        detail = details(cache, end or today_d, days, burn_start, burn_end)
        monday = today_d - timedelta(days=84 + today_d.weekday())
        calendar = daily_series(cache, monday, today_d)
        return {**metadata, 'detail': detail, 'calendar': calendar,
                'history': sorted({row['agent'] for row in detail['rows']})}

    yday = (today_d - timedelta(days=1)).strftime("%Y-%m-%d")
    start7 = (today_d - timedelta(days=6)).strftime("%Y-%m-%d")
    start30 = (today_d - timedelta(days=29)).strftime("%Y-%m-%d")

    summary = cache.day_summary(day)
    w_yday = cache.window_totals(yday, yday)
    w_7 = cache.window_totals(start7, day)
    w_30 = cache.window_totals(start30, day)
    daily30 = dict(cache.daily_totals(start30, day))
    daily7 = {d: total for d, total in daily30.items() if d >= start7}
    ag7 = cache.agent_window_totals(start7, day)
    ag30 = cache.agent_window_totals(start30, day)
    hist = {r[0]: r for r in cache.history()}
    days7 = [(today_d - timedelta(days=i)).strftime("%Y-%m-%d")
             for i in range(0, 7)]
    days30 = [(today_d - timedelta(days=i)).strftime("%Y-%m-%d")
              for i in range(0, 30)]

    today_agents = {r[0]: r for r in summary["agents"]}
    agent_names = sorted({a for a, _, _, _ in states} | set(today_agents))
    models_by_agent = {}
    for agent, model, nsess, i, o, cr, cw, r, tot in summary["models"]:
        models_by_agent.setdefault(agent, []).append(
            {"model": _model_label(model), "sessions": nsess, "input": i,
             "output": o, "cache_read": cr, "cache_write": cw,
             "reasoning": r, "total": tot})

    cur_h = lt.tm_hour
    elapsed_min = lt.tm_min + lt.tm_sec / 60.0
    hours_today = dict(cache.hour_totals(f"{day}T00", f"{day}T23"))
    prev_key = (f"{day}T{cur_h - 1:02d}" if cur_h > 0 else f"{yday}T23")
    prev_rows = cache.hour_totals(prev_key, prev_key)
    cur_hour_total = hours_today.get(f"{day}T{cur_h:02d}", 0)
    prev_hour_total = prev_rows[0][1] if prev_rows else 0
    rate_h, _last60_est, proj = burn_and_projection(
        cur_hour_total, prev_hour_total, elapsed_min, summary["total"], hour=cur_h)
    # Burn = ACTUAL tokens in the last 60 minutes: SUM over the 60 minute
    # buckets ending at the current minute. No extrapolation, no proration
    # of the previous hour (that estimate only feeds projection_today).
    last60 = cache.minute_total(burn_start, burn_end)
    split_today = cache.window_counters(day, day)
    split_30 = cache.window_counters(start30, day)
    top_model_today_agent = cache.top_model_agent(day, day)
    top_model_7_agent = cache.top_model_agent(start7, day)
    top_model_30_agent = cache.top_model_agent(start30, day)
    activity = cache.agent_activity()
    counters_today = cache.agent_window_counters(day, day)
    counters7 = cache.agent_window_counters(start7, day)
    counters30 = cache.agent_window_counters(start30, day)
    biggest = cache.biggest_session(day, day)
    record = cache.record_day()
    daily_all = cache.daily_totals_all()
    best_hr = cache.best_hour()
    streak = streak_gt(daily_all, 100_000_000, today_d)
    w_this, w_last, w_pct = week_compare(daily_all, today_d)
    month_total = cache.window_totals(day[:8] + "01", day)[0]
    m_today, m_today_pct = milestone(summary["total"], 50_000_000)
    m_month, m_month_pct = milestone(month_total, 1_000_000_000)
    models30 = cache.top_models(start30, day, 500)
    prov30 = provider_split(models30)

    # All current consumers draw charts directly or use text. Generating PNGs
    # here previously created two new files on nearly every refresh.
    elapsed_ms = (time.monotonic() - t0) * 1000.0

    if mode == 'json':
        from .icons import AGENT_ICONS
        payload = {
            "ok": True,
            **metadata,
            "total": summary["total"],
            "sessions": summary["sessions"],
            "windows": {
                "today": {"start": day, "total": summary["total"],
                          "sessions": summary["sessions"]},
                "yesterday": {"start": yday, "total": w_yday[0],
                              "sessions": w_yday[1]},
                "days7": {"start": start7, "total": w_7[0],
                          "sessions": w_7[1]},
                "days30": {"start": start30, "total": w_30[0],
                           "sessions": w_30[1]},
            },
            "daily7": [{"day": d, "total": daily7.get(d, 0)}
                       for d in reversed(days7)],       # chronological
            "daily30": [{"day": d, "total": daily30.get(d, 0)}
                        for d in reversed(days30)],
            "agents7": [{"agent": a, "sessions": n, "total": t, "days": dy}
                        for a, n, t, dy in ag7],
            "agents30": [{"agent": a, "sessions": n, "total": t, "days": dy}
                         for a, n, t, dy in ag30],
            "history": {a: {"earliest": r[1], "latest": r[2], "days": r[3]}
                        for a, r in hist.items()},
            "icons": {name: name in AGENT_ICONS for name in agent_names},
            "burn": {"last60": last60, "basis": "minute_buckets",
                     "window": f"{burn_start}..{burn_end}",
                     "cur_hour": cur_hour_total, "prev_hour": prev_hour_total,
                     "rate_per_h": round(rate_h)},
            "projection_today": round(proj),
            "hourly_today": [{"hour": f"{h:02d}:00",
                              "total": hours_today.get(f"{day}T{h:02d}", 0)}
                             for h in range(24)],
            "activity": {a: {"last_ts":
                             datetime.fromtimestamp(ts).astimezone()
                             .isoformat(timespec="seconds"),
                             "active_10m": (time.time() - ts) <= 600}
                         for a, ts in activity.items()},
            "records": {
                "record_day": {"day": record[0], "total": record[1]}
                if record else None,
                "best_hour": {"hour": best_hr[0], "total": best_hr[1]}
                if best_hr else None,
                "streak_days_gt100m": streak,
                "week_this": w_this, "week_last": w_last,
                "week_pct": round(w_pct, 1) if w_pct is not None else None,
                "biggest_session_today": {
                    "agent": biggest[0], "session_id": biggest[1],
                    "model": _model_label(biggest[2]), "total": biggest[3]}
                if biggest else None,
                "top_model_today": (
                    {"agent": top_model_today_agent[0],
                     "model": _model_label(top_model_today_agent[1]),
                     "sessions": top_model_today_agent[2],
                     "total": top_model_today_agent[3],
                     "share_pct": (round(top_model_today_agent[3]
                                         / summary["total"] * 100, 1)
                                   if summary["total"] else 0.0)}
                    if top_model_today_agent else None),
                "top_model_7d": (
                    {"agent": top_model_7_agent[0],
                     "model": _model_label(top_model_7_agent[1]),
                     "sessions": top_model_7_agent[2],
                     "total": top_model_7_agent[3],
                     "share_pct": (round(top_model_7_agent[3] / w_7[0] * 100, 1)
                                   if w_7[0] else 0.0)}
                    if top_model_7_agent else None),
                "top_model_30d": (
                    {"agent": top_model_30_agent[0],
                     "model": _model_label(top_model_30_agent[1]),
                     "sessions": top_model_30_agent[2],
                     "total": top_model_30_agent[3],
                     "share_pct": (round(top_model_30_agent[3] / w_30[0] * 100, 1)
                                   if w_30[0] else 0.0)}
                    if top_model_30_agent else None),
                "milestones": {
                    "today_next": m_today,
                    "today_pct": round(m_today_pct, 1),
                    "month_total": month_total,
                    "month_next": m_month,
                    "month_pct": round(m_month_pct, 1)},
                "providers30_guess": [{"provider": p, "total": t}
                                      for p, t in prov30]},
            "split": {
                "today": {"input": split_today[0], "output": split_today[1],
                          "cache_read": split_today[2],
                          "cache_write": split_today[3],
                          "cache": split_today[2] + split_today[3],
                          "reasoning": split_today[4],
                          "total": split_today[5]},
                "30d": {"input": split_30[0], "output": split_30[1],
                        "cache_read": split_30[2],
                        "cache_write": split_30[3],
                        "cache": split_30[2] + split_30[3],
                        "reasoning": split_30[4], "total": split_30[5]},
            },
            "breakdown": {
                "today": [{"agent": a, "input": i, "output": o,
                           "cache_read": cr, "cache_write": cw,
                           "reasoning": r, "total": t}
                          for a, i, o, cr, cw, r, t in counters_today],
                "7d": [{"agent": a, "input": i, "output": o,
                        "cache_read": cr, "cache_write": cw,
                        "reasoning": r, "total": t}
                       for a, i, o, cr, cw, r, t in counters7],
                "30d": [{"agent": a, "input": i, "output": o,
                         "cache_read": cr, "cache_write": cw,
                         "reasoning": r, "total": t}
                        for a, i, o, cr, cw, r, t in counters30]},
            "chart_cached": None,
            "agents": [
                {"agent": name,
                 "total": today_agents[name][2] if name in today_agents else 0,
                 "sessions": (today_agents[name][1]
                              if name in today_agents else 0),
                 "models": models_by_agent.get(name, [])}
                for name in agent_names],
        }
        if include_details:
            payload['detail'] = details(cache, end or today_d, days, burn_start, burn_end)
        payload['elapsed_ms'] = round((time.monotonic() - t0) * 1000, 2)
        return payload

    # plain terminal output (exact counts)
    print(f"TokenLens status — {day} · cache-only · {elapsed_ms:.1f} ms")
    for label, w in (("Today", (summary["total"], summary["sessions"])),
                     ("Yesterday", w_yday), ("7 days", w_7),
                     ("30 days", w_30)):
        print(f"{label:<13}{w[0]:>15,} · {w[1]:>4} sessions")
    if stale:
        print("  [STALE] " + "; ".join(_clean(r) for r in stale_reasons))
    print("Last 7 days:")
    vmax7 = max([daily7.get(d, 0) for d in days7] + [0])
    for d in reversed(days7):                       # chronological here
        v = daily7.get(d, 0)
        print(f"  {_day_label(d)}  {_bar(v, vmax7)}  {v:>15,}")
    print("Last 30 days:")
    vmax30 = max([daily30.get(d, 0) for d in days30] + [0])
    for d in reversed(days30):
        v = daily30.get(d, 0)
        print(f"  {_day_label(d)}  {_bar(v, vmax30)}  {v:>15,}")
    print("Agents today:")
    for agent, nsess, atot in ((r[0], r[1], r[2]) for r in summary["agents"]):
        if atot <= 0:
            continue
        print(f"  {agent:<12} {atot:>15,} · {nsess:>4} sessions")
        for m in models_by_agent.get(agent, []):
            if m["total"] <= 0:
                continue
            print(f"    {_trunc(_model_label(m['model']), 30):<30} {m['total']:>15,}"
                  f" · {m['sessions']:>4} sessions")
    print("Agents 7d:")
    for agent, nsess, atot, _dy in ag7:
        print(f"  {agent:<12} {atot:>15,} · {nsess:>4} sessions")
    print("Agents 30d:")
    for agent, nsess, atot, dy in ag30:
        print(f"  {agent:<12} {atot:>15,} · {nsess:>4} sessions"
              f"{_days_note(dy)}")
    if hours_today or prev_hour_total or cur_hour_total:
        print(f"burn: {rate_h:>15,.0f}/h · this hr {cur_hour_total:,}"
              f" · last hr {prev_hour_total:,}")
        print(f"projection today ~{proj:>13,.0f}")
    if record:
        print(f"record day: {record[1]:,} on {record[0]}"
              f" · streak >100M: {streak}d")
        if best_hr:
            print(f"best hour: {best_hr[1]:,} at {best_hr[0]}")
    print("history (cache):")
    for agent in sorted(hist):
        r = hist[agent]
        print(f"  {agent:<12} {r[1]} .. {r[2]}  ({r[3]} days)")
    print(f"  last scan: {_stamp(last_scan) if last_scan else 'never'}"
          f" ({_age_text(last_scan)})")
    if stale:
        print(f"  Run {CLI_NAME if sys.platform == 'win32' else SCAN_CMD} scan")


def _parse_args(argv):
    import argparse
    p = argparse.ArgumentParser(
        prog=CLI_NAME,
        description="Local token accounting for coding agents and SDK usage exports."
                    " Read-only against agent databases; no network;"
                    " no dollar costs.")
    sub = p.add_subparsers(dest="cmd", required=True)
    pi = sub.add_parser('import', help='validate and import metadata-only usage JSONL')
    pi.add_argument('path', help='version 1 usage event export')
    sub.add_parser("doctor",
                   help="paths found, schema OK/missing, row counts")
    ps = sub.add_parser("scan",
                        help="incremental scan (cache keyed by file mtime/size)")
    ps.add_argument("--force", action="store_true",
                    help="rescan all sources even if unchanged")
    ps.add_argument("--quiet", action="store_true",
                    help="suppress per-5000-row progress lines")
    pt = sub.add_parser("today",
                        help="per-agent and per-model totals for one day")
    pt.add_argument("--date", help="YYYY-MM-DD (default: today, local)")
    psl = sub.add_parser("sessions", help="top sessions by total tokens")
    psl.add_argument("--limit", type=int, default=20)
    pst = sub.add_parser(
        "status",
        help="cache-only bar feed for top-bar extensions (never scans)")
    g = pst.add_mutually_exclusive_group()
    g.add_argument("--json", action="store_true",
                   help="machine-readable output (includes elapsed_ms)")
    g.add_argument("--argos", action="store_true",
                   help="Argos/BitBar panel format (p-e-w/argos GNOME ext)")
    pst.add_argument('--details', action='store_true',
                     help='include range and session breakdown in status --json')
    pst.add_argument('--days', type=int, choices=(1, 7, 30), default=30,
                     help='number of days for --details (default 30)')
    pst.add_argument('--end', type=date.fromisoformat,
                     help='last local day for --details (YYYY-MM-DD)')
    pd = sub.add_parser("dashboard",
                        help="GTK4/libadwaita dashboard (single instance)")
    pd.add_argument("--check", action="store_true",
                    help="headless smoke: print numbers, no window")
    pd.add_argument('--days', type=int, choices=(1, 7, 30),
                    help='open the current day, week or 30-day overview')
    pd.add_argument('--agent', choices=tuple(AGENT_NAMES),
                    help='open the overview filtered to this agent')
    if sys.platform == 'win32':
        sub.add_parser('tray', help='show usage in the Windows notification area')
    sub.add_parser("audit", help="cross-check cache sums vs independent SQL")
    args = p.parse_args(argv)
    if args.cmd == 'status':
        if args.details and not args.json:
            pst.error('--details requires --json')
        if args.end and (args.end < date(1, 3, 2) or args.end > date.today()):
            pst.error('--end needs a past or current local date')
    return args


def main(argv=None):
    # Windows pipes default to the system code page. Preserve source names
    # and chart glyphs in redirects and in the dashboard's scan subprocess.
    if sys.platform == 'win32':
        discover.resolve_windows_paths(os.environ)
        for stream in (sys.stdout, sys.stderr):
            if hasattr(stream, 'reconfigure') and not stream.isatty() and stream.encoding != 'utf-8':
                stream.reconfigure(encoding='utf-8', errors='backslashreplace')
    argv = sys.argv[1:] if argv is None else argv
    # Argos launches this exact command every minute and on every menu open.
    # Keep the parser and its help machinery out of that short-lived process.
    args = None if argv == ['status', '--argos'] else _parse_args(argv)
    try:
        if args is None:
            return _print_status('argos')
        return _dispatch(args)
    except (sqlite3.Error, OSError, RuntimeError) as exc:
        command = 'status' if args is None else args.cmd
        print(f'TokenLens could not complete {command}. {exc}', file=sys.stderr)
        return 1


def _dispatch(args):
    if args.cmd == 'tray':
        from .wintray import run
        return run()
    if args.cmd == "dashboard":
        from . import dashboard
        if args.check:
            return dashboard.print_check()
        return dashboard.run(days=args.days, agent=args.agent)
    if args.cmd == "audit":
        from . import dashboard
        return dashboard.audit()
    return {"doctor": cmd_doctor, "scan": cmd_scan, "import": cmd_import, "today": cmd_today,
            "sessions": cmd_sessions, "status": cmd_status}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
