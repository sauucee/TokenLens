"""User-requested GitHub release checks. Downloads are handled by the browser."""
from dataclasses import dataclass
import http.client
import json
import os
from pathlib import Path
import re
import shlex
import sys
import urllib.error
import urllib.request

from . import __version__

REPOSITORY = 'https://github.com/sauucee/TokenLens'
RELEASES_URL = REPOSITORY + '/releases'
LATEST_API = 'https://api.github.com/repos/sauucee/TokenLens/releases/latest'
ROOT = Path(__file__).resolve().parent.parent
MAX_RESPONSE = 1024 * 1024
TIMEOUT = 10
_NUMBER = r'(?:0|[1-9][0-9]{0,5})'
_VERSION = re.compile(rf'{_NUMBER}\.{_NUMBER}\.{_NUMBER}')


class UpdateError(RuntimeError):
    """A release-check error that can be shown directly in the update dialog."""


def _version(value):
    if not isinstance(value, str) or not _VERSION.fullmatch(value):
        raise ValueError('Expected a stable three-part version')
    return tuple(map(int, value.split('.')))


@dataclass(frozen=True)
class Release:
    version: str
    tag: str
    installer_url: str | None = None
    portable_url: str | None = None

    @property
    def page_url(self):
        return RELEASES_URL + '/tag/' + self.tag

    def compare_installed(self, installed=None):
        latest, current = _version(self.version), _version(installed or __version__)
        return (latest > current) - (latest < current)


@dataclass(frozen=True)
class Upgrade:
    label: str
    url: str
    instructions: str
    command: str | None = None


def _asset_url(assets, tag, filename):
    """Only offer a completely uploaded asset at its exact official URL."""
    matching = [asset for asset in assets
                if isinstance(asset, dict) and asset.get('name') == filename]
    if len(matching) != 1:
        return None
    asset = matching[0]
    size = asset.get('size')
    expected = f'{RELEASES_URL}/download/{tag}/{filename}'
    if (asset.get('state') == 'uploaded' and type(size) is int and size > 0
            and asset.get('browser_download_url') == expected):
        return expected
    return None


def check():
    """Read the latest public stable release, without sending any usage data."""
    request = urllib.request.Request(
        LATEST_API,
        headers={'Accept': 'application/vnd.github+json',
                 'X-GitHub-Api-Version': '2022-11-28',
                 'User-Agent': 'TokenLens/' + __version__},
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            if response.geturl() != LATEST_API:
                raise UpdateError('GitHub returned an unexpected address. Open Releases to check manually.')
            body = response.read(MAX_RESPONSE + 1)
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 429):
            raise UpdateError('GitHub’s request limit was reached. Try again later or open Releases.') from None
        if exc.code == 404:
            raise UpdateError('No public release is available yet. Try again later or open Releases.') from None
        raise UpdateError('GitHub is unavailable. Try again later or open Releases.') from None
    except (OSError, urllib.error.URLError, http.client.HTTPException):
        raise UpdateError('Could not reach GitHub. Check your internet connection and try again.') from None
    try:
        if len(body) > MAX_RESPONSE:
            raise ValueError('Response too large')
        payload = json.loads(body.decode('utf-8'))
        if not isinstance(payload, dict):
            raise ValueError('Expected a release')
        tag = payload.get('tag_name')
        if not isinstance(tag, str):
            raise ValueError('Missing tag')
        version = tag.removeprefix('v')
        _version(version)
        if payload.get('draft') is not False or payload.get('prerelease') is not False:
            raise ValueError('Not a published stable release')
        assets = payload.get('assets')
        if not isinstance(assets, list):
            raise ValueError('Missing assets')
        stem = f'TokenLens-{version}-windows-x64'
        return Release(version, tag,
                       _asset_url(assets, tag, stem + '-setup.exe'),
                       _asset_url(assets, tag, stem + '.zip'))
    except (UnicodeError, ValueError, RecursionError):
        raise UpdateError('GitHub returned an unsupported release response. Open Releases to check manually.') from None


def _windows_packaged():
    """A Store/MSIX copy must use its package provider for replacement."""
    import ctypes
    from ctypes import wintypes
    try:
        function = ctypes.WinDLL('kernel32', use_last_error=True).GetCurrentPackageFullName
        function.argtypes = [ctypes.POINTER(wintypes.UINT), wintypes.LPWSTR]
        function.restype = wintypes.LONG
        length = wintypes.UINT()
        result = function(ctypes.byref(length), None)
        # APPMODEL_ERROR_NO_PACKAGE; other errors conservatively use guidance.
        return result != 15700
    except (AttributeError, OSError):
        return True


def _registered_install(root):
    """Copied installer folders must not be mistaken for the registered app."""
    try:
        import winreg
        key = r'Software\Microsoft\Windows\CurrentVersion\Uninstall\TokenLens'
        access = winreg.KEY_READ | winreg.KEY_WOW64_64KEY
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0, access) as handle:
            location, _ = winreg.QueryValueEx(handle, 'InstallLocation')
        return (isinstance(location, str) and (root / 'Uninstall.exe').is_file()
                and os.path.normcase(str(Path(location).resolve()))
                == os.path.normcase(str(root.resolve())))
    except (ImportError, OSError, ValueError):
        return False


def _distribution(root):
    if sys.platform == 'win32' and (root / 'TokenLens.exe').is_file():
        if _windows_packaged():
            return 'store'
        return 'installer' if _registered_install(root) else 'portable'
    return 'source'


def upgrade_for(release, *, root=None):
    """Describe the right upgrade route; never execute or replace app files."""
    root = Path(root) if root is not None else ROOT
    kind = _distribution(root)
    if kind == 'store':
        return Upgrade('View release', release.page_url,
                       'Update this packaged copy through the Microsoft Store or the provider '
                       'that supplied it. Use that channel to keep receiving package updates.')
    if kind in ('installer', 'portable'):
        url = release.installer_url if kind == 'installer' else release.portable_url
        if not url:
            return Upgrade('View release', release.page_url,
                           'A matching Windows download is not available for this release. '
                           'Open the release page for availability and instructions.')
        if kind == 'installer':
            return Upgrade('Download installer', url,
                           'Open the downloaded installer after closing the dashboard, choosing '
                           'Quit tray, and letting any scan finish. Setup keeps your usage history, '
                           'appearance settings, and sign-in preference.')
        return Upgrade('Download ZIP', url,
                       'Close the dashboard, choose Quit tray, and let any scan finish. '
                       'Extract the downloaded ZIP into a fresh folder and open TokenLens.exe '
                       'there. Your usage history and appearance settings are kept.')
    if sys.platform == 'win32':
        return Upgrade('View release', release.page_url,
                       'This copy runs from source. Follow the release instructions to update '
                       'the application files, then reopen TokenLens. Your per-user usage '
                       'history and appearance settings are kept.')
    if (root / '.git').exists():
        command = (f'git -C {shlex.quote(str(root))} pull --ff-only'
                   f' && {shlex.quote(str(root / "tokenlens"))} dashboard')
        return Upgrade('View release', release.page_url,
                       'Close the dashboard before running this command. It updates your current '
                       'branch from its configured remote and reopens TokenLens. It stops if a '
                       'fast-forward update is not possible. Your .cache usage history is kept.',
                       command)
    return Upgrade('View release', release.page_url,
                   'This copy runs from source. Follow the release instructions to update the '
                   'application files, keeping the .cache folder that holds your usage history.')
