"""Claude Code transcript scanner tests (synthetic JSONL fixtures)."""
import json
import os
from datetime import datetime, timedelta, timezone

from tl.collectors import SchemaError, minute_of, scan_claude
from tests.helpers import TlTest


def iso(dt):
    return dt.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')


def usage(**counters):
    return {'input_tokens': 0, 'output_tokens': 0,
            'cache_read_input_tokens': 0, 'cache_creation_input_tokens': 0,
            **counters}


def assistant(sid, model, stamp, **counters):
    return json.dumps({
        'type': 'assistant', 'sessionId': sid,
        'requestedModel': model + '-fallback',
        'timestamp': iso(stamp),
        'message': {'model': model, 'role': 'assistant',
                    'usage': usage(**counters)},
    })


class TestClaude(TlTest):
    def scan(self, lines, name='transcript.jsonl'):
        path = self.path(name)
        with open(path, 'w') as f:
            for line in lines:
                f.write(line + '\n')
        scan_claude(self.cache, path)
        return path

    def test_basic_mapping_and_buckets(self):
        stamp = datetime(2026, 4, 1, 23, 59, 30, tzinfo=timezone.utc)
        self.scan([assistant('s1', 'claude-sonnet-4-6', stamp,
                             input_tokens=1000, output_tokens=200,
                             cache_read_input_tokens=500,
                             cache_creation_input_tokens=50)])
        row = self.usage('claude')[0]
        # (sid, model, day, in, out, cr, cw, rsn, total, events)
        self.assertEqual(row[0], 's1')
        self.assertEqual(row[1], 'claude-sonnet-4-6')
        self.assertEqual(row[3:9], (1000, 200, 500, 50, 0, 1750))
        minute = minute_of(stamp.timestamp())
        self.assertEqual(row[2], minute[:10])
        # hour and minute buckets carry the same total
        self.assertEqual(self.cache.minute_total(minute, minute), 1750)
        self.assertEqual(self.cache.hour_totals(minute[:13], minute[:13])[0][1], 1750)

    def test_events_on_separate_days_split(self):
        # The scanner groups by local date, not by UTC date.
        d1 = datetime(2026, 4, 1, 23, 59).astimezone()
        d2 = datetime(2026, 4, 2, 0, 1).astimezone()
        self.scan([assistant('s1', 'm', d1, input_tokens=100, output_tokens=10),
                   assistant('s1', 'm', d2, input_tokens=200, output_tokens=20)])
        self.assertEqual([(r[2], r[8]) for r in self.usage('claude')],
                         [('2026-04-01', 110), ('2026-04-02', 220)])

    def test_cache_creation_fallback_keys_are_summed(self):
        stamp = datetime(2026, 4, 1, 12, 0, tzinfo=timezone.utc)
        keys = {'input_tokens': 300, 'output_tokens': 30,
                'cache_read_input_tokens': 0,
                'claude_cache_creation_1_h_tokens': 700,
                'claude_cache_creation_5_m_tokens': 60}
        self.scan([json.dumps({'type': 'assistant', 'sessionId': 's1',
                               'timestamp': iso(stamp),
                               'message': {'model': 'm', 'usage': keys}})])
        row = self.usage('claude')[0]
        self.assertEqual(row[6], 760)          # cache_write = 1h + 5m
        self.assertEqual(row[8], 300 + 30 + 760)

    def test_reasoning_details_recorded_but_not_added(self):
        stamp = datetime(2026, 4, 1, 12, 0, tzinfo=timezone.utc)
        counters = usage(input_tokens=100, output_tokens=200)
        counters['output_tokens_details'] = {'reasoning_tokens': 120}
        self.scan([json.dumps({'type': 'assistant', 'sessionId': 's1',
                               'timestamp': iso(stamp),
                               'message': {'model': 'm', 'usage': counters}})])
        row = self.usage('claude')[0]
        self.assertEqual(row[7], 120)          # reasoning column
        self.assertEqual(row[8], 300)          # total excludes reasoning

    def test_model_and_session_fallbacks(self):
        stamp = datetime(2026, 4, 1, 12, 0, tzinfo=timezone.utc)
        bare = json.dumps({'type': 'assistant', 'session_id': 's2',
                           'requestedModel': 'm-fallback',
                           'timestamp': iso(stamp),
                           'message': {'usage': usage(input_tokens=5,
                                                      output_tokens=5)}})
        self.scan([bare])
        row = self.usage('claude')[0]
        self.assertEqual(row[0], 's2')                      # session_id
        self.assertEqual(row[1], 'm-fallback')              # requestedModel
        unknown = json.dumps({'type': 'assistant',
                              'timestamp': iso(stamp),
                              'message': {'usage': usage(input_tokens=5,
                                                         output_tokens=5)}})
        self.scan([unknown], name='x2.jsonl')
        pairs = [(r[0], r[1]) for r in self.usage('claude')]
        self.assertIn(('(unknown)', '(unknown)'), pairs)

    def test_zero_total_lines_skipped(self):
        stamp = datetime(2026, 4, 1, 12, 0, tzinfo=timezone.utc)
        self.scan([assistant('s1', 'm', stamp, input_tokens=0, output_tokens=0),
                   assistant('s1', 'm', stamp + timedelta(minutes=1),
                             input_tokens=10, output_tokens=2)])
        rows = self.usage('claude')
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][8], 12)

    def test_non_assistant_lines_and_usage_less_ignored(self):
        stamp = datetime(2026, 4, 1, 12, 0, tzinfo=timezone.utc)
        lines = [
            json.dumps({'type': 'user', 'sessionId': 's1', 'timestamp': iso(stamp),
                        'message': {'role': 'user'}}),
            json.dumps({'type': 'assistant', 'sessionId': 's1',
                        'timestamp': iso(stamp), 'message': {'role': 'assistant'}}),
            json.dumps({'type': 'api-request', 'sessionId': 's1',
                        'timestamp': iso(stamp)}),
        ]
        self.scan(lines)
        self.assertEqual(self.usage('claude'), [])

    def test_invalid_json_trailing_line_anomaly(self):
        stamp = datetime(2026, 4, 1, 12, 0, tzinfo=timezone.utc)
        path = self.path('t.jsonl')
        with open(path, 'w') as f:
            f.write(assistant('s1', 'm', stamp, input_tokens=10, output_tokens=1) + '\n')
            f.write('{"type": "assistant", "broken' + '\n')  # complete-but-malformed
        stats = scan_claude(self.cache, path)
        self.assertEqual(self.usage('claude')[0][8], 11)
        self.assertEqual(stats.anomalies.get('invalid_json'), 1)

    def test_negative_counters_clamped(self):
        stamp = datetime(2026, 4, 1, 12, 0, tzinfo=timezone.utc)
        self.scan([assistant('s1', 'm', stamp, input_tokens=-5, output_tokens=10)])
        row = self.usage('claude')[0]
        self.assertEqual(row[3], 0)
        self.assertEqual(row[8], 10)

    def test_bad_timestamp_anomaly(self):
        line = json.dumps({'type': 'assistant', 'sessionId': 's1',
                           'timestamp': 'not-a-date',
                           'message': {'model': 'm',
                                       'usage': usage(input_tokens=10,
                                                      output_tokens=1)}})
        path = self.path('t.jsonl')
        with open(path, 'w') as f:
            f.write(line + '\n')
        stats = scan_claude(self.cache, path)
        self.assertEqual(self.usage('claude'), [])
        # the event is still aggregated without a time bucket
        self.assertEqual(stats.anomalies.get('invalid_timestamp'), 1)

    def test_rescan_replaces_stale_rows(self):
        stamp = datetime(2026, 4, 1, 12, 0, tzinfo=timezone.utc)
        path = self.scan([assistant('s1', 'm', stamp, input_tokens=100, output_tokens=10),
                          assistant('s1', 'm', stamp + timedelta(minutes=1),
                                    input_tokens=50, output_tokens=5)])
        # Same (session, model, day) key merges into one aggregated row.
        rows = self.usage('claude')
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][8], 165)
        self.assertEqual(rows[0][9], 2)
        with open(path, 'w') as f:
            f.write(assistant('s1', 'm', stamp + timedelta(minutes=2),
                              input_tokens=7, output_tokens=1) + '\n')
        scan_claude(self.cache, path)
        rows = self.usage('claude')
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][8], 8)
        self.assertEqual(rows[0][9], 1)

    def test_oversized_line_skipped_bounded(self):
        stamp = datetime(2026, 4, 1, 12, 0, tzinfo=timezone.utc)
        path = self.path('t.jsonl')
        with open(path, 'w') as f:
            f.write(assistant('s1', 'm', stamp, input_tokens=10, output_tokens=2) + '\n')
            # An attachment/blob line far larger than MAX_RECORD must not
            # break the scan or blow memory.
            f.write('{"type": "user", "content": "' + 'x' * (3 * 1024 * 1024) + '"}\n')
            f.write(assistant('s2', 'm', stamp, input_tokens=30, output_tokens=3) + '\n')
        scan_claude(self.cache, path)
        self.assertEqual([r[0] for r in self.usage('claude')], ['s1', 's2'])

    def test_garbage_file_raises_schema_error(self):
        path = self.path('garbage.jsonl')
        with open(path, 'w') as f:
            f.write('this is not json\nline two\n')
        with self.assertRaises(SchemaError):
            scan_claude(self.cache, path)


if __name__ == '__main__':
    import unittest
    unittest.main()