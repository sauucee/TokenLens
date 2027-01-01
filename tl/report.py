"""Range details for the dashboard. One cache snapshot, no agent file reads."""
from datetime import timedelta

AGENT_NAMES = {'codex': 'Codex', 'hermes': 'Hermes', 'opencode': 'OpenCode',
               'zcode': 'ZCode', 'claude': 'Claude Code', 'deepseek': 'DeepSeek',
               'gemini': 'Gemini CLI', 'qwen': 'Qwen Code', 'pi': 'Pi',
               'goose': 'Goose', 'continue': 'Continue', 'cline': 'Cline',
               'roo': 'Roo Code', 'sdk': 'SDK / custom'}


def name(agent):
    return AGENT_NAMES.get(agent, agent.capitalize())


def pct(value, total):
    """Keep small shares visible and reserve 100% for the whole."""
    if not total or not value:
        return '0%'
    if value * 1000 < total:
        return '<0.1%'
    if value < total and value * 1000 > total * 999:
        return '>99.9%'
    return f'{100 * value / total:.1f}%'


COUNTERS = ('input', 'output', 'cache_read', 'cache_write', 'reasoning', 'total', 'events')
UNKNOWN_MODEL = 'unknown (no model recorded)'


def model_label(model):
    return UNKNOWN_MODEL if model in ('(unknown)', 'unknown', '', None) else model


def daily_series(cache, start, end):
    """Local calendar dates, including empty days. Always a bounded read."""
    series = {(start + timedelta(days=i)).isoformat(): {} for i in range((end - start).days + 1)}
    for key, agent, amount in cache.con.execute(
            'SELECT day,agent,SUM(total) FROM usage WHERE day BETWEEN ? AND ? GROUP BY day,agent',
            (start.isoformat(), end.isoformat())):
        series[key][agent] = amount
    return series


def _hours(cache, day, until=None):
    series = {f'{day}T{h:02}': {} for h in range(24)}
    if until:
        # Yesterday through the same local minute, including the partial hour.
        query = '''SELECT substr(minute,1,13),agent,SUM(total) FROM usage_minute
                   WHERE minute BETWEEN ? AND ? GROUP BY 1,agent'''
        bounds = (f'{day}T00:00', until)
    else:
        query = '''SELECT hour,agent,SUM(total) FROM usage_hour
                   WHERE hour BETWEEN ? AND ? GROUP BY hour,agent'''
        bounds = (f'{day}T00', f'{day}T23')
    for key, agent, amount in cache.con.execute(query, bounds):
        series[key][agent] = amount
    return series


def details(cache, end, days, burn_start, burn_end):
    start = end - timedelta(days=days - 1)
    previous = start - timedelta(days=days)
    con = cache.con
    columns = ('agent', 'session_id', 'model', 'start', 'end', *COUNTERS)
    rows = []
    for values in con.execute('''
        SELECT agent, session_id, model, min(day), max(day), sum(input),
               sum(output), sum(cache_read), sum(cache_write), sum(reasoning), sum(total), sum(events)
        FROM usage WHERE day BETWEEN ? AND ? AND total > 0
        GROUP BY agent, session_id, model ORDER BY sum(total) DESC, agent, session_id
    ''', (start.isoformat(), end.isoformat())):
        row = dict(zip(columns, values))
        row['model'] = model_label(row['model'])
        rows.append(row)
    previous_until = None
    if days == 1:
        if end.isoformat() == burn_end[:10]:
            previous_until = previous.isoformat() + burn_end[10:]
        points = _hours(cache, end)
        prior = _hours(cache, previous, previous_until)
    else:
        points = daily_series(cache, start, end)
        prior = daily_series(cache, previous, start - timedelta(days=1))
    if days == 1 and not previous_until:
        # Old caches may lack hourly records. The daily comparison remains valid.
        prev = daily_series(cache, previous, previous)[previous.isoformat()]
    else:
        prev = {}
        for values in prior.values():
            for agent, total in values.items():
                prev[agent] = prev.get(agent, 0) + total
    last60 = dict(con.execute('SELECT agent,SUM(total) FROM usage_minute '
                              'WHERE minute BETWEEN ? AND ? GROUP BY agent',
                              (burn_start, burn_end)))
    return {'start': start.isoformat(), 'end': end.isoformat(), 'days': days,
            'previous': prev, 'previous_until': previous_until, 'last60': last60, 'rows': rows,
            'previous_points': [{'at': key, 'values': data} for key, data in prior.items()],
            'points': [{'at': key, 'values': data} for key, data in points.items()]}


def _group(rows, by):
    """Session IDs are scoped to their agent. A session may use several models."""
    groups = {}
    for row in rows:
        key = (row['agent'], row[by])
        if key not in groups:
            groups[key] = {'agent': row['agent'], by: row[by], 'sessions': set(),
                           'start': row['start'], 'end': row['end'], 'models': {},
                           **dict.fromkeys(COUNTERS, 0)}
        item = groups[key]
        item['sessions'].add(row['session_id'])
        item['start'] = min(item['start'], row['start'])
        item['end'] = max(item['end'], row['end'])
        models = item['models']
        models[row['model']] = models.get(row['model'], 0) + row['total']
        for counter in COUNTERS:
            item[counter] += row[counter]
    for item in groups.values():
        item['sessions'] = len(item['sessions'])
        item['models'] = sorted(item['models'], key=item['models'].get, reverse=True)
    return sorted(groups.values(), key=lambda r: (-r['total'], r[by]))


def selected_rows(detail, agent=None, model=None):
    """Keep the session list, summary and export on the same exact selection."""
    return (row for row in detail['rows'] if (agent is None or row['agent'] == agent)
            and (model is None or row['model'] == model))


def model_sessions(detail, agent, model):
    """Contributions to an exact agent/model pair, excluding other models in a session."""
    return _group(selected_rows(detail, agent, model), 'session_id')


def usage_totals(rows):
    agents = _group(rows, 'agent')
    split = {k: sum(r[k] for r in agents) for k in ('input', 'cache_read', 'cache_write', 'output')}
    # Only OpenCode records reasoning outside generated output.
    split['output'] += sum(r['reasoning'] for r in agents if r['agent'] == 'opencode')
    return {'total': sum(r['total'] for r in agents), 'split': split, 'agents': agents}


def summarize(detail, agent=None):
    """Derive all views from exactly the same filtered rows."""
    def filtered(values):
        if agent is None:
            return values
        return {agent: values.get(agent, 0)}

    rows = list(selected_rows(detail, agent)) if agent else detail['rows']

    def series(key):
        points = []
        for point in detail.get(key, ()):
            vals = filtered(point['values'])
            points.append({'at': point['at'], 'values': vals, 'total': sum(vals.values())})
        return points

    return {**usage_totals(rows),
            'models': _group(rows, 'model'), 'sessions': _group(rows, 'session_id'),
            'points': series('points'), 'previous_points': series('previous_points'),
            'previous': sum(filtered(detail['previous']).values()),
            'last60': sum(filtered(detail['last60']).values())}
