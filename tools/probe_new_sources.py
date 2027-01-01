#!/usr/bin/env python3
"""Verify the two new collectors against the real data stores (read-only).

Recomputes the canonical counters straight from the source files with code
that does NOT import tl.collectors, then compares with what the collector
writes into an in-memory cache. Never touches the real cache.

    python3 tools/probe_new_sources.py
"""
import glob
import json
import os
import sys
from datetime import datetime

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from tl.cache import Cache            # noqa: E402  (TokenLens side only)
from tl.collectors import scan_claude, scan_dsh  # noqa: E402

HOME = os.path.expanduser('~')


def zstd_decompress(raw):
    try:
        from compression.zstd import decompress
    except ImportError:
        import zstandard
        return zstandard.ZstdDecompressor().decompress(raw)
    return decompress(raw)


def direct_claude(path):
    """Independent re-count: only token keys, never bodies."""
    totals = {'input': 0, 'output': 0, 'cache_read': 0, 'cache_write': 0,
              'reasoning': 0, 'events': 0}
    with open(path, 'rb') as f:
        for line in f:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict) or row.get('type') != 'assistant':
                continue
            msg = row.get('message') or {}
            u = msg.get('usage')
            if not isinstance(u, dict):
                continue
            i = u.get('input_tokens') or 0
            o = u.get('output_tokens') or 0
            cr = u.get('cache_read_input_tokens') or 0
            if u.get('claude_cache_creation_1_h_tokens') is not None or \
                    u.get('claude_cache_creation_5_m_tokens') is not None:
                cw = (u.get('claude_cache_creation_1_h_tokens') or 0) + \
                     (u.get('claude_cache_creation_5_m_tokens') or 0)
            else:
                cw = u.get('cache_creation_input_tokens') or 0
            details = u.get('output_tokens_details')
            r = details.get('reasoning_tokens') if isinstance(details, dict) else 0
            i, o, cr, cw, r = (max(0, int(n)) for n in (i, o, cr, cw, r or 0))
            if i + o + cr + cw == 0:
                continue
            totals['input'] += i
            totals['output'] += o
            totals['cache_read'] += cr
            totals['cache_write'] += cw
            totals['reasoning'] += r
            totals['events'] += 1
    return totals


def direct_dsh(path):
    """Independent re-count from the zstd frame."""
    with open(path, 'rb') as f:
        raw = zstd_decompress(f.read())
    totals = {'input': 0, 'output': 0, 'cache_read': 0, 'cache_write': 0,
              'reasoning': 0, 'events': 0}
    for line in raw.decode('utf-8', errors='replace').splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get('type') != 'assistant/message':
            continue
        data = row.get('data') or {}
        u = data.get('usage')
        if not isinstance(u, dict):
            continue
        i = max(0, int(u.get('inputTokens') or 0))
        o = max(0, int(u.get('outputTokens') or 0))
        cr = max(0, int(u.get('cacheReadTokens') or 0))
        cw = max(0, int(u.get('cacheWriteTokens') or 0))
        if i + o + cr + cw == 0:
            continue
        totals['input'] += i
        totals['output'] += o
        totals['cache_read'] += cr
        totals['cache_write'] += cw
        totals['events'] += 1
    return totals


def collector_totals(cache, agent):
    cols = ('input', 'output', 'cache_read', 'cache_write', 'reasoning',
            'events')
    sql = 'SELECT ' + ', '.join(f'SUM({c})' for c in cols) + \
          ' FROM usage WHERE agent=?'
    row = cache.con.execute(sql, (agent,)).fetchone()
    return dict(zip(cols, (v or 0 for v in row)))


def main():
    cache = Cache(':memory:')
    failures = 0
    for agent, files, scan, direct in (
            ('claude', sorted(glob.glob(os.path.join(
                HOME, '.claude', 'projects', '*', '*.jsonl'))),
             scan_claude, direct_claude),
            ('deepseek', sorted(glob.glob(os.path.join(
                HOME, '.dsh', 'sessions', '*', '*', 'session.v*.jsonl.zstd'))),
             scan_dsh, direct_dsh)):
        expected = {'input': 0, 'output': 0, 'cache_read': 0,
                    'cache_write': 0, 'reasoning': 0, 'events': 0}
        print(f'== {agent}: {len(files)} source file(s)')
        for path in files:
            scan(cache, path)
            for key, value in direct(path).items():
                expected[key] += value
        got = collector_totals(cache, agent)
        print(f'   direct   {expected}')
        print(f'   cache    {got}')
        if got == expected:
            print('   MATCH')
        else:
            failures += 1
            print('   MISMATCH')
    cache.close()
    print('RESULT:', 'ALL MATCH' if not failures else f'{failures} MISMATCH')
    return 1 if failures else 0


if __name__ == '__main__':
    sys.exit(main())