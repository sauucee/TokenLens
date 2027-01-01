"""Synthetic Gemini CLI fixtures for 4b0312ccb8e66991d2d927894b1baf2eaf4c3268.

Contract: chatRecordingService.ts replay; storage.ts runtime/chats paths.
No fixture contains a real conversation.
"""
import json
import os
import sqlite3
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from tl import gemini
from tl.collector_utils import SchemaError, minute_of
from tests.helpers import TlTest


STAMP = '2026-12-30T16:20:30Z'


def metadata(**values):
    return {'sessionId': 'session-1', 'projectHash': 'project-1',
            'startTime': STAMP, 'lastUpdated': STAMP, **values}


def message(mid='a', **values):
    return {'id': mid, 'type': 'gemini', 'timestamp': STAMP,
            'model': 'gemini-3-pro',
            'tokens': {'input': 100, 'output': 20, 'cached': 30,
                       'thoughts': 8, 'tool': 7, 'total': 141}, **values}


class TestGemini(TlTest):
    def write(self, rows, name='session.jsonl', tail=''):
        path = str(Path(self.path(name)))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w') as stream:
            stream.writelines(json.dumps(row) + '\n' for row in rows)
            stream.write(tail)
        return path

    def test_canonical_total_net_input_and_inclusive_output(self):
        path = self.write([metadata(), message(content='PRIVATE_SENTINEL')])
        stats = gemini.scan(self.cache, path)
        minute = minute_of(datetime.fromisoformat(STAMP.replace('Z', '+00:00')).timestamp())
        self.assertEqual(self.usage('gemini'), [
            ('session-1', 'gemini-3-pro', minute[:10], 77, 28, 30, 0, 8, 135, 1)])
        self.assertEqual(stats.rows, 1)
        self.assertEqual(self.cache.minute_total(minute, minute), 135)
        self.assertEqual(self.cache.hour_totals(minute[:13], minute[:13])[0][1], 135)
        self.assertEqual(stats.anomalies.get('provider_total_mismatch'), 1)
        self.assertEqual(self.cache.con.execute(
            'SELECT event_id,provider_total FROM provider_usage WHERE agent=?',
            ('gemini',)).fetchall(), [('["session-1","a"]', 141)])
        self.assertNotIn('PRIVATE_SENTINEL', '\n'.join(self.cache.con.iterdump()))
        self.assertEqual(gemini.check(path)[2]['usage_events'], 1)

    def test_duplicate_message_is_updated_once_and_rescan_is_idempotent(self):
        path = self.write([metadata(), message(tokens=None), message()])
        gemini.scan(self.cache, path)
        gemini.scan(self.cache, path)
        self.assertEqual(self.usage('gemini')[0][8:], (135, 1))
        with open(path, 'a') as stream:
            stream.write(json.dumps(message('b')) + '\n')
        gemini.scan(self.cache, path)
        self.assertEqual(self.usage('gemini')[0][8:], (270, 2))
        self.assertEqual(self.cache.con.execute(
            'SELECT COUNT(*),SUM(provider_total) FROM provider_usage WHERE agent=?',
            ('gemini',)).fetchone(), (2, 282))

    def test_total_only_retains_observation_without_allocating_missing_breakdown(self):
        path = self.write([metadata(), message(tokens={'total': 37})])
        stats = gemini.scan(self.cache, path)
        self.assertEqual(self.usage('gemini')[0][3:], (0, 0, 0, 0, 0, 0, 1))
        self.assertEqual(stats.anomalies.get('missing_token_breakdown'), 1)
        self.assertEqual(self.cache.con.execute(
            'SELECT provider_total FROM provider_usage WHERE agent=?',
            ('gemini',)).fetchall(), [(37,)])

    def test_provider_metadata_and_rollups_replace_atomically(self):
        path = self.write([metadata(), message()])
        gemini.scan(self.cache, path)
        before = self.usage('gemini')
        self.cache.con.execute(
            "CREATE TRIGGER reject_gemini_provider BEFORE INSERT ON provider_usage "
            "WHEN NEW.agent='gemini' BEGIN SELECT RAISE(ABORT,'test failure'); END")
        self.write([metadata(), message('replacement')])
        with self.assertRaises(sqlite3.IntegrityError):
            gemini.scan(self.cache, path)
        self.assertEqual(self.usage('gemini'), before)
        self.assertEqual(self.cache.con.execute(
            'SELECT event_id,provider_total FROM provider_usage WHERE agent=?',
            ('gemini',)).fetchall(), [('["session-1","a"]', 141)])

    def test_patch_order_controls_inclusive_rewind(self):
        rows = [metadata(), message('a'), message('b'), message('c'),
                {'$patch': {'removeIds': ['b'], 'orderIds': ['a']}},
                {'$rewindTo': 'a'}]
        gemini.scan(self.cache, self.write(rows))
        self.assertEqual(self.usage('gemini')[0][8:], (135, 1))

    def test_rewind_unknown_id_clears_messages(self):
        path = self.write([metadata(), message(), {'$rewindTo': 'absent'}])
        gemini.scan(self.cache, path)
        self.assertEqual(self.usage('gemini'), [])
        self.assertEqual(self.cache.con.execute(
            'SELECT COUNT(*) FROM provider_usage WHERE agent=?', ('gemini',)).fetchone(), (0,))

    def test_set_messages_replaces_history_and_content_patch_cannot_change_usage(self):
        replacement = message('new', model='new-model')
        path = self.write([metadata(), message(),
                           {'$set': {'messages': [replacement]}},
                           {'$patch': {'id': 'new', 'tokens': {'total': 9999},
                                       'model': 'spoof', 'content': 'redacted'}}])
        gemini.scan(self.cache, path)
        self.assertEqual(self.usage('gemini')[0][1], 'new-model')
        self.assertEqual(self.usage('gemini')[0][8:], (135, 1))

    def test_plain_metadata_embedded_messages_merge(self):
        path = self.write([metadata(messages=[message('a')]),
                           metadata(messages=[message('b')])])
        gemini.scan(self.cache, path)
        self.assertEqual(self.usage('gemini')[0][8:], (270, 2))

    def test_legacy_json_uses_same_accounting(self):
        path = self.path('session.json')
        with open(path, 'w') as stream:
            json.dump(metadata(messages=[message(), message('user', type='user')]), stream)
        gemini.scan(self.cache, path)
        self.assertEqual(self.usage('gemini')[0][8:], (135, 1))
        self.assertTrue(gemini.check(path)[0])

    def test_incomplete_final_write_is_ignored(self):
        path = self.write([metadata(), message()], tail='{"id":"in-progress"')
        stats = gemini.scan(self.cache, path)
        self.assertEqual(self.usage('gemini')[0][8:], (135, 1))
        self.assertEqual(stats.anomalies.get('incomplete_tail'), 1)

    def test_incomplete_migration_preserves_unregistered_legacy_cache(self):
        legacy = self.write([metadata(messages=[message()])], name='session.json')
        gemini.scan(self.cache, legacy)
        before = self.usage('gemini')
        current = self.write([metadata()], tail='{"id":"unfinished"')
        with self.assertRaisesRegex(SchemaError, 'incomplete'):
            gemini.scan(self.cache, current)
        self.assertEqual(self.usage('gemini'), before)
        self.assertEqual(self.cache.con.execute(
            "SELECT source,provider_total FROM provider_usage WHERE agent='gemini'"
        ).fetchall(), [(legacy, 141)])

    def test_complete_invalid_record_preserves_existing_cache(self):
        path = self.write([metadata(), message()])
        gemini.scan(self.cache, path)
        before = self.usage('gemini')
        with open(path, 'a') as stream:
            stream.write('{broken}\n')
        with self.assertRaises(SchemaError):
            gemini.scan(self.cache, path)
        self.assertEqual(self.usage('gemini'), before)
        self.assertFalse(gemini.check(path)[0])

    def test_invalid_usage_and_unrecognized_schema_are_rejected(self):
        for rows in ([metadata(), message(tokens={'total': True})],
                     [metadata(), message(timestamp='not-a-time')],
                     [{'messages': []}], [metadata(), {'unexpected': 'record'}]):
            with self.subTest(rows=rows):
                with self.assertRaises(SchemaError):
                    gemini.scan(self.cache, self.write(rows))

    def test_local_dates_split(self):
        first = datetime(2026, 12, 29, 23, 59).astimezone().isoformat()
        second = datetime(2026, 12, 30, 0, 1).astimezone().isoformat()
        path = self.write([metadata(), message(timestamp=first),
                           message('b', timestamp=second)])
        gemini.scan(self.cache, path)
        self.assertEqual([(row[2], row[8]) for row in self.usage('gemini')],
                         [('2026-12-29', 135), ('2026-12-30', 135)])

    def test_discovery_nested_legacy_and_migration_precedence(self):
        root = '.gemini/tmp/project/chats/'
        legacy = self.write([], root + 'session-old.json')
        current = self.write([], root + 'session-new.jsonl')
        self.write([], root + 'session-new.json')
        nested = self.write([], root + 'parent-id/child-id.jsonl')
        self.write([], '.gemini/tmp/project/logs/unrelated.jsonl')
        self.assertEqual(gemini.discover(self.tmp.name), sorted([legacy, current, nested]))
        self.assertEqual(gemini.missing(self.tmp.name), [])

    def test_sandbox_runtime_and_tokenlens_home_isolation(self):
        normal = self.write([], '.gemini/tmp/p/chats/session-normal.jsonl')
        sandbox = self.write([], '.cache/.gemini/tmp/p/chats/session-sandbox.jsonl')
        with patch.dict(os.environ, {'SANDBOX': 'sandbox-exec'}, clear=False):
            self.assertIn(normal, gemini.discover(self.tmp.name))
            with patch.dict(os.environ, {'TOKENLENS_HOME': self.tmp.name}, clear=False):
                self.assertEqual(gemini.discover(), [normal])
            with patch.dict(os.environ, {'TOKENLENS_HOME': '', 'HOME': self.tmp.name,
                                         'USERPROFILE': self.tmp.name}, clear=False):
                self.assertEqual(gemini.discover(), [sandbox])

    def test_missing_reports_expected_root(self):
        self.assertEqual(gemini.missing(self.tmp.name)[0][:2],
                         ('gemini', str(Path(self.path('.gemini/tmp/*/chats')))))

    def test_oversized_record_preserves_existing_cache(self):
        path = self.write([metadata(), message()])
        gemini.scan(self.cache, path)
        before = self.usage('gemini')
        with open(path, 'ab') as stream:
            stream.write(b' ' * (gemini.MAX_RECORD + 1))
        with self.assertRaisesRegex(SchemaError, 'safety limit'):
            gemini.scan(self.cache, path)
        self.assertEqual(self.usage('gemini'), before)
