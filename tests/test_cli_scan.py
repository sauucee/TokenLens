"""Scan performance rule: a repeated scan must SKIP unchanged files
(mtime+size fingerprint) and rescan only changed ones."""
import os
import sqlite3
import time
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch

from tests.test_dsh import HAVE_ZSTD, _compress
from tests.test_hermes import hermes_db
from tests.test_zcode import zcode_db
from tl.cli import _scan_one
from tl.db import file_state
from tests.helpers import TlTest


class TestGeminiMigration(TlTest):
    def setUp(self):
        super().setUp()
        self.directory = self.path('.gemini/tmp/project/chats')
        os.makedirs(self.directory)
        self.legacy = os.path.join(self.directory, 'session.json')
        self.current = self.legacy + 'l'

    def write(self, path, valid=True):
        import json
        from tests.test_gemini import metadata, message
        with open(path, 'w') as stream:
            if not valid:
                stream.write('{broken}\n')
            elif path.endswith('.json'):
                json.dump(metadata(messages=[message()]), stream)
            else:
                stream.writelines(json.dumps(row) + '\n' for row in
                                  (metadata(), message()))

    def scan(self):
        from tl.cli import main
        out = StringIO()
        with patch.dict(os.environ, TOKENLENS_HOME=self.tmp.name,
                        TOKENLENS_CACHE=self.cache.path), redirect_stdout(out):
            code = main(['scan', '--quiet'])
        return code, out.getvalue()

    def assert_single_history(self, source):
        self.assertEqual(self.cache.con.execute(
            "SELECT SUM(total),SUM(events) FROM usage WHERE agent='gemini'"
        ).fetchone(), (135, 1))
        for table, column in (('usage', 'source'), ('usage_hour', 'source'),
                              ('usage_minute', 'source'), ('provider_usage', 'source'),
                              ('sources', 'path')):
            self.assertEqual(self.cache.con.execute(
                f"SELECT DISTINCT {column} FROM {table} WHERE agent='gemini'"
            ).fetchall(), [(source,)])

    def test_legacy_history_is_retired_after_migration_including_path_alias(self):
        self.write(self.legacy)
        alias = os.path.join(self.directory, '.', 'session.json')
        self.assertEqual(_scan_one(self.cache, 'gemini', alias)[0], 'scanned')
        self.write(self.current)
        code, out = self.scan()
        self.assertEqual(code, 0, out)
        self.assertNotIn('[MISS]', out)
        self.assert_single_history(os.path.realpath(self.current) if os.name == 'nt'
                                   else self.current)
        self.assertEqual(self.scan()[0], 0)

    def test_invalid_migration_keeps_legacy_until_successful_retry(self):
        self.write(self.legacy)
        self.assertEqual(self.scan()[0], 0)
        legacy_source, = self.cache.con.execute(
            "SELECT path FROM sources WHERE agent='gemini'").fetchone()
        before = self.usage('gemini')
        self.write(self.current, valid=False)
        self.assertEqual(self.scan()[0], 2)
        self.assertEqual(self.usage('gemini'), before)
        self.assertIsNotNone(self.cache.source_state('gemini', legacy_source))
        self.write(self.current)
        self.assertEqual(self.scan()[0], 0)
        self.assert_single_history(os.path.realpath(self.current) if os.name == 'nt'
                                   else self.current)

    def test_unchanged_current_source_retires_a_leftover_legacy_cache(self):
        self.write(self.legacy)
        self.write(self.current)
        self.assertEqual(_scan_one(self.cache, 'gemini', self.current)[0], 'scanned')
        self.assertEqual(_scan_one(self.cache, 'gemini', self.legacy)[0], 'scanned')
        self.assertEqual(_scan_one(self.cache, 'gemini', self.current)[0], 'skipped')
        self.assert_single_history(self.current)

    def test_incomplete_migration_keeps_legacy_until_complete_retry(self):
        import json
        from tests.test_gemini import metadata, message
        self.write(self.legacy)
        alias = os.path.join(self.directory, '.', 'session.json')
        self.assertEqual(_scan_one(self.cache, 'gemini', alias)[0], 'scanned')
        before = self.usage('gemini')
        with open(self.current, 'w') as stream:
            stream.write(json.dumps(metadata()) + '\n' + json.dumps(message())[:30])
        for _ in range(2):
            code, out = self.scan()
            self.assertEqual(code, 2, out)
            self.assertIn('incomplete', out)
            self.assertEqual(self.usage('gemini'), before)
            self.assertIsNotNone(self.cache.source_state('gemini', alias))
            self.assertEqual(self.cache.con.execute(
                "SELECT source,provider_total FROM provider_usage WHERE agent='gemini'"
            ).fetchall(), [(alias, 141)])
        self.write(self.current)
        self.assertEqual(self.scan()[0], 0)
        self.assert_single_history(os.path.realpath(self.current) if os.name == 'nt'
                                   else self.current)

    def test_unchanged_incomplete_current_source_keeps_leftover_legacy(self):
        import json
        from tests.test_gemini import metadata
        with open(self.current, 'w') as stream:
            stream.write(json.dumps(metadata()) + '\n{"id":"unfinished"')
        self.assertEqual(_scan_one(self.cache, 'gemini', self.current)[0], 'scanned')
        self.write(self.legacy)
        self.assertEqual(_scan_one(self.cache, 'gemini', self.legacy)[0], 'scanned')
        before = self.usage('gemini')
        self.assertEqual(_scan_one(self.cache, 'gemini', self.current)[0], 'schema-error')
        self.assertEqual(self.usage('gemini'), before)
        self.assertIsNotNone(self.cache.source_state('gemini', self.legacy))
        self.write(self.current)
        self.assertEqual(_scan_one(self.cache, 'gemini', self.current)[0], 'scanned')
        self.assert_single_history(self.current)

    def test_failed_retirement_rolls_back_current_and_preserves_legacy(self):
        self.write(self.legacy)
        self.assertEqual(_scan_one(self.cache, 'gemini', self.legacy)[0], 'scanned')
        self.write(self.current)
        self.cache.con.execute(
            "CREATE TRIGGER reject_retirement BEFORE DELETE ON sources "
            "WHEN OLD.agent='gemini' BEGIN SELECT RAISE(ABORT,'test failure'); END")
        self.assertEqual(_scan_one(self.cache, 'gemini', self.current)[0], 'schema-error')
        self.assertEqual(self.usage('gemini')[0][8:], (135, 1))
        self.assertEqual(self.cache.con.execute(
            "SELECT source FROM provider_usage WHERE agent='gemini'"
        ).fetchall(), [(self.legacy,)])


def oc_db(path):
    con = sqlite3.connect(path)
    con.execute("""CREATE TABLE session_v2(
        id TEXT, model TEXT, tokens_input INTEGER, tokens_output INTEGER,
        tokens_cache_read INTEGER, tokens_cache_write INTEGER,
        tokens_reasoning INTEGER, time_created INTEGER, time_updated INTEGER)""")
    con.execute("INSERT INTO session_v2 VALUES"
                "('s1','m1',10,1,0,0,0,1796248319425,1796248319425)")
    con.commit()
    con.close()
    return path


class TestScanSkip(TlTest):
    def test_discovered_claude_subagent_usage_reaches_reports_once(self):
        from datetime import datetime, timezone
        from tests.test_claude import assistant
        from tl import discover
        # Parent usage is its own request, not an aggregate of its child's.
        stamp = datetime(2026, 4, 1, 12, tzinfo=timezone.utc)
        for rel, sid, tokens in (
                ('.claude/projects/project/parent.jsonl', 'parent', 100),
                ('.claude/projects/project/parent/subagents/agent-child.jsonl', 'child', 40)):
            path = self.path(rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'w') as stream:
                stream.write(assistant(sid, 'model', stamp, input_tokens=tokens,
                                       output_tokens=10) + '\n')
        sources = discover.all_sources(self.tmp.name)
        self.assertEqual(len(sources), 2)
        for agent, path in sources:
            self.assertEqual(_scan_one(self.cache, agent, path)[0], 'scanned')
            self.assertEqual(_scan_one(self.cache, agent, path)[0], 'skipped')
        self.assertEqual([(row[0], row[8]) for row in self.usage('claude')],
                         [('child', 50), ('parent', 110)])
        self.assertEqual(self.cache.con.execute(
            'SELECT SUM(total), SUM(events) FROM usage').fetchone(), (160, 2))

    def test_unchanged_skipped_changed_rescanned(self):
        p = oc_db(self.path("o.db"))
        mtime, size = file_state(p)

        # registered as already scanned with the current fingerprint -> skip
        self.cache.mark_source("opencode", p, mtime, size, 1, "ok", None)
        status, detail = _scan_one(self.cache, "opencode", p)
        self.assertEqual(status, "skipped")
        self.assertEqual(detail, "unchanged")

        # file changed -> rescan happens
        os.utime(p, (mtime + 3600, size))
        status, detail = _scan_one(self.cache, "opencode", p)
        self.assertEqual(status, "scanned")
        self.assertIn("1 rows", detail)

        # registry now matches the new fingerprint -> skip again
        row = self.cache.source_state("opencode", p)
        self.assertEqual((row[0], row[1]), file_state(p))
        status, _ = _scan_one(self.cache, "opencode", p)
        self.assertEqual(status, "skipped")

    def test_force_ignores_fingerprint(self):
        p = oc_db(self.path("o.db"))
        mtime, size = file_state(p)
        self.cache.mark_source("opencode", p, mtime, size, 1, "ok", None)
        status, _ = _scan_one(self.cache, "opencode", p, force=True)
        self.assertEqual(status, "scanned")

    def test_failed_scan_is_retried(self):
        """A source whose last scan errored (busy/schema) is retried even
        when the file did not change."""
        p = oc_db(self.path("o.db"))
        mtime, size = file_state(p)
        self.cache.mark_source("opencode", p, mtime, size, 0, "busy",
                               "database is locked")
        status, _ = _scan_one(self.cache, "opencode", p)
        self.assertEqual(status, "scanned")


class TestNewSources(TlTest):
    def claude_transcript(self, name='claude.jsonl'):
        from datetime import datetime, timezone
        from tests.test_claude import assistant
        path = self.path(name)
        with open(path, 'w') as f:
            f.write(assistant('s1', 'm',
                              datetime(2026, 4, 1, 12, 0, tzinfo=timezone.utc),
                              input_tokens=100, output_tokens=10) + '\n')
        return path

    def test_claude_dispatch_scans_skips_and_rescans(self):
        p = self.claude_transcript()
        status, detail = _scan_one(self.cache, 'claude', p)
        self.assertEqual(status, 'scanned')
        self.assertIn('1 rows', detail)
        self.assertEqual(self.usage('claude')[0][8], 110)
        status, detail = _scan_one(self.cache, 'claude', p)
        self.assertEqual((status, detail), ('skipped', 'unchanged'))
        os.utime(p, (time.time() + 5, os.path.getsize(p)))
        status, _ = _scan_one(self.cache, 'claude', p)
        self.assertEqual(status, 'scanned')  # changed -> rescan

    @unittest.skipUnless(HAVE_ZSTD, 'no zstd support in this interpreter')
    def test_deepseek_dispatch_scans_skips_and_rescans(self):
        from tests.test_dsh import message_line, ms, session_line, STAMP
        p = self.path('session.v4.jsonl.zstd')
        with open(p, 'wb') as f:
            f.write(_compress('\n'.join(
                (session_line(), message_line(3, ms(STAMP), inputTokens=100,
                                              outputTokens=10))).encode()))
        status, detail = _scan_one(self.cache, 'deepseek', p)
        self.assertEqual(status, 'scanned')
        self.assertIn('1 rows', detail)
        self.assertEqual(self.usage('deepseek')[0][8], 110)
        status, detail = _scan_one(self.cache, 'deepseek', p)
        self.assertEqual((status, detail), ('skipped', 'unchanged'))

    def test_check_schema_claude(self):
        from tl.collectors import check_schema
        ok, detail, counts = check_schema('claude', self.claude_transcript())
        self.assertTrue(ok)
        self.assertEqual(counts['usage_events'], 1)
        garbage = self.path('garbage.jsonl')
        with open(garbage, 'w') as f:
            f.write('not json\n')
        ok, detail, counts = check_schema('claude', garbage)
        self.assertFalse(ok)

    @unittest.skipUnless(HAVE_ZSTD, 'no zstd support in this interpreter')
    def test_check_schema_deepseek(self):
        from tl.collectors import check_schema
        from tests.test_dsh import message_line, ms, session_line, STAMP
        p = self.path('session.v4.jsonl.zstd')
        with open(p, 'wb') as f:
            f.write(_compress('\n'.join(
                (session_line(), message_line(3, ms(STAMP), inputTokens=5,
                                              outputTokens=5))).encode()))
        ok, detail, counts = check_schema('deepseek', p)
        self.assertTrue(ok)
        self.assertEqual(counts['usage_events'], 1)
        garbage = self.path('garbage.zstd')
        with open(garbage, 'wb') as f:
            f.write(b'not zstd')
        ok, detail, counts = check_schema('deepseek', garbage)
        self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main()


class TestScanIntegrity(TlTest):
    def test_ledger_scans_bound_batches_and_merge_repeated_keys(self):
        # Deliberately split one session and time bucket across three batches.
        ts = 1798000000
        for agent in ('hermes', 'zcode'):
            with self.subTest(agent=agent):
                path = self.path(agent + '.db')
                ids = ['repeat', 'a', 'b', 'repeat', 'repeat']
                if agent == 'hermes':
                    hermes_db(path, [(sid, 'm', 50, 5, 40, 2, 1, ts, ts) for sid in ids])
                else:
                    zcode_db(path, [(sid, 'm', 90, 5, 1, 2, 40, ts * 1000, 'done') for sid in ids])
                with patch('tl.collectors.BATCH', 2), \
                        patch.object(self.cache, 'append_usage', wraps=self.cache.append_usage) as write:
                    self.assertEqual(_scan_one(self.cache, agent, path)[0], 'scanned')
                    self.assertEqual(write.call_count, 3)
                    for batch in write.call_args_list:
                        self.assertTrue(all(len(part) <= 2 for part in batch.args[2:]))
                rows = self.usage(agent)
                self.assertEqual(len(rows), 3)
                self.assertEqual(rows[-1][3:], (150, 15, 120, 6, 3, 291, 3))
                for table in ('usage_hour', 'usage_minute'):
                    self.assertEqual(self.cache.con.execute(
                        f'SELECT total, events FROM {table} WHERE agent=?', (agent,)).fetchall(),
                        [(485, 5)])
                self.assertEqual(self.cache.agent_activity()[agent], ts)
                self.assertEqual(_scan_one(self.cache, agent, path, force=True)[0], 'scanned')
                self.assertEqual(self.usage(agent), rows)

    def test_corrupt_later_batch_keeps_entire_previous_snapshot(self):
        path = hermes_db(self.path('ledger.db'), [('ok', 'm', 10, 2, 5, 1, 0, 100, 100)])
        self.assertEqual(_scan_one(self.cache, 'hermes', path)[0], 'scanned')

        def snapshot():
            return [self.cache.con.execute(f'SELECT * FROM {table}').fetchall()
                    for table in ('usage', 'usage_hour', 'usage_minute', 'activity')]

        before = snapshot()
        writer = sqlite3.connect(path)
        writer.execute('UPDATE session_model_usage SET input_tokens=900,last_seen=5000')
        writer.execute("INSERT INTO session_model_usage VALUES('bad','m','broken',0,0,0,0,1,1)")
        writer.commit()
        writer.close()
        with patch('tl.collectors.BATCH', 1), \
                patch.object(self.cache, 'append_usage', wraps=self.cache.append_usage) as write:
            self.assertEqual(_scan_one(self.cache, 'hermes', path, force=True)[0], 'schema-error')
            write.assert_called_once()
        self.assertEqual(snapshot(), before)

    def test_wal_only_write_is_detected(self):
        p = oc_db(self.path('source #1 東京.db' if os.name == 'nt' else 'source #1?.db'))
        writer = sqlite3.connect(p)
        self.addCleanup(writer.close)
        writer.execute('PRAGMA journal_mode=WAL')
        writer.execute('PRAGMA wal_autocheckpoint=0')
        self.assertEqual(_scan_one(self.cache, 'opencode', p)[0], 'scanned')
        before = os.stat(p).st_mtime_ns
        writer.execute('UPDATE session_v2 SET tokens_input=100')
        writer.commit()
        self.assertEqual(os.stat(p).st_mtime_ns, before)
        self.assertEqual(_scan_one(self.cache, 'opencode', p)[0], 'scanned')
        self.assertEqual(self.usage()[0][8], 101)

    def test_successful_check_of_unchanged_source_renews_freshness(self):
        p = oc_db(self.path('o.db'))
        _scan_one(self.cache, 'opencode', p)
        self.cache.con.execute('UPDATE sources SET scanned_at=123')
        self.cache.commit()
        self.assertEqual(_scan_one(self.cache, 'opencode', p)[0], 'skipped')
        self.assertGreater(self.cache.last_scan_at(), 123)

    def test_read_failure_keeps_last_good_usage_and_delta_baseline(self):
        p = oc_db(self.path('o.db'))
        _scan_one(self.cache, 'opencode', p)
        db = sqlite3.connect(p)
        db.execute('UPDATE session_v2 SET tokens_input=200')
        db.execute("INSERT INTO session_v2 VALUES ('s2','m','broken',1,0,0,0,1,1)")
        db.commit()
        db.close()
        result, _ = _scan_one(self.cache, 'opencode', p, force=True)
        self.assertEqual(result, 'schema-error')
        self.assertEqual(self.usage()[0][8], 11)
        self.assertEqual(self.cache.all_seen('opencode', p)[('s1','m1')][0][0], 10)

    def test_migration_invalidates_only_affected_fingerprints(self):
        from tl.cache import Cache
        path = self.path('migration.db')
        old = Cache(path)
        for agent in ('opencode', 'hermes', 'zcode'):
            old.mark_source(agent, '/file', 14, 25, 1)
        old.set_seen('opencode', '/file', 's', 'm', (1, 2, 3, 4, 5), 12)
        old.con.execute("UPDATE meta SET value='1' WHERE key='schema_version'")
        old.con.execute('DROP TABLE codex_files')
        old.commit()
        old.close()
        new = Cache(path)
        self.addCleanup(new.close)
        self.assertIsNone(new.source_state('opencode', '/file')[0])
        self.assertIsNone(new.source_state('zcode', '/file')[0])
        self.assertEqual(new.source_state('hermes', '/file')[0], 14)
        self.assertEqual(new.all_seen('opencode', '/file')[('s', 'm')][0], (1, 2, 3, 4, 5))
        self.assertEqual(new.con.execute('SELECT count(*) FROM codex_files').fetchone()[0], 0)

    def test_v2_upgrade_preserves_codex_rollups_and_allows_old_files_to_remain_unchanged(self):
        from tl.cache import Cache
        path = self.path('legacy 100% #ü.db' if os.name == 'nt' else 'legacy 100% #?.db')
        old = Cache(path)
        old.replace_usage('codex', '/log', {('abc', 'm', '2026-01-02'): (10, 2, 0, 0, 1, 12, 1)})
        old.con.execute('ALTER TABLE codex_files DROP COLUMN checkpoint')
        old.con.execute("INSERT INTO codex_files VALUES('/root','/log','abc',7,120,5,1)")
        old.con.execute("UPDATE meta SET value='2' WHERE key='schema_version'")
        old.commit()
        old.close()
        new = Cache(path)
        self.addCleanup(new.close)
        self.assertEqual(new.con.execute('SELECT size,events,checkpoint FROM codex_files').fetchone(),
                         (120, 1, None))
        reader = Cache(path, readonly=True)
        self.addCleanup(reader.close)
        self.assertEqual(reader.day_summary('2026-01-02')['total'], 12)
        with self.assertRaises(sqlite3.OperationalError):
            reader.con.execute('DELETE FROM codex_files')
