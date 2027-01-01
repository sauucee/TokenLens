"""DeepSeek Harness session scanner tests (synthetic zstd JSONL fixtures).

Sessions are single zstd frames of JSONL under ~/.dsh/sessions. Tests build
the fixture with whichever compressor is available and skip otherwise (CI
runs Python 3.11 without compression.zstd).
"""
import json
import os
import unittest
from datetime import datetime, timezone

from tl.collectors import SchemaError, minute_of, scan_dsh
from tests.helpers import TlTest

try:
    from compression.zstd import compress as _compress  # Python 3.14+
    HAVE_ZSTD = True
except ImportError:
    try:
        import zstandard
        _compress = zstandard.ZstdCompressor().compress
        HAVE_ZSTD = True
    except ImportError:
        _compress = None
        HAVE_ZSTD = False


def ms(dt):
    return int(dt.timestamp() * 1000)


STAMP = datetime(2026, 4, 1, 12, 0, tzinfo=timezone.utc)


def usage(**counters):
    return {'inputTokens': 0, 'outputTokens': 0, 'cacheReadTokens': 0,
            'cacheWriteTokens': 0, 'totalTokens': 0, **counters}


def total_usage(**counters):
    u = usage(**counters)
    u['totalTokens'] = (u['inputTokens'] + u['outputTokens']
                        + u['cacheReadTokens'] + u['cacheWriteTokens'])
    return u


def session_line(sid='session-x'):
    return json.dumps({'type': 'session', 'version': 4, 'id': sid,
                       'createdAt': ms(STAMP)})


def header_line(model, time=None):
    return json.dumps({'type': 'request/header', 'seq': 1,
                       'time': time or ms(STAMP),
                       'data': {'header': {'config': {'provider': 'p',
                                                       'model': model}},
                                'reason': 'x'}})


def selection_line(model, time=None):
    return json.dumps({'type': 'model/selection', 'seq': 2,
                       'time': time or ms(STAMP),
                       'data': {'provider': 'p', 'model': model}})


def message_line(seq, time, **counters):
    return json.dumps({'type': 'assistant/message', 'seq': seq, 'time': time,
                       'data': {'message': {'role': 'assistant'},
                                'usage': total_usage(**counters)}})


@unittest.skipUnless(HAVE_ZSTD, 'no zstd support in this interpreter')
class TestDsh(TlTest):
    def write(self, lines, name='session.v4.jsonl.zstd'):
        path = self.path(name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'wb') as f:
            f.write(_compress('\n'.join(lines).encode()))
        return path

    def test_usage_mapping_and_buckets(self):
        path = self.write([
            session_line(),
            header_line('deepseek-v4.1-flash-1214'),
            message_line(3, ms(STAMP), inputTokens=1000, outputTokens=200,
                         cacheReadTokens=500, cacheWriteTokens=50),
        ])
        scan_dsh(self.cache, path)
        row = self.usage('deepseek')[0]
        # (sid, model, day, in, out, cr, cw, rsn, total, events)
        self.assertEqual(row[0], 'session-x')
        self.assertEqual(row[1], 'deepseek-v4.1-flash-1214')
        self.assertEqual(row[3:9], (1000, 200, 500, 50, 0, 1750))
        minute = minute_of(ms(STAMP), ms=True)
        self.assertEqual(row[2], minute[:10])
        self.assertEqual(self.cache.minute_total(minute, minute), 1750)
        self.assertEqual(self.cache.hour_totals(minute[:13], minute[:13])[0][1], 1750)

    def test_total_mismatch_uses_sum_with_anomaly(self):
        u = usage(inputTokens=100, outputTokens=20, cacheReadTokens=5,
                  cacheWriteTokens=0)
        u['totalTokens'] = 999999
        line = json.dumps({'type': 'assistant/message', 'seq': 3,
                           'time': ms(STAMP),
                           'data': {'message': {}, 'usage': u}})
        path = self.write([session_line(), header_line('m'), line])
        stats = scan_dsh(self.cache, path)
        self.assertEqual(self.usage('deepseek')[0][8], 125)
        self.assertEqual(stats.anomalies.get('total_mismatch'), 1)

    def test_model_attribution_follows_events_in_seq_order(self):
        later = ms(datetime(2026, 4, 1, 12, 5, tzinfo=timezone.utc))
        path = self.write([
            session_line(),
            header_line('deepseek-v4.1-flash-1214'),
            message_line(3, ms(STAMP), inputTokens=10, outputTokens=1),
            selection_line('deepseek/deepseek-reasoner'),
            message_line(5, later, inputTokens=20, outputTokens=2),
        ])
        scan_dsh(self.cache, path)
        models = {(r[1], r[8]) for r in self.usage('deepseek')}
        self.assertEqual(models, {('deepseek-v4.1-flash-1214', 11),
                                  ('deepseek/deepseek-reasoner', 22)})

    def test_no_prior_model_means_unknown(self):
        path = self.write([session_line(),
                           message_line(3, ms(STAMP), inputTokens=5,
                                        outputTokens=5)])
        scan_dsh(self.cache, path)
        self.assertEqual(self.usage('deepseek')[0][1], '(unknown)')

    def test_session_id_falls_back_to_directory(self):
        path = self.write([message_line(3, ms(STAMP), inputTokens=5,
                                        outputTokens=5)],
                          name='session-b43fa7d6/f/session.v4.jsonl.zstd')
        scan_dsh(self.cache, path)
        self.assertEqual(self.usage('deepseek')[0][0], 'f')

    def test_zero_total_and_ignored_line_types(self):
        lines = [
            session_line(),
            header_line('m'),
            message_line(3, ms(STAMP), inputTokens=0, outputTokens=0),
            json.dumps({'type': 'assistant/attempt', 'seq': 4, 'time': ms(STAMP),
                        'data': {'stream': {'chunk': {
                            'usage': total_usage(inputTokens=500,
                                                 outputTokens=50)}}}}),
            json.dumps({'type': 'llm/retry', 'seq': 5, 'time': ms(STAMP),
                        'data': {'retry': 1, 'failure': {'code': 'X'}}}),
            json.dumps({'type': 'session/title-llm-request', 'seq': 6,
                        'time': ms(STAMP), 'data': {'route': {'model': 'm'}}}),
            message_line(7, ms(STAMP), inputTokens=30, outputTokens=3),
        ]
        path = self.write(lines)
        scan_dsh(self.cache, path)
        self.assertEqual(self.usage('deepseek')[0][8], 33)

    def test_bad_time_drops_event(self):
        line = json.dumps({'type': 'assistant/message', 'seq': 3, 'time': 'x',
                           'data': {'message': {}, 'usage': total_usage(
                               inputTokens=10, outputTokens=1)}})
        path = self.write([session_line(), header_line('m'), line])
        stats = scan_dsh(self.cache, path)
        self.assertEqual(self.usage('deepseek'), [])
        self.assertEqual(stats.anomalies.get('invalid_timestamp'), 1)

    def test_invalid_session_cannot_replace_last_good_snapshot(self):
        from tl.cli import _scan_one
        from tl.collectors import check_schema
        path = self.write([session_line(), message_line(1, ms(STAMP), inputTokens=11)])
        self.assertEqual(_scan_one(self.cache, 'deepseek', path)[0], 'scanned')
        before = self.usage('deepseek')
        self.assertEqual(before[0][8], 11)
        for bad in ('not JSON', '{"type":"request/header","data":{"header":null}}'):
            with self.subTest(record=bad):
                self.write([bad])
                self.assertEqual(_scan_one(self.cache, 'deepseek', path, force=True)[0],
                                 'schema-error')
                self.assertEqual(self.usage('deepseek'), before)
                self.assertFalse(check_schema('deepseek', path)[0])

    def test_garbage_frame_raises(self):
        path = self.path('garbage.zstd')
        with open(path, 'wb') as f:
            f.write(b'this is not zstd')
        with self.assertRaises(SchemaError):
            scan_dsh(self.cache, path)

    def test_oversized_file_refused(self):
        from unittest.mock import patch
        from tl.collectors import check_schema
        path = self.write([session_line()])
        with patch('tl.collectors.DSH_MAX_COMPRESSED', os.path.getsize(path) - 1):
            with self.assertRaisesRegex(SchemaError, 'size limit'):
                scan_dsh(self.cache, path)
            self.assertFalse(check_schema('deepseek', path)[0])

    def test_compressed_record_exceeding_read_limit_fails_safely(self):
        from unittest.mock import patch
        from tl.collectors import check_schema
        path = self.write([session_line(), message_line(1, ms(STAMP), inputTokens=11)])
        with patch('tl.collectors.MAX_RECORD', 128):
            with self.assertRaises(SchemaError):
                scan_dsh(self.cache, path)
            self.assertFalse(check_schema('deepseek', path)[0])

    def test_missing_zstd_support_raises_schema_error(self):
        from unittest.mock import patch
        def boom():
            raise SchemaError('zstd support required for DeepSeek Harness')
        with patch('tl.collectors._load_zstd', boom):
            path = self.write([session_line(), header_line('m')])
            with self.assertRaises(SchemaError):
                scan_dsh(self.cache, path)

    def test_multiple_events_same_sid_model_day_merge(self):
        later = ms(datetime(2026, 4, 1, 12, 1, tzinfo=timezone.utc))
        path = self.write([
            session_line(),
            header_line('m'),
            message_line(3, ms(STAMP), inputTokens=100, outputTokens=10),
            message_line(4, later, inputTokens=50, outputTokens=5),
        ])
        scan_dsh(self.cache, path)
        rows = self.usage('deepseek')
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][8], 165)
        self.assertEqual(rows[0][9], 2)


if __name__ == '__main__':
    import unittest
    unittest.main()