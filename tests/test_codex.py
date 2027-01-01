"""End-to-end coverage of local Codex rollout accounting. No real sessions."""
import io
import json
import os
import time
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from tests.helpers import TlTest
from tl import discover
from tl.cli import main


def counters(i, o, cached=0, reasoning=0, writes=0):
    return dict(input_tokens=i, cached_input_tokens=cached,
                cache_write_input_tokens=writes, output_tokens=o,
                reasoning_output_tokens=reasoning, total_tokens=i + o)


def count(total, last=None):
    return ('event_msg', dict(type='token_count', info=dict(
        total_token_usage=total, last_token_usage=last)))


def model(name):
    return 'turn_context', dict(model=name)


def meta(sid, **extra):
    return 'session_meta', dict(id=sid, **extra)


class TestCodex(TlTest):
    def setUp(self):
        super().setUp()
        self.home = Path(self.tmp.name) / 'home'
        self.root = self.home / '.codex'
        self.path1 = self.root / 'sessions/2026/12/26/rollout-1.jsonl'
        self.path1.parent.mkdir(parents=True)
        patcher = patch.dict(os.environ, TOKENLENS_HOME=str(self.home),
                             TOKENLENS_CACHE=self.cache.path)
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self, *events, path=None, when=None):
        when = when or datetime.now().astimezone()
        with (path or self.path1).open('ab') as out:
            for event in events:
                if isinstance(event, bytes):
                    out.write(event)
                    continue
                kind, payload = event
                stamp = when.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')
                out.write((json.dumps(dict(timestamp=stamp, type=kind, payload=payload))
                           + '\n').encode())

    def cli(self, *args, rc=0):
        stream = io.StringIO()
        with redirect_stdout(stream):
            result = main(list(args))
        self.assertEqual(result, rc, stream.getvalue())
        return stream.getvalue()

    def test_scan_today_status_and_argos(self):
        self.write(meta('s1'), model('gpt-a'), count(counters(100, 20, 75, 5)),
                   count(counters(100, 20, 75, 5)),
                   count(counters(125, 30, 90, 9), counters(25, 10, 15, 4)))
        self.assertIn('codex', self.cli('doctor'))
        self.cli('scan')
        self.assertEqual(self.usage('codex'), [('s1', 'gpt-a', time.strftime('%Y-%m-%d'),
                                               35, 30, 90, 0, 9, 155, 2)])
        self.assertIn('gpt-a', self.cli('today'))
        self.assertIn('codex', self.cli('sessions'))
        data = json.loads(self.cli('status', '--json'))
        self.assertEqual(data['burn']['last60'], 155)
        self.assertEqual(data['total'], 155)
        self.assertEqual(data['records']['top_model_today']['model'], 'gpt-a')
        self.assertTrue(data['activity']['codex']['active_10m'])
        menu = self.cli('status', '--argos')
        row = next(line for line in menu.splitlines() if 'Codex' in line)
        self.assertIn('155', row.split('|')[0])
        self.assertIn('iconName=tokenlens-codex', row.split('|')[1])
        self.assertIn('--agent codex', row.split('|')[1])

    def test_day_model_and_partial_writes(self):
        first = datetime(2026, 6, 1, 23, 59).astimezone()
        self.write(meta('s1'), model('a'), count(counters(100, 5, 90)), when=first)
        self.write(model('b'), count(counters(120, 12, 100, 2)), when=first + timedelta(minutes=1))
        self.write(b'{"type":"event_msg","payload":')
        self.cli('scan')
        self.assertEqual(self.usage('codex'), [
            ('s1', 'a', '2026-06-01', 10, 5, 90, 0, 0, 105, 1),
            ('s1', 'b', '2026-06-02', 10, 7, 10, 0, 2, 27, 1)])
        self.assertEqual(self.cache.hour_totals('2026-06-01T23','2026-06-02T00'),
                         [('2026-06-01T23', 105), ('2026-06-02T00', 27)])
        self.assertEqual(self.cache.minute_total('2026-06-02T00:00','2026-06-02T00:00'), 27)
        self.write(b'null}\n', count(counters(130, 13, 110, 2)), when=first + timedelta(minutes=2))
        self.cli('scan')
        self.assertEqual(sum(r[8] for r in self.usage('codex')), 143)

    def test_fork_excludes_inherited_prefix_and_child_has_separate_thread(self):
        self.write(meta('p'), model('a'), count(counters(900, 100, 500, 10)))
        self.write(meta('fork', forked_from_id='p'), model('b'),
                   count(counters(920, 105, 510, 12), counters(20, 5, 10, 2)),
                   count(counters(920, 105, 510, 12), counters(20, 5, 10, 2)),
                   count(counters(950, 108, 515, 13), counters(30, 3, 5, 1)),
                   path=self.path1.with_name('rollout-2.jsonl'))
        self.write(meta('child', session_id='p'), count(counters(10, 2)),
                   path=self.path1.with_name('rollout-child.jsonl'))
        self.cli('scan')
        self.assertEqual({r[0]: r[8] for r in self.usage('codex')},
                         {'p': 1000, 'fork': 58, 'child': 12})
        self.assertEqual(self.usage('codex')[1][3:8], (35, 8, 15, 0, 3))

    def test_copied_parent_header_does_not_replace_the_fork_id(self):
        self.write(meta('parent'), model('a'), count(counters(1_000, 50)))
        child = self.path1.with_name('rollout-2.jsonl')
        self.write(meta('child', forked_from_id='parent', session_id='parent'),
                   meta('parent', session_id='parent'), model('b'),
                   count(counters(80, 10), counters(80, 10)),
                   count(counters(150, 20), counters(70, 10)), path=child)
        self.cli('scan')
        self.assertEqual({r[0]: r[8] for r in self.usage('codex')},
                         {'parent': 1050, 'child': 170})
        self.write(count(counters(180, 30), counters(30, 10)), path=child)
        self.cli('scan')
        self.cli('scan', '--force')
        self.assertEqual({r[0]: r[8] for r in self.usage('codex')},
                         {'parent': 1050, 'child': 210})
        self.assertEqual(self.cache.hour_totals('0000', '9999')[0][1], 1260)

    def test_resumed_subagent_inherits_counters_without_a_fork_id(self):
        self.write(meta('first', parent_thread_id='p', session_id='p'), model('a'),
                   count(counters(150_000, 650, 90_000, 140)))
        child = self.path1.with_name('rollout-resumed.jsonl')
        self.write(meta('second', parent_thread_id='p', session_id='p',
                        subagent_history_start_ordinal=5, source={'subagent': {'other': 'task'}}),
                   model('b'), count(counters(204_000, 1638, 130_000, 420),
                                     counters(54_000, 988, 40_000, 280)), path=child)
        self.cli('scan')
        self.assertEqual({r[0]: r[8] for r in self.usage('codex')},
                         {'first': 150_650, 'second': 54_988})
        self.write(count(counters(204_000, 1638, 130_000, 420)),
                   count(counters(207_000, 1850, 131_000, 430)), path=child)
        self.assertIn('1 resumed', self.cli('scan'))
        self.assertEqual(self.usage('codex')[1][3:], (16_000, 1200, 41_000, 0, 290, 58_200, 2))
        self.assertEqual(self.cache.minute_total('0000', '9999'), 208_850)
        snapshot = self.snapshot()
        self.cli('scan', '--force')
        self.assertEqual(snapshot, self.snapshot())

    def test_old_codex_accounting_is_repaired_once_even_without_new_writes(self):
        self.write(meta('child', parent_thread_id='p', subagent_history_start_ordinal=5),
                   count(counters(500, 10), counters(50, 4)))
        self.cli('scan')
        # Reproduce the unversioned inventory and inherited totals of an older scan.
        self.cache.con.execute("UPDATE meta SET value=? WHERE key LIKE 'codex_inventory:%'", ('a' * 32,))
        for table in ('usage', 'usage_hour', 'usage_minute'):
            self.cache.con.execute(f"UPDATE {table} SET total=510 WHERE agent='codex'")
        self.cache.commit()
        self.assertIn('1 read', self.cli('scan'))
        self.assertEqual(self.usage('codex')[0][8:], (54, 1))
        self.assertEqual(self.cache.minute_total('0000', '9999'), 54)
        self.assertEqual(self.cache.hour_totals('0000', '9999')[0][1], 54)
        self.assertIn('skipped=1', self.cli('scan'))

    def test_malformed_and_non_usage_records_are_ignored(self):
        self.write(meta('s1'), ('response_item', {'type':'message', 'text':'NEVER CACHE'}),
                   ('event_msg', dict(type='token_count', info=None)),
                   b'not JSON\n', b'[]\n', b'{"type":"event_msg","payload":null}\n',
                   b'{"type":"response_item","payload":"' + b'x'*5_000_000 + b'"}\n',
                   count({'input_tokens': -99}), count({'input_tokens': 'bad'}),
                   count(None, counters(50, 10, 20, 4, 5)), count(None, counters(50, 10, 20, 4, 5)))
        self.cli('scan')
        self.assertEqual(self.usage('codex')[0][1:], ('(unknown)', time.strftime('%Y-%m-%d'),
                                                      50, 20, 40, 10, 8, 120, 2))
        self.assertNotIn('NEVER CACHE', '\n'.join(self.cache.con.iterdump()))

    def test_incremental_archive_move_and_duplicate_file(self):
        self.write(meta('s1'), model('a'), count(counters(100, 2)))
        self.cli('scan')
        self.assertIn('skipped=1', self.cli('scan'))
        archived = self.root / 'archived_sessions/rollout-old.jsonl'
        archived.parent.mkdir()
        archived.write_bytes(self.path1.read_bytes())
        self.cli('scan', '--force')
        self.assertEqual(sum(r[8] for r in self.usage('codex')), 102)
        self.path1.unlink()
        self.write(count(counters(150, 5)), path=archived)
        self.cli('scan')
        self.assertEqual(sum(r[8] for r in self.usage('codex')), 155)
        self.assertIn('skipped=1', self.cli('scan'))
        self.cli('scan', '--force')
        self.assertEqual(sum(r[8] for r in self.usage('codex')), 155)
        archived.unlink()
        self.cli('scan')
        self.assertEqual(self.usage('codex'), [])
        self.assertNotIn('codex', self.cache.agent_activity())

    def scan_with_shorter_archive_copy(self):
        when = datetime(2026, 4, 1, 12, 0).astimezone()
        self.write(meta('s1'), count(counters(100, 10)), when=when)
        archived = self.root / 'archived_sessions/rollout-old.jsonl'
        archived.parent.mkdir()
        archived.write_bytes(self.path1.read_bytes())
        self.write(count(counters(120, 15)), when=when)
        self.cli('scan')
        return archived, when

    def test_unchanged_inventory_skips_duplicate_logs_but_force_rereads_them(self):
        archived, when = self.scan_with_shorter_archive_copy()
        before = self.snapshot()
        with patch('tl.codex.open', side_effect=AssertionError('reopened an unchanged log')):
            self.assertIn('skipped=1', self.cli('scan'))
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.cache.con.execute('SELECT rows_seen FROM sources').fetchone(), (2,))

        # A same-length manual edit with a preserved timestamp needs --force.
        stamp = self.path1.stat().st_mtime_ns
        self.path1.write_bytes(archived.read_bytes())
        self.write(count(counters(180, 15)), when=when)
        os.utime(self.path1, ns=(stamp, stamp))
        self.assertIn('skipped=1', self.cli('scan'))
        self.assertIn('2 read', self.cli('scan', '--force'))
        self.assertEqual(self.usage('codex')[0][8:], (195, 2))

    def test_growing_duplicate_becomes_the_source_and_can_move_without_new_data(self):
        archived, when = self.scan_with_shorter_archive_copy()
        self.assertEqual(self.usage('codex')[0][8:], (135, 2))
        self.write(count(counters(140, 20)), count(counters(160, 25)), path=archived, when=when)
        self.cli('scan')
        self.assertEqual(self.usage('codex')[0][8:], (185, 3))
        moved = archived.rename(archived.with_name('moved.jsonl'))
        self.assertIn('STALE', self.cli('doctor'))
        self.cli('scan')
        source, = self.cache.con.execute('SELECT source FROM usage').fetchone()
        self.assertTrue(moved.samefile(source))
        self.assertEqual(self.usage('codex')[0][8:], (185, 3))
        self.assertEqual(self.cache.minute_total('0000', '9999'), 185)

    @unittest.skipUnless(os.name == 'posix', 'POSIX directory symlinks')
    def test_alternating_codex_home_alias_and_default_keeps_one_history(self):
        self.write(meta('s1'), count(counters(100, 10)))
        alias = self.home / 'other path'
        alias.symlink_to(self.root, target_is_directory=True)
        self.cli('scan')
        with patch.dict(os.environ, HOME=str(self.home), TOKENLENS_HOME='',
                        CODEX_HOME=str(alias), OPENCODE_DB=''):
            self.cli('scan')
            self.write(count(counters(140, 15)))
            self.cli('scan')
        self.cli('scan')
        report = json.loads(self.cli('status', '--json'))
        self.assertEqual([row['state'] for row in report['sources']], ['fresh'])
        self.assertEqual(report['total'], 155)
        self.assertEqual(self.cache.con.execute('SELECT count(*) FROM codex_files').fetchone(), (1,))

    @unittest.skipUnless(os.name == 'nt', 'Windows path aliases')
    def test_different_windows_path_spelling_does_not_duplicate_history(self):
        self.write(meta('s1'), count(counters(100, 10)))
        self.cli('scan')
        alternate = self.home.with_name('HOME')
        if not alternate.is_dir():
            self.skipTest('Case-sensitive volume')
        with patch.dict(os.environ, TOKENLENS_HOME=str(alternate)):
            self.cli('scan')
            report = json.loads(self.cli('status', '--json'))
        self.assertEqual([row['state'] for row in report['sources']], ['fresh'])
        self.assertEqual(report['total'], 110)
        self.assertEqual(self.cache.con.execute('SELECT COUNT(*) FROM codex_files').fetchone(), (1,))

    def test_custom_home_and_status_never_reads_logs(self):
        root = self.home / 'custom codex'
        logs = root / 'archived_sessions'
        logs.mkdir(parents=True)
        self.write(meta('s1'), count(counters(90, 10)), path=logs / 'rollout-s1.jsonl')
        with patch.dict(os.environ, CODEX_HOME=str(root), TOKENLENS_HOME=''):
            # Windows may expand an 8.3 path in the runner's temporary home.
            paths = [p for agent, p in discover.all_sources() if agent == 'codex']
            self.assertEqual(len(paths), 1)
            self.assertTrue(root.samefile(paths[0]))
            with patch('tl.discover.hermes_dbs', return_value=[]), \
                    patch('tl.discover.zcode_dbs', return_value=[]), \
                    patch('tl.discover.opencode_dbs', return_value=[]), \
                    patch('tl.discover.claude_files', return_value=[]), \
                    patch('tl.discover.dsh_files', return_value=[]):
                self.cli('scan')
                with patch('os.walk', side_effect=AssertionError('status walked rollout tree')), \
                        patch('builtins.open', side_effect=AssertionError('status opened a file')):
                    report = json.loads(self.cli('status', '--json'))
                self.assertEqual(report['total'], 100)

    def test_reset_and_repeated_zero(self):
        self.write(meta('s1'), count(counters(100, 2)), count(counters(0, 0)),
                   count(counters(0, 0)), count(counters(25, 1)))
        self.cli('scan')
        self.assertEqual(self.usage('codex')[0][8:], (128, 2))

    def snapshot(self):
        return [self.cache.con.execute(f'SELECT * FROM {table} ORDER BY 1,2,3').fetchall()
                for table in ('usage', 'usage_hour', 'usage_minute', 'codex_files')]

    def test_appends_resume_at_the_old_boundary_and_match_full_scan(self):
        from tl import codex
        stamp = datetime(2026, 4, 1, 23, 59).astimezone()
        self.write(meta('child', forked_from_id='p'), model('a'),
                   ('response_item', {'text': 'private message' * 30000}),
                   count(counters(500, 10, 200), counters(50, 2, 20)), when=stamp)
        self.cli('scan')
        offset = self.path1.stat().st_size
        self.write(count(counters(500, 10, 200)), count(counters(600, 12, 250)), when=stamp)
        self.write(model('b'), count(counters(620, 14, 260, 1)),
                   count(counters(3, 1)), when=stamp + timedelta(minutes=1))
        with patch('tl.codex._records', wraps=codex._records) as records:
            self.assertIn('1 resumed', self.cli('scan'))
            self.assertEqual(records.call_args.kwargs['offset'], offset)
        updated = self.snapshot()
        self.assertEqual([r[8:] for r in self.usage('codex')], [(154, 2), (26, 2)])
        self.assertEqual(self.cache.minute_total('2026-04-01T23:59','2026-04-01T23:59'), 154)
        self.assertIn('skipped=1', self.cli('scan'))
        self.assertIn('0 resumed', self.cli('scan', '--force'))
        self.assertEqual(updated, self.snapshot())
        self.assertNotIn('private message', '\n'.join(self.cache.con.iterdump()))

    def test_resume_without_pread_handles_crlf_and_keeps_the_stream_position(self):
        from tl import codex
        self.write(meta('s1'), model('gpt-test'), b' ' * 12000 + b'\r\n', count(counters(10, 2)))
        self.path1.write_bytes(self.path1.read_bytes().replace(b'}\n', b'}\r\n'))
        size = self.path1.stat().st_size
        with self.path1.open('rb') as stream:
            stream.read(17)
            expected = codex._boundary(stream, size)
            with patch.object(os, 'pread', None, create=True):
                self.assertEqual(codex._boundary(stream, size), expected)
                self.assertEqual(stream.tell(), 17)
                self.assertEqual(stream.read(), self.path1.read_bytes()[17:])
                self.cli('scan')
                self.write(count(counters(18, 4)))
                self.assertIn('1 resumed', self.cli('scan'))
        self.assertEqual(self.usage('codex')[0][8:], (22, 2))

    def test_rewritten_and_truncated_files_replace_old_usage(self):
        self.write(meta('s1'), model('a'), count(counters(100, 5)))
        self.cli('scan')
        self.path1.write_bytes(b'')
        self.write(meta('s2'), model('another model'), count(counters(7, 2)),
                   count(counters(44, 3)))
        self.assertIn('0 resumed', self.cli('scan'))
        self.assertEqual(self.usage('codex')[0][0:2], ('s2','another model'))
        self.assertEqual(self.usage('codex')[0][8:], (47, 2))
        self.path1.write_bytes(b'')
        self.write(meta('s2'), count(counters(5, 2)))
        self.cli('scan')
        self.assertEqual(self.usage('codex')[0][8:], (7, 1))

    def test_partial_final_event_revisited_and_exactly_once(self):
        self.write(meta('s1'), model('a'), count(counters(100, 2)))
        self.cli('scan')
        event = json.dumps({'timestamp': '2026-04-12T12:00:00Z', 'type': 'event_msg',
                            'payload': count(counters(108, 3))[1]}).encode()
        self.write(event[:-5])
        self.cli('scan')
        self.assertEqual(sum(r[8] for r in self.usage()), 102)
        self.write(event[-5:])
        self.cli('scan')
        self.assertEqual(sum(r[8] for r in self.usage()), 111)
        self.write(b'\n', count(counters(113, 4)))
        self.cli('scan')
        self.assertEqual(sum(r[8] for r in self.usage()), 117)
        snapshot = self.snapshot()
        self.cli('scan', '--force')
        self.assertEqual(self.snapshot(), snapshot)

    def test_doctor_flags_changes_without_reading_rollout_contents(self):
        self.write(meta('s1'), count(counters(50, 6)))
        self.cli('scan')
        self.assertIn('fresh', self.cli('doctor'))
        self.write(count(counters(55, 7)))
        with patch('tl.codex._records', side_effect=AssertionError('opened logs')):
            self.assertIn('STALE', self.cli('doctor'))
        self.cli('scan')
        self.assertIn('fresh', self.cli('doctor'))

    def test_interrupted_append_rolls_back_counters_and_checkpoint(self):
        from tl.cache import Cache
        self.write(meta('s1'), count(counters(14, 3)))
        self.cli('scan')
        snapshot = self.snapshot()
        self.write(count(counters(19, 5)))
        append = Cache.append_usage

        def interrupt(*args, **kwargs):
            append(*args, **kwargs)
            raise OSError('write interrupted')

        with patch.object(Cache, 'append_usage', interrupt):
            self.cli('scan', rc=2)
        self.assertEqual(self.snapshot(), snapshot)
        self.cli('scan')
        self.assertEqual(self.usage('codex')[0][8:], (24, 2))
