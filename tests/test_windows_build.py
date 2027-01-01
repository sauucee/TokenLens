"""Portable tests for the Windows package builder. No compiler or network needed."""
import hashlib
import io
from pathlib import Path, PurePosixPath
import tempfile
import unittest
from unittest.mock import patch
import urllib.error

from install.windows import build


class TestWindowsBuild(unittest.TestCase):
    def setUp(self):
        cache = tempfile.TemporaryDirectory()
        self.addCleanup(cache.cleanup)
        self.root = Path(cache.name)
        self.body = b'fake test package'
        self.name = 'mingw-w64-ucrt-x86_64-example++-1~1-1-any.pkg.tar.zst'
        self.row = hashlib.sha256(self.body).hexdigest() + '  ' + self.name

    def test_download_checks_then_reuses_the_cached_file(self):
        with patch.object(build.urllib.request, 'urlopen', return_value=io.BytesIO(self.body)) as fetch:
            target = build.package(self.root, self.row)
            self.assertEqual(target, self.root / self.name)
            self.assertEqual(target.read_bytes(), self.body)
            self.assertEqual(build.package(self.root, self.row), target)
            fetch.assert_called_once_with(build.BASE + self.name, timeout=90)
            target.write_bytes(b'corrupt')
            with self.assertRaisesRegex(ValueError, 'cached package'):
                build.package(self.root, self.row)
        self.assertEqual(list(self.root.iterdir()), [target])

    def test_failed_download_does_not_populate_cache(self):
        with patch.object(build.urllib.request, 'urlopen', return_value=io.BytesIO(b'corrupt')):
            with self.assertRaisesRegex(ValueError, 'Checksum mismatch'):
                build.package(self.root, self.row)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_interrupted_download_retries(self):
        with patch.object(build.urllib.request, 'urlopen', side_effect=[
                urllib.error.URLError('temporary'), io.BytesIO(self.body)]), patch.object(build.time, 'sleep'):
            self.assertEqual(build.package(self.root, self.row).read_bytes(), self.body)
        self.assertEqual(list(self.root.iterdir()), [self.root / self.name])

    def test_package_pins_are_unique_and_constrained(self):
        rows = (build.HERE / 'packages.sha256').read_text().splitlines()
        names = set()
        for row in rows:
            checksum, name = row.split()
            self.assertRegex(checksum, r'^[a-f0-9]{64}$')
            self.assertNotIn(name, names)
            names.add(name)
            with patch.object(build, 'digest', return_value=checksum):
                (self.root / name).touch()
                self.assertEqual(build.package(self.root, row), self.root / name)
        self.assertTrue(any('-python-3.14.' in name for name in names))
        with self.assertRaises(ValueError):
            build.package(self.root, self.row.replace(self.name, '../' + self.name))

    def test_runtime_excludes_development_and_test_files(self):
        for name in ('bin/python.exe', 'bin/gtk4-demo.exe', 'lib/python3.14/test/example.py',
                     'lib/python3.14/site-packages/pip/main.py', 'lib/python3.14/gi.pyc', 'include/gtk.h'):
            self.assertFalse(build.wanted(PurePosixPath(name)), name)
        for name in ('bin/libgtk-4-1.dll', 'lib/python3.14/site-packages/gi/__init__.py',
                     'lib/python3.14/lib-dynload/_sqlite3.pyd', 'share/licenses/example/COPYING'):
            self.assertTrue(build.wanted(PurePosixPath(name)), name)

    def test_stage_includes_all_local_modules_license_and_dependency_notices(self):
        app = self.root / 'TokenLens'
        (app / 'runtime' / build.PIXBUF).mkdir(parents=True)
        with patch.object(build, 'trim_dlls'), patch.object(build.subprocess, 'run'):
            build.stage(app, [], '1.2.3')
        sources = {path.name: path for path in (build.ROOT / 'tl').glob('*.py')}
        staged = {path.name: path for path in (app / 'tl').glob('*.py')}
        self.assertIn('updates.py', staged, 'The Windows dashboard needs its update checker module')
        self.assertEqual(set(staged), set(sources))
        for name, source in sources.items():
            with self.subTest(module=name):
                self.assertEqual(staged[name].read_bytes(), source.read_bytes())
        self.assertEqual((app / 'LICENSE.txt').read_bytes(), (build.ROOT / 'LICENSE').read_bytes())
        self.assertIn('runtime/share/licenses', (app / 'THIRD-PARTY.txt').read_text(encoding='utf-8'))
        self.assertIn(r'Delete "$INSTDIR\LICENSE.txt"', ''.join(build.manifest(app)).splitlines())

    def test_uninstall_manifest_removes_only_its_own_files_then_empty_folders(self):
        folder = self.root / 'data' / '$1'
        folder.mkdir(parents=True)
        (folder / 'example.txt').touch()
        self.assertEqual(''.join(build.manifest(self.root)).splitlines(), [
            r'Delete "$INSTDIR\data\$$1\example.txt"', r'RMDir "$INSTDIR\data\$$1"',
            r'RMDir "$INSTDIR\data"'])
