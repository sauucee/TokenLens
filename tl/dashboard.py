"""Cache reporting, background scans and headless checks. GTK is optional."""
import csv
import io
import os
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

from .report import selected_rows, summarize, usage_totals

ROOT = Path(__file__).resolve().parent.parent
REFRESH_S = 60
SCAN_S = 180


def cli_command(*args):
    """Use the matching launcher for installed builds and Python in a checkout."""
    if sys.platform == 'win32':
        program = 'TokenLens.exe' if args and args[0] in ('dashboard', 'tray') else 'tokenlens-cli.exe'
        if (ROOT / program).is_file():
            return [str(ROOT / program), *args]
    return [sys.executable, '-m', 'tl.cli', *args]


def _cli(*args, db_path=None, timeout=30):
    env = os.environ.copy()
    if db_path:
        env['TOKENLENS_CACHE'] = os.fspath(db_path)
    options = {}
    if sys.platform == 'win32':
        from .discover import resolve_windows_paths
        resolve_windows_paths(env)
        options.update(creationflags=subprocess.CREATE_NO_WINDOW, encoding='utf-8')
    return subprocess.run(cli_command(*args), cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=timeout, **options)


def load_status(db_path=None, *, days=30, end=None, compact=False):
    """Query on the caller's worker thread. Each read owns its connection."""
    from .cache import Cache
    from .cli import cache_path, read_status
    if isinstance(end, str):
        end = date.fromisoformat(end)
    if days not in (1, 7, 30) or (end and not date(1, 3, 2) <= end <= date.today()):
        raise ValueError('Invalid date range')
    try:
        with closing(Cache(db_path or cache_path(), readonly=True)) as cache:
            return read_status(cache, mode='desktop' if compact else 'json', days=days, end=end)
    except sqlite3.Error as exc:
        raise RuntimeError('Could not read the local cache') from exc


def scan(db_path=None, *, force=False):
    options = ['--force'] if force else []
    result = _cli('scan', '--quiet', *options, db_path=db_path, timeout=180)
    if result.returncode:
        if result.returncode == 1 and 'no usage sources' in result.stdout:
            return 'No local usage sources found.'
        return 'Some sources could not be scanned. Check Data sources.'
    return None


def fmt(n):
    """Keep the displayed mantissa below 1,000 even after rounding."""
    n = int(n)
    if n < 1000:
        return str(n)
    for unit, suffix, precision in ((10**3, 'k', 1), (10**6, 'M', 1), (10**9, 'B', 2)):
        value = round(n / unit, precision)
        if value < 1000:
            return f'{value:.{precision}f}{suffix}'
    return f'{n / 10**12:.2f}T'


def fmt_full(n):
    return f"{int(n):,}"


def summary_text(detail, view, agent=None, model=None):
    title = f"TokenLens · {detail['start']} – {detail['end']}"
    if agent:
        title += f' · {agent}'
    if model is not None:
        title += f' · {model}'
        view = usage_totals(selected_rows(detail, agent, model))
    count = sum(row['sessions'] for row in view['agents'])
    parts = [title, f"{view['total']:,} tokens · {count:,} session{'s' if count != 1 else ''}"]
    if not agent:
        parts.extend(f"{row['agent']}  {row['total']:,}" for row in view['agents'])
    split = view['split']
    parts.append(f"Fresh input {split['input']:,} · Cache reads {split['cache_read']:,} · "
                 f"Cache writes {split['cache_write']:,} · Output {split['output']:,}")
    return '\n'.join(parts)


def csv_data(detail, agent=None, model=None):
    """One record per session and model, limited to the visible range."""
    stream = io.StringIO(newline='')
    columns = ('agent', 'session_id', 'model', 'start', 'end', 'input', 'output',
               'cache_read', 'cache_write', 'reasoning', 'total')
    writer = csv.writer(stream)
    writer.writerow(columns)
    for row in selected_rows(detail, agent, model):
        values = []
        for key in columns:
            value = row[key]
            if isinstance(value, str) and value.lstrip().startswith(('=', '+', '-', '@')):
                value = "'" + value
            values.append(value)
        writer.writerow(values)
    return stream.getvalue().encode('utf-8')


def print_check(db_path=None):
    start = time.monotonic()
    data = load_status(db_path)
    view = summarize(data['detail'])
    print(f"{data['today']}   {data['total']:,} tokens   {data['sessions']} sessions")
    for row in data['agents']:
        print(f"  {row['agent']:<12} {row['total']:>15,} tokens   {row['sessions']} sessions")
    print(f"Last 60 min   {data['burn']['last60']:,}")
    print(f"Last 30 days  {view['total']:,}   {len(view['sessions'])} sessions")
    print(f"Last scan     {data['last_scan'] or 'never'}")
    if view['total'] != data['windows']['days30']['total']:
        print('Range totals disagree')
        return 1
    print(f"Loaded in {(time.monotonic() - start) * 1000:.1f} ms")
    return 0


def audit(db_path=None):
    """Reconcile independent time buckets and disjoint token counters."""
    from .cache import Cache
    from .cli import cache_path
    cache = Cache(db_path or cache_path(), readonly=True)
    results = []
    try:
        con = cache.con
        today = date.today()
        for days in (1, 7, 30):
            start = (today - timedelta(days=days - 1)).isoformat()
            end = today.isoformat()
            total = cache.window_totals(start, end)[0]
            results.append((f'{days}d daily totals', sum(v for _, v in cache.daily_totals(start, end)), total))
            results.append((f'{days}d agent totals', sum(r[2] for r in cache.agent_window_totals(start, end)), total))
        bad = con.execute("SELECT COUNT(*) FROM usage WHERE total != input + output + "
                          "cache_read + cache_write + CASE WHEN agent='opencode' "
                          "THEN reasoning ELSE 0 END").fetchone()[0]
        results.append(('Rows with inconsistent counters', bad, 0))
        for table, bucket in (('usage_hour', 'hour'), ('usage_minute', 'minute')):
            # Include orphaned buckets as well as missing ones. Compare by
            # source and day so equal-and-opposite errors cannot cancel out.
            # Editor aggregates without timestamps intentionally have no
            # hourly or minute allocation; their counters are checked above.
            mismatches = con.execute(f"""
                SELECT COUNT(*) FROM (
                    SELECT agent,source,day FROM (
                        SELECT agent,source,day,total FROM usage WHERE day != '(unknown)'
                        UNION ALL
                        SELECT agent,source,substr({bucket},1,10),-total FROM {table}
                    ) GROUP BY agent,source,day HAVING SUM(total) != 0
                )
            """).fetchone()[0]
            results.append((f'Source days with inconsistent {bucket} totals', mismatches, 0))
    finally:
        cache.close()
    for label, actual, expected in results:
        print(f"{'PASS' if actual == expected else 'FAIL'}  {label:<48} {actual:>14,}  {expected:>14,}")
    passed = all(a == b for _, a, b in results)
    print('audit: all PASS' if passed else 'audit: MISMATCH FOUND')
    return 0 if passed else 1


def run(db_path=None, *, days=None, agent=None):
    if sys.platform == 'win32':
        from .win32 import activate_dashboard
        # Reopening a window should not start another copy of GTK. The
        # instance guard in launch() also handles simultaneous first launches.
        if activate_dashboard(days, agent, db_path):
            return 0
    # This window draws static 2D charts. Avoid initializing a GPU pipeline
    # by default, especially on software-rendered desktops. GTK reads this
    # setting at startup, so set it before importing the UI.
    os.environ.setdefault('GSK_RENDERER', 'cairo')
    if sys.platform == 'win32' and os.environ['GSK_RENDERER'] == 'cairo':
        os.environ.setdefault('GDK_DISABLE', 'gl,vulkan,d3d11,d3d12')
    system = '/usr/bin/python3'
    try:
        from .ui import launch
    except (ImportError, ValueError) as exc:
        if sys.platform == 'win32':
            print('Use the Windows TokenLens package or install GTK, libadwaita, PyGObject '
                  f'and Pycairo in MSYS2 UCRT64 ({exc})', file=sys.stderr)
            return 1
        if os.path.exists(system) and not os.path.samefile(sys.executable, system):
            arguments = [system, str(ROOT / 'tokenlens'), 'dashboard']
            if days:
                arguments.extend(['--days', str(days)])
            if agent:
                arguments.extend(['--agent', agent])
            os.execv(system, arguments)
        print(f'TokenLens needs GTK 4, libadwaita, PyGObject and Cairo ({exc})', file=sys.stderr)
        return 1
    return launch(db_path, days=days, agent=agent)
