"""Synthetic Qwen Code fixtures for b2c0c5dd36a6f49433df46afdcd824aec69ec7ce.

Contract: chatRecordingService.ts, openaiContentGenerator/converter.ts,
anthropicContentGenerator/usage.ts and config/storage.ts.
"""
import json
import os
import sqlite3
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from tl import qwen
from tl.collector_utils import SchemaError, minute_of
from tests.helpers import TlTest


STAMP = '2026-12-30T16:20:30Z'


def record(uid='a', **values):
    return {'uuid': uid, 'parentUuid': None, 'sessionId': 'session-1',
            'timestamp': STAMP, 'type': 'assistant', 'cwd': '/project',
            'version': 'synthetic-pinned-fixture', 'model': 'qwen3-coder',
            'usageMetadata': {'promptTokenCount': 100, 'candidatesTokenCount': 25,
                              'cachedContentTokenCount': 30, 'thoughtsTokenCount': 8,
                              'totalTokenCount': 139}, **values}


class TestQwen(TlTest):
    def write(self, rows, name='session.jsonl', tail=''):
        path = str(Path(self.path(name)))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w') as stream:
            stream.writelines(json.dumps(row) + '\n' for row in rows)
            stream.write(tail)
        return path

    def test_canonical_total_gross_prompt_and_inclusive_output(self):
        path = self.write([record(message={'parts': [{'text': 'PRIVATE_SENTINEL'}]})])
        stats = qwen.scan(self.cache, path)
        minute = minute_of(datetime.fromisoformat(STAMP.replace('Z', '+00:00')).timestamp())
        self.assertEqual(self.usage('qwen'), [
            ('session-1', 'qwen3-coder', minute[:10], 70, 25, 30, 0, 8, 125, 1)])
        self.assertEqual(self.cache.minute_total(minute, minute), 125)
        self.assertEqual(self.cache.hour_totals(minute[:13], minute[:13])[0][1], 125)
        self.assertEqual(stats.rows, 1)
        self.assertEqual(stats.anomalies.get('provider_total_mismatch'), 1)
        self.assertEqual(self.cache.con.execute(
            'SELECT event_id,provider_total FROM provider_usage WHERE agent=?',
            ('qwen',)).fetchall(), [('["session-1","a"]', 139)])
        self.assertNotIn('PRIVATE_SENTINEL', '\n'.join(self.cache.con.iterdump()))
        self.assertEqual(qwen.check(path)[2]['usage_events'], 1)
        self.assertEqual(stats.anomalies.get('unknown_reasoning_convention'), 1)

    def test_provider_context_follows_parent_branch_and_adds_native_gemini_thoughts(self):
        google = record('google-user', type='user', usageMetadata=None,
                        executionContext={'authType': 'gemini', 'modelId': 'gemini-test'})
        openai = record('openai-user', type='user', usageMetadata=None,
                        executionContext={'authType': 'openai', 'modelId': 'qwen-test'})
        native_tokens = {'promptTokenCount': 100, 'candidatesTokenCount': 20,
                         'cachedContentTokenCount': 30, 'thoughtsTokenCount': 8,
                         'toolUsePromptTokenCount': 7, 'totalTokenCount': 135}
        path = self.write([google, openai,
                           record('google-call', parentUuid='google-user', model='gemini-test',
                                  usageMetadata=native_tokens),
                           record('openai-call', parentUuid='openai-user', model='qwen-test')])
        stats = qwen.scan(self.cache, path)
        self.assertEqual([(row[1], row[3:]) for row in self.usage('qwen')], [
            ('gemini-test', (77, 28, 30, 0, 8, 135, 1)),
            ('qwen-test', (70, 25, 30, 0, 8, 125, 1))])
        self.assertNotIn('unknown_reasoning_convention', stats.anomalies)

    def test_unknown_provider_uses_total_only_when_reasoning_conventions_agree(self):
        tokens = record()['usageMetadata']
        tokens['totalTokenCount'] = 133
        stats = qwen.scan(self.cache, self.write([record(usageMetadata=tokens)]))
        self.assertEqual(self.usage('qwen')[0][3:], (70, 33, 30, 0, 8, 133, 1))
        self.assertNotIn('unknown_reasoning_convention', stats.anomalies)

    def test_known_native_provider_keeps_total_discrepancy(self):
        tokens = record()['usageMetadata']
        tokens['totalTokenCount'] = 999
        path = self.write([record('u', type='user', usageMetadata=None,
                                  executionContext={'authType': 'vertex-ai'}),
                           record(parentUuid='u', usageMetadata=tokens)])
        qwen.scan(self.cache, path)
        self.assertEqual(self.usage('qwen')[0][3:], (70, 33, 30, 0, 8, 133, 1))

    def test_duplicate_uuid_is_last_wins_and_rescan_is_idempotent(self):
        path = self.write([record(usageMetadata=None), record()])
        qwen.scan(self.cache, path)
        qwen.scan(self.cache, path)
        self.assertEqual(self.usage('qwen')[0][8:], (125, 1))
        with open(path, 'a') as stream:
            stream.write(json.dumps(record('b')) + '\n')
        qwen.scan(self.cache, path)
        self.assertEqual(self.usage('qwen')[0][8:], (250, 2))
        self.assertEqual(self.cache.con.execute(
            'SELECT COUNT(*),SUM(provider_total) FROM provider_usage WHERE agent=?',
            ('qwen',)).fetchone(), (2, 278))

    def test_provider_metadata_and_rollups_replace_atomically(self):
        path = self.write([record()])
        qwen.scan(self.cache, path)
        before = self.usage('qwen')
        self.cache.con.execute(
            "CREATE TRIGGER reject_qwen_provider BEFORE INSERT ON provider_usage "
            "WHEN NEW.agent='qwen' BEGIN SELECT RAISE(ABORT,'test failure'); END")
        self.write([record('replacement')])
        with self.assertRaises(sqlite3.IntegrityError):
            qwen.scan(self.cache, path)
        self.assertEqual(self.usage('qwen'), before)
        self.assertEqual(self.cache.con.execute(
            'SELECT event_id,provider_total FROM provider_usage WHERE agent=?',
            ('qwen',)).fetchall(), [('["session-1","a"]', 139)])

    def test_copied_fork_history_excluded_and_dead_branch_spend_retained(self):
        rows = [record('copy', forkedFrom={'sessionId': 'parent', 'messageUuid': 'copy'}),
                record('spent-branch'), record('new-branch', parentUuid=None),
                record('checkpoint', type='system', subtype='branch_checkpoint')]
        stats = qwen.scan(self.cache, self.write(rows))
        self.assertEqual(self.usage('qwen')[0][8:], (250, 2))
        self.assertEqual(stats.anomalies.get('inherited_usage_skipped'), 1)

    def test_model_fallback_and_total_only_usage(self):
        path = self.write([record(model=None, sessionModelId='bound-model',
                                  usageMetadata={'totalTokenCount': 37})])
        stats = qwen.scan(self.cache, path)
        self.assertEqual(self.usage('qwen')[0][1], 'bound-model')
        self.assertEqual(self.usage('qwen')[0][3:], (0, 0, 0, 0, 0, 0, 1))
        self.assertEqual(stats.anomalies.get('missing_token_breakdown'), 1)
        self.assertEqual(self.cache.con.execute(
            'SELECT provider_total FROM provider_usage WHERE agent=?',
            ('qwen',)).fetchall(), [(37,)])

    def test_non_assistant_and_usage_less_records_do_not_count(self):
        path = self.write([record('u', type='user'),
                           record('t', type='tool_result'), record(usageMetadata=None)])
        qwen.scan(self.cache, path)
        self.assertEqual(self.usage('qwen'), [])
        self.assertTrue(qwen.check(path)[0])

    def test_incomplete_final_write_ignored(self):
        path = self.write([record()], tail='{"uuid":"in-progress"')
        stats = qwen.scan(self.cache, path)
        self.assertEqual(self.usage('qwen')[0][8:], (125, 1))
        self.assertEqual(stats.anomalies.get('incomplete_tail'), 1)

    def test_invalid_schema_preserves_existing_cache(self):
        path = self.write([record()])
        qwen.scan(self.cache, path)
        before = self.usage('qwen')
        for invalid in ({'unexpected': 'record'}, record(usageMetadata={'totalTokenCount': -1}),
                        record(timestamp='not-a-time'), record(usageMetadata={'totalTokenCount': '7'})):
            with self.subTest(invalid=invalid):
                self.write([invalid])
                with self.assertRaises(SchemaError):
                    qwen.scan(self.cache, path)
                self.assertEqual(self.usage('qwen'), before)
                self.assertFalse(qwen.check(path)[0])

    def test_local_dates_split(self):
        first = datetime(2026, 12, 29, 23, 59).astimezone().isoformat()
        second = datetime(2026, 12, 30, 0, 1).astimezone().isoformat()
        path = self.write([record(timestamp=first), record('b', timestamp=second)])
        qwen.scan(self.cache, path)
        self.assertEqual([(row[2], row[8]) for row in self.usage('qwen')],
                         [('2026-12-29', 125), ('2026-12-30', 125)])

    def test_current_project_paths_and_overrides_are_isolated(self):
        normal = self.write([], '.qwen/projects/project/chats/session.jsonl')
        self.write([], '.qwen/unrelated.jsonl')
        home_override = self.write([], 'home-override/projects/p/chats/home.jsonl')
        runtime_override = self.write([], 'runtime-override/projects/p/chats/runtime.jsonl')
        with patch.dict(os.environ, {'QWEN_HOME': self.path('home-override'),
                                     'QWEN_RUNTIME_DIR': self.path('runtime-override')}, clear=False):
            self.assertEqual(qwen.discover(self.tmp.name), [normal])
            with patch.dict(os.environ, {'TOKENLENS_HOME': self.tmp.name}, clear=False):
                self.assertEqual(qwen.discover(), [normal])
            with patch.dict(os.environ, {'TOKENLENS_HOME': ''}, clear=False):
                self.assertEqual(qwen.discover(), [runtime_override])
                with patch.dict(os.environ, {'QWEN_RUNTIME_DIR': ''}, clear=False):
                    self.assertEqual(qwen.discover(), [home_override])
        self.assertEqual(qwen.missing(self.tmp.name), [])

    def test_missing_reports_expected_root(self):
        self.assertEqual(qwen.missing(self.tmp.name)[0][:2],
                         ('qwen', str(Path(self.path('.qwen/projects/*/chats/*.jsonl')))))

    def test_oversized_record_preserves_existing_cache(self):
        path = self.write([record()])
        qwen.scan(self.cache, path)
        before = self.usage('qwen')
        with open(path, 'ab') as stream:
            stream.write(b' ' * (qwen.MAX_RECORD + 1))
        with self.assertRaisesRegex(SchemaError, 'safety limit'):
            qwen.scan(self.cache, path)
        self.assertEqual(self.usage('qwen'), before)
