"""Path, Unicode and launch behavior shared by source and bundled builds."""
import io
import ntpath
import os
import sys
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import Mock, patch

from tl import cli, dashboard, db, discover, panel


class TestWindows(unittest.TestCase):
    def test_repeat_dashboard_launch_forwards_filters_before_loading_gtk(self):
        api = Mock()
        api.activate_dashboard.return_value = True
        with patch.dict(sys.modules, {'tl.win32': api, 'tl.ui': None}), \
                patch.object(sys, 'platform', 'win32'):
            self.assertEqual(dashboard.run('usage.db', days=7, agent='codex'), 0)
        api.activate_dashboard.assert_called_once_with(7, 'codex', 'usage.db')

    def test_windows_cairo_avoids_initializing_unused_gpu_backends(self):
        api, gui = Mock(), Mock()
        api.activate_dashboard.return_value = False
        with patch.dict(sys.modules, {'tl.win32': api, 'tl.ui': gui}), \
                patch.object(sys, 'platform', 'win32'), patch.dict(os.environ):
            os.environ.pop('GSK_RENDERER', None)
            os.environ.pop('GDK_DISABLE', None)
            dashboard.run()
            self.assertEqual(os.environ['GSK_RENDERER'], 'cairo')
            self.assertIn('d3d11', os.environ['GDK_DISABLE'])
            os.environ['GSK_RENDERER'] = 'vulkan'
            os.environ.pop('GDK_DISABLE')
            dashboard.run()
            self.assertNotIn('GDK_DISABLE', os.environ)
            self.assertEqual(os.environ['GSK_RENDERER'], 'vulkan')

    def test_cache_location_and_explicit_override(self):
        with patch.dict(os.environ, USERPROFILE=r'C:\Users\Ada',
                        LOCALAPPDATA=r'D:\User Data\München', TOKENLENS_CACHE=''), \
                patch.object(os, 'path', ntpath), patch.object(sys, 'platform', 'win32'):
            self.assertEqual(discover.windows_data_dir(), r'D:\User Data\München\TokenLens')
            self.assertEqual(cli.cache_path(), r'D:\User Data\München\TokenLens\tokenlens.db')
            del os.environ['LOCALAPPDATA']
            self.assertEqual(cli.cache_path(), r'C:\Users\Ada\AppData\Local\TokenLens\tokenlens.db')
            os.environ['TOKENLENS_CACHE'] = r'F:\Other\custom.db'
            self.assertEqual(cli.cache_path(), r'F:\Other\custom.db')

    def test_database_uris_preserve_windows_drive_and_unc_paths(self):
        with patch.object(os, 'path', ntpath), patch.object(sys, 'platform', 'win32'):
            self.assertEqual(db.readonly_uri(r'D:\User Data\Zoë #12\100%.db'),
                             'file:///D:/User%20Data/Zo%C3%AB%20%2312/100%25.db?mode=ro')
            self.assertEqual(db.readonly_uri(r'\\office\Home Share\cache.db'),
                             'file:////office/Home%20Share/cache.db?mode=ro')

    def test_relative_overrides_keep_the_launch_directory_across_windows_processes(self):
        paths = {'TOKENLENS_HOME': 'User [東京] #1', 'TOKENLENS_CACHE': 'data/cache.db',
                 'LOCALAPPDATA': 'Local data', 'CLAUDE_CONFIG_DIR': 'Claude [config]'}
        for command in ('scan', 'dashboard', 'tray'):
            with self.subTest(command=command), patch.dict(os.environ, paths), \
                    patch.object(sys, 'platform', 'win32'), \
                    patch.object(cli, '_dispatch', side_effect=lambda _: os.environ.copy()):
                launched = cli.main([command])
                for key, path in paths.items():
                    self.assertEqual(launched[key], os.path.abspath(path))

    def test_scan_child_resolves_overrides_before_changing_to_the_bundle_folder(self):
        with patch.dict(os.environ, CODEX_HOME='logs/sessions-home', TOKENLENS_HOME='',
                        TOKENLENS_CACHE=':memory:', OPENCODE_DB='current.db'), \
                patch.object(sys, 'platform', 'win32'), \
                patch.object(dashboard.subprocess, 'CREATE_NO_WINDOW', 123, create=True), \
                patch.object(dashboard.subprocess, 'run') as run:
            dashboard._cli('scan', db_path='alt/cache.db')
            env = run.call_args.kwargs['env']
            self.assertEqual(env['TOKENLENS_CACHE'], os.path.abspath('alt/cache.db'))
            self.assertEqual(env['CODEX_HOME'], discover.codex_home())
            self.assertEqual(env['OPENCODE_DB'], 'current.db')
            dashboard._cli('scan')
            self.assertEqual(run.call_args.kwargs['env']['TOKENLENS_CACHE'], ':memory:')

    def test_redirected_cli_handles_text_outside_the_active_code_page(self):
        with io.BytesIO() as raw, io.TextIOWrapper(raw, encoding='cp1252') as stream, \
                patch.object(sys, 'platform', 'win32'), redirect_stdout(stream), \
                patch.object(cli, '_dispatch', side_effect=lambda _: print('東京 █░')):
            cli.main(['status'])
            stream.flush()
            self.assertEqual(raw.getvalue().decode('utf-8').strip(), '東京 █░')

    def test_tray_is_only_offered_on_windows(self):
        tray = Mock()
        tray.run.return_value = 0
        with patch.dict(sys.modules, {'tl.wintray': tray}), patch.object(sys, 'platform', 'win32'):
            self.assertEqual(cli.main(['tray']), 0)
            tray.run.assert_called_once_with()
        with patch.object(sys, 'platform', 'linux'), redirect_stderr(io.StringIO()), \
                self.assertRaises(SystemExit) as error:
            cli.main(['tray'])
        self.assertEqual(error.exception.code, 2)

    def test_old_panel_timestamp_uses_portable_day(self):
        timestamp = time.mktime((2026, 2, 3, 11, 10, 0, 0, 0, -1))
        self.assertEqual(panel._timestamp(timestamp, timestamp + 7200),
                         time.strftime('Last scan %b 3, 11:10', time.localtime(timestamp)))
