"""Exercise an unpacked Windows bundle or an installed MSIX via its CLI alias."""
import argparse
import ctypes as C
from ctypes import wintypes as W
from contextlib import closing
from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time


def wait_for(process, description, probe):
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise AssertionError(f'{process.args} exited early ({process.returncode})')
        if result := probe():
            return result
        time.sleep(0.2)
    raise TimeoutError(f'Timed out waiting for {description}')


def dashboard_window(thread):
    # The hidden activation window ignores WM_CLOSE. Close only the actual
    # GTK window on our own dashboard's UI thread, without synthesizing input.
    callback = C.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
    enumerate_windows = api._bind(api.user, 'EnumThreadWindows', W.BOOL, W.DWORD, callback, W.LPARAM)
    visible = api._bind(api.user, 'IsWindowVisible', W.BOOL, W.HWND)
    title = api._bind(api.user, 'GetWindowTextW', C.c_int, W.HWND, W.LPWSTR, C.c_int)
    windows = []

    @callback
    def inspect(hwnd, _):
        text = C.create_unicode_buffer(128)
        if visible(hwnd) and title(hwnd, text, len(text)) and text.value == 'TokenLens':
            windows.append(hwnd)
        return True

    enumerate_windows(thread, inspect, 0)
    assert len(windows) <= 1, 'Multiple visible dashboard windows'
    return windows[0] if windows else None


def check_package(pid, expected):
    open_process = api._bind(api.kernel, 'OpenProcess', W.HANDLE, W.DWORD, W.BOOL, W.DWORD)
    full_name = api._bind(api.kernel, 'GetPackageFullName', W.LONG, W.HANDLE, W.LPUINT, W.LPWSTR)
    handle = open_process(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        raise C.WinError(C.get_last_error())
    try:
        name = C.create_unicode_buffer(256)
        size = W.UINT(len(name))
        error = full_name(handle, C.byref(size), name)
        if error:
            raise C.WinError(error)
        if name.value != expected:
            raise AssertionError(f'PID {pid} belongs to {name.value}, expected {expected}')
    finally:
        api.kernel.CloseHandle(handle)


def check_tls(bundle, home, run):
    # Run the real bundled Python, rather than the external test interpreter.
    # A junction needs no elevation and leaves the tested app files untouched.
    probe = home / 'TLS probe'
    probe.mkdir()
    host = probe / 'tokenlens-cli.exe'
    shutil.copyfile(bundle / host.name, host)
    (probe / 'start.py').write_text(f'''
import json
from pathlib import Path
import ssl
import sys
sys.path.insert(0, {str(bundle)!r})
from tl import updates
runtime = Path({str(bundle / 'runtime')!r}).resolve()
assert Path(ssl._ssl.__file__).resolve().is_relative_to(runtime)
context = ssl.create_default_context()
assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
assert context.cert_store_stats()['x509_ca'] > 0, 'Bundled Python has no trusted TLS roots'
print(json.dumps(context.cert_store_stats()))
''', encoding='utf-8')
    runtime = probe / 'runtime'
    run('cmd', '/d', '/c', 'mklink', '/J', runtime, bundle / 'runtime')
    try:
        assert json.loads(run(host))['x509_ca'] > 0
    finally:
        runtime.rmdir()  # Remove only the junction, never its target.


def check(bundle, home, package_full_name=None):
    gui, cli = bundle / 'TokenLens.exe', bundle / 'tokenlens-cli.exe'
    local = home / 'Local data #1'
    cache = local / 'TokenLens' / 'tokenlens.db'
    env = dict(os.environ, LOCALAPPDATA=str(local), TOKENLENS_HOME=str(home))
    for name in ('TOKENLENS_CACHE', 'CODEX_HOME', 'OPENCODE_DB', 'PYTHONHOME', 'PYTHONPATH'):
        env.pop(name, None)
    if package_full_name is not None:
        env['TOKENLENS_CACHE'] = str(cache)

    def run(*args):
        result = subprocess.run(args, cwd=home, env=env, timeout=45,
                                capture_output=True, encoding='utf-8')
        if result.returncode:
            raise AssertionError((args, result.returncode, result.stdout, result.stderr))
        return result.stdout

    def status():
        return json.loads(run(cli, 'status', '--json', '--details'))

    if package_full_name is None:
        check_tls(bundle, home, run)

    def scanned(total):
        # The asynchronous first scan can still be creating the schema.
        if cache.is_file():
            try:
                with closing(sqlite3.connect(cache.as_uri() + '?mode=ro', uri=True, timeout=0.2)) as db:
                    return db.execute('SELECT SUM(total) FROM usage').fetchone() == (total,)
            except sqlite3.OperationalError:
                return False

    def desktop(role, total):
        if package_full_name is not None:
            args = [cli, role]  # Launch through the registered alias, preserving package identity.
        else:
            args = [gui] if role == 'dashboard' else [gui, 'tray']
        process = subprocess.Popen(args, cwd=home, env=env)
        try:
            endpoint = wait_for(process, role, lambda: api.find_window(role, cache))
            pid = W.DWORD()
            thread = api.user.GetWindowThreadProcessId(endpoint, C.byref(pid))
            if not thread or pid.value != process.pid:
                raise AssertionError(f'Unexpected {role} owner')
            if package_full_name is not None:
                check_package(pid.value, package_full_name)
            wait_for(process, f'{role} scan ({total} tokens)', lambda: scanned(total))
            if role == 'dashboard':
                window = wait_for(process, 'GTK dashboard', lambda: dashboard_window(thread))
                run(cli, 'dashboard', '--days', '7', '--agent', 'codex')
                assert dashboard_window(thread) == window
            else:
                window = endpoint
                run(*args)
            assert api.find_window(role, cache) == endpoint
            if not api.user.PostMessageW(window, api.WM_CLOSE, 0, 0):
                raise C.WinError(C.get_last_error())
            code = process.wait(timeout=20)
            assert code == 0 and not api.find_window(role, cache), (role, code)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=10)

    empty = status()
    assert not empty['sources'] and not empty['last_scan'] and empty['windows']['days30']['total'] == 0
    assert not cache.exists(), 'Status must not create the cache'
    log = home / '.codex' / 'sessions' / 'rollout-1.jsonl'
    log.parent.mkdir(parents=True)
    stamp = datetime.now().astimezone().isoformat()

    def append(kind, **payload):
        record = dict(timestamp=stamp, type=kind, payload=payload)
        with log.open('ab') as stream:
            stream.write((json.dumps(record) + '\r\n').encode('utf-8'))

    def usage(inputs, outputs):
        counters = dict(input_tokens=inputs, output_tokens=outputs, cached_input_tokens=30)
        append('event_msg', type='token_count', info=dict(total_token_usage=counters))

    append('session_meta', id='bundle-test', model='smoke')
    usage(100, 10)
    desktop('dashboard', 110)
    usage(160, 15)
    output = run(cli, 'scan')
    assert '1 resumed' in output and home.name in output, output
    data = status()
    assert data['windows']['days30']['total'] == 175 and data['sources'][0]['state'] == 'fresh'
    row, = data['detail']['rows']
    assert (row['agent'], row['input'], row['cache_read'], row['output']) == ('codex', 130, 30, 15)
    assert 'Last 30 days  175' in run(cli, 'dashboard', '--check')
    usage(220, 20)
    desktop('tray', 240)
    assert status()['windows']['days30']['total'] == 240
    run(cli, 'doctor')
    run(cli, 'audit')
    print('Windows CLI, dashboard, tray, single instances and incremental Codex scans passed.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('bundle', type=Path, help='Bundle folder or WindowsApps alias directory')
    parser.add_argument('--package-full-name', help='Expected MSIX identity for both desktop processes')
    options = parser.parse_args()
    if os.name != 'nt':
        sys.exit('Run on Windows with external Python.')
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from tl import win32 as api
    with tempfile.TemporaryDirectory(prefix='TokenLens [測試] # ') as directory:
        check(options.bundle.resolve(strict=True), Path(directory), options.package_full_name)
