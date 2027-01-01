"""Explicit release checks and upgrade guidance; no network or browser access."""
import io
import http.client
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import urllib.error

from tl import updates


REPO = 'https://github.com/sauucee/TokenLens'
API = 'https://api.github.com/repos/sauucee/TokenLens/releases/latest'


def release_payload(tag='v2.0.0', **changes):
    version = tag.removeprefix('v')
    assets = []
    for suffix in ('-setup.exe', '.zip'):
        name = f'TokenLens-{version}-windows-x64{suffix}'
        assets.append(dict(name=name, state='uploaded', size=100,
                           browser_download_url=f'{REPO}/releases/download/{tag}/{name}'))
    payload = dict(tag_name=tag, draft=False, prerelease=False, assets=assets)
    payload.update(changes)
    return payload


class Response(io.BytesIO):
    def geturl(self):
        return API


class TestUpdateCheck(unittest.TestCase):
    def fetch(self, payload):
        response = Response(json.dumps(payload).encode('utf-8'))
        with patch.object(updates.urllib.request, 'urlopen', return_value=response) as get:
            result = updates.check()
        self.assertTrue(response.closed)
        request = get.call_args.args[0]
        self.assertEqual(request.full_url, API)
        self.assertEqual(request.get_method(), 'GET')
        self.assertEqual(request.get_header('Accept'), 'application/vnd.github+json')
        self.assertNotIn('Authorization', request.headers)
        self.assertIsNone(request.data)
        self.assertGreater(get.call_args.kwargs['timeout'], 0)
        self.assertLessEqual(get.call_args.kwargs['timeout'], 15)
        return result

    def test_stable_release_has_only_official_published_downloads(self):
        result = self.fetch(release_payload())
        self.assertEqual(result.version, '2.0.0')
        self.assertEqual(result.tag, 'v2.0.0')
        self.assertEqual(result.page_url, REPO + '/releases/tag/v2.0.0')
        self.assertEqual(result.installer_url,
                         REPO + '/releases/download/v2.0.0/TokenLens-2.0.0-windows-x64-setup.exe')
        self.assertEqual(result.portable_url,
                         REPO + '/releases/download/v2.0.0/TokenLens-2.0.0-windows-x64.zip')

    def test_semantic_version_order_prevents_downgrades(self):
        for latest, installed, expected in (
            ('1.10.0', '1.9.0', 1), ('1.2.0', '1.2.0', 0),
            ('1.1.0', '1.2.0', -1), ('2.0.0', '1.99.99', 1),
        ):
            with self.subTest(latest=latest, installed=installed):
                self.assertEqual(updates.Release(latest, 'v' + latest).compare_installed(installed),
                                 expected)

    def test_release_links_are_derived_from_tag_not_arbitrary_html_url(self):
        result = self.fetch(release_payload(html_url='file:///etc/passwd',
                                            body='<script>untrusted notes</script>'))
        self.assertEqual(result.page_url, REPO + '/releases/tag/v2.0.0')

    def test_unprefixed_stable_tag_is_supported(self):
        self.assertEqual(self.fetch(release_payload('2.0.0')).page_url,
                         REPO + '/releases/tag/2.0.0')

    def test_absent_windows_assets_falls_back_to_release(self):
        payload = release_payload()
        payload['assets'] = []
        release = self.fetch(payload)
        self.assertIsNone(release.installer_url)
        self.assertIsNone(release.portable_url)

    def test_asset_url_must_match_exact_repository_tag_and_filename(self):
        for url in (
            'https://example.com/TokenLens.exe',
            REPO.replace('https:', 'http:') + '/releases/download/v2.0.0/TokenLens-2.0.0-windows-x64-setup.exe',
            REPO + '/releases/download/v1.0.0/TokenLens-2.0.0-windows-x64-setup.exe',
            REPO + '/releases/download/v2.0.0/TokenLens-2.0.0-windows-x64-setup.exe?redirect=1',
        ):
            with self.subTest(url=url):
                payload = release_payload()
                payload['assets'][0]['browser_download_url'] = url
                self.assertIsNone(self.fetch(payload).installer_url)

    def test_incomplete_or_duplicate_assets_are_not_offered(self):
        for changes in ({'state': 'starter'}, {'size': 0}, {'size': True}):
            payload = release_payload()
            payload['assets'][0].update(changes)
            self.assertIsNone(self.fetch(payload).installer_url)
        payload = release_payload()
        payload['assets'].append(payload['assets'][0].copy())
        self.assertIsNone(self.fetch(payload).installer_url)

    def test_drafts_prereleases_and_invalid_metadata_are_rejected(self):
        payloads = [None, [], {}, {'tag_name': 'v2.0.0'},
                    release_payload(draft=True), release_payload(prerelease=True)]
        for tag in ('v2.0.0-rc1', 'v2.0', '../../bad', 'v02.0.0',
                    'v2.0.0\n', 'v' + '9' * 100 + '.0.0'):
            payloads.append(release_payload(tag))
        for payload in payloads:
            with self.subTest(payload=payload):
                with self.assertRaises(updates.UpdateError):
                    self.fetch(payload)

    def test_non_json_invalid_utf8_and_oversized_responses_are_rejected(self):
        for body in (b'<html>unavailable</html>', b'\xff', b' ' * (1024 * 1024 + 1)):
            with self.subTest(size=len(body)):
                with patch.object(updates.urllib.request, 'urlopen', return_value=Response(body)):
                    with self.assertRaises(updates.UpdateError):
                        updates.check()

    def test_redirected_api_response_is_rejected(self):
        response = Response(json.dumps(release_payload()).encode())
        response.geturl = lambda: 'https://example.com/release'
        with patch.object(updates.urllib.request, 'urlopen', return_value=response):
            with self.assertRaises(updates.UpdateError):
                updates.check()

    def test_network_rate_limit_and_missing_release_have_useful_messages(self):
        for error, message in (
            (urllib.error.URLError('private network diagnostics'), 'connection'),
            (TimeoutError('internal socket address'), 'connection'),
            (http.client.IncompleteRead(b'partial response'), 'connection'),
            (urllib.error.HTTPError(API, 403, 'Forbidden', {}, None), 'limit'),
            (urllib.error.HTTPError(API, 429, 'Too many requests', {}, None), 'limit'),
            (urllib.error.HTTPError(API, 404, 'Not found', {}, None), 'public release'),
        ):
            with self.subTest(error=type(error).__name__, message=message):
                with patch.object(updates.urllib.request, 'urlopen', side_effect=error):
                    with self.assertRaises(updates.UpdateError) as caught:
                        updates.check()
                self.assertIn(message, str(caught.exception).lower())
                self.assertNotIn('private network diagnostics', str(caught.exception))
                self.assertNotIn('internal socket address', str(caught.exception))


class TestUpgradeGuidance(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='TokenLens space ')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.release = updates.Release('2.0.0', 'v2.0.0', 'installer', 'portable')

    def plan(self, kind, release=None):
        with patch.object(updates, '_distribution', return_value=kind):
            return updates.upgrade_for(release or self.release, root=self.root)

    def test_installed_windows_offers_installer_with_shutdown_instructions(self):
        plan = self.plan('installer')
        self.assertEqual((plan.label, plan.url), ('Download installer', 'installer'))
        self.assertIn('tray', plan.instructions.lower())
        self.assertIn('scan', plan.instructions.lower())
        self.assertIn('history', plan.instructions.lower())
        self.assertIsNone(plan.command)

    def test_portable_offers_zip_and_fresh_folder(self):
        plan = self.plan('portable')
        self.assertEqual((plan.label, plan.url), ('Download ZIP', 'portable'))
        self.assertIn('fresh folder', plan.instructions.lower())
        self.assertIn('history', plan.instructions.lower())
        self.assertIsNone(plan.command)

    def test_missing_asset_has_honest_release_fallback(self):
        release = updates.Release('2.0.0', 'v2.0.0')
        for kind in ('installer', 'portable'):
            plan = self.plan(kind, release)
            self.assertEqual((plan.label, plan.url), ('View release', release.page_url))
            self.assertIn('not available', plan.instructions.lower())

    def test_packaged_windows_never_offers_exe_or_zip(self):
        plan = self.plan('store')
        self.assertEqual(plan.url, self.release.page_url)
        self.assertIn('store', plan.instructions.lower())
        self.assertIsNone(plan.command)

    def test_source_checkout_including_worktree_has_shell_quoted_copyable_steps(self):
        import shlex
        root = self.root / "a user's $(do not run) checkout"
        root.mkdir()
        for directory in (True, False):
            with self.subTest(git_directory=directory):
                git = root / '.git'
                git.mkdir() if directory else git.write_text('gitdir: /other/repo')
                with patch.object(updates, '_distribution', return_value='source'), \
                        patch.object(updates.sys, 'platform', 'linux'):
                    plan = updates.upgrade_for(self.release, root=root)
                self.assertIn('current branch', plan.instructions.lower())
                self.assertIn('git -C ' + shlex.quote(str(root)) + ' pull --ff-only', plan.command)
                self.assertIn(shlex.quote(str(root / 'tokenlens')) + ' dashboard', plan.command)
                self.assertIn('&&', plan.command)
                git.rmdir() if directory else git.unlink()

    def test_non_git_source_has_release_guidance_without_a_broken_command(self):
        with patch.object(updates.sys, 'platform', 'linux'):
            plan = self.plan('source')
        self.assertEqual(plan.url, self.release.page_url)
        self.assertIsNone(plan.command)
        self.assertIn('.cache', plan.instructions)

    def test_windows_source_avoids_posix_command_and_uses_per_user_history(self):
        (self.root / '.git').mkdir()
        with patch.object(updates.sys, 'platform', 'win32'):
            plan = self.plan('source')
        self.assertIsNone(plan.command)
        self.assertEqual(plan.url, self.release.page_url)
        self.assertIn('per-user', plan.instructions)
        self.assertNotIn('.cache', plan.instructions)

    def test_windows_distribution_gives_package_identity_precedence(self):
        (self.root / 'TokenLens.exe').touch()
        with patch.object(updates.sys, 'platform', 'win32'), \
                patch.object(updates, '_windows_packaged', return_value=True), \
                patch.object(updates, '_registered_install', return_value=True):
            self.assertEqual(updates._distribution(self.root), 'store')

    def test_windows_installer_and_portable_are_distinct_from_source(self):
        with patch.object(updates.sys, 'platform', 'win32'), \
                patch.object(updates, '_windows_packaged', return_value=False), \
                patch.object(updates, '_registered_install', return_value=False):
            self.assertEqual(updates._distribution(self.root), 'source')
            (self.root / 'TokenLens.exe').touch()
            self.assertEqual(updates._distribution(self.root), 'portable')
            with patch.object(updates, '_registered_install', return_value=True):
                self.assertEqual(updates._distribution(self.root), 'installer')

    def test_store_python_does_not_make_a_source_checkout_a_store_app(self):
        with patch.object(updates.sys, 'platform', 'win32'), \
                patch.object(updates, '_windows_packaged', return_value=True):
            self.assertEqual(updates._distribution(self.root), 'source')

    def test_registered_install_requires_the_matching_bundle_and_uninstaller(self):
        registry = Mock()
        registry.KEY_READ, registry.KEY_WOW64_64KEY = 1, 256
        handle = Mock()
        registry.OpenKey.return_value.__enter__ = Mock(return_value=handle)
        registry.OpenKey.return_value.__exit__ = Mock()
        registry.QueryValueEx.return_value = (str(self.root), 1)
        with patch.dict('sys.modules', {'winreg': registry}):
            self.assertFalse(updates._registered_install(self.root))
            (self.root / 'Uninstall.exe').touch()
            self.assertTrue(updates._registered_install(self.root))
            registry.QueryValueEx.return_value = (str(self.root / 'different'), 1)
            self.assertFalse(updates._registered_install(self.root))
        self.assertEqual(registry.OpenKey.call_args.args[-1], 257)
        registry.QueryValueEx.assert_called_with(handle, 'InstallLocation')

    def test_uninstaller_alone_does_not_make_a_registered_install(self):
        (self.root / 'Uninstall.exe').touch()
        registry = Mock()
        registry.KEY_READ, registry.KEY_WOW64_64KEY = 1, 256
        registry.OpenKey.side_effect = OSError('missing key')
        with patch.dict('sys.modules', {'winreg': registry}):
            self.assertFalse(updates._registered_install(self.root))


if __name__ == '__main__':
    unittest.main()
