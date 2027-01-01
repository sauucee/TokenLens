"""Build the Windows x64 portable ZIP and per-user installer on Linux."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
import zipfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
BASE = 'https://repo.msys2.org/mingw/ucrt64/'
CROSS = 'x86_64-w64-mingw32-'
PIXBUF = 'lib/gdk-pixbuf-2.0/2.10.0'
LOADERS = {'libpixbufloader-ico.dll', 'libpixbufloader-png.dll', 'pixbufloader_svg.dll'}
SOURCES = ('__init__ cache chart cli codex collectors dashboard db discover icons panel '
           'plots report ui win32 wintray gemini qwen pi goose editors usage_import '
           'collector_utils updates').split()


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def package(cache, line):
    checksum, name = line.split()
    if not re.fullmatch(r'[a-f0-9]{64}', checksum):
        raise ValueError(f'Invalid SHA-256 pin for {name}')
    if not re.fullmatch(r'mingw-w64-ucrt-x86_64-[a-zA-Z0-9+.~_-]+\.pkg\.tar\.zst', name):
        raise ValueError(f'Unexpected package name {name!r}')
    target = cache / name
    if target.exists():
        if digest(target) != checksum:
            raise ValueError(f'Checksum mismatch for cached package {name}')
        return target
    for attempt in range(3):
        try:
            with tempfile.TemporaryDirectory(dir=cache) as temp:
                pending = Path(temp) / 'download'
                with urllib.request.urlopen(BASE + name, timeout=90) as response, pending.open('wb') as stream:
                    shutil.copyfileobj(response, stream)
                if digest(pending) != checksum:
                    raise ValueError(f'Checksum mismatch for {name}')
                pending.replace(target)
            return target
        except (urllib.error.URLError, TimeoutError):
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)


def wanted(rel):
    """Select runtime data and importable modules only. DLLs are pruned separately."""
    name = rel.name
    path = rel.as_posix()
    if rel.parent == PurePosixPath('bin'):
        return rel.suffix == '.dll'
    if path.startswith(('etc/fonts/', 'share/licenses/', 'share/libthai/',
                        'share/icons/Adwaita/symbolic/', 'share/icons/Adwaita/scalable/')):
        return True
    if path in ('share/icons/Adwaita/index.theme', 'share/icons/hicolor/index.theme'):
        return True
    if path.startswith('share/glib-2.0/schemas/'):
        return rel.suffix == '.xml' and 'Demo4' not in name
    if path.startswith('lib/girepository-1.0/'):
        return rel.suffix == '.typelib' and 'Gst' not in name
    if path.startswith(PIXBUF + '/loaders/'):
        return name in LOADERS
    if path.startswith('lib/python3.14/') and rel.suffix in ('.py', '.pyd'):
        if rel.parts[2] == 'site-packages':
            return rel.parts[3] in ('gi', 'cairo')
        if rel.parts[2] in ('Tools', 'test', 'idlelib', 'tkinter', 'curses', 'turtledemo',
                            'ensurepip', 'venv', 'pydoc_data', 'config-3.14', '__phello__'):
            return False
        return not name.startswith(('_test', 'xx', '_xx', '_ctypes_test', '_remote_debugging',
                                    '_curses', '_tkinter', '_sysconfigdata_'))
    return False


def extract(archive, runtime):
    info = []
    with tarfile.open(archive, 'r|zst') as source:
        for entry in source:
            if not entry.isfile():
                continue
            if entry.name == '.PKGINFO':
                for line in source.extractfile(entry).read().decode().splitlines():
                    key, _, value = line.partition(' = ')
                    if key in ('pkgbase', 'pkgver', 'url', 'license'):
                        info.append(value)
                continue
            if not entry.name.startswith('ucrt64/'):
                continue
            rel = PurePosixPath(entry.name).relative_to('ucrt64')
            if '..' in rel.parts or '\\' in entry.name or not wanted(rel):
                continue
            dest = runtime / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open('xb') as stream:
                shutil.copyfileobj(source.extractfile(entry), stream)
    return archive.name + '\n    ' + ' | '.join(info)


def trim_dlls(runtime):
    """Keep the recursive PE import tree, including dynamically loaded GTK libraries."""
    binaries = runtime / 'bin'
    dlls = {file.name.lower(): file for file in binaries.glob('*.dll')}
    queue = [binaries / name for name in ('libpython3.14.dll', 'libadwaita-1-0.dll',
                                         'libpangocairo-1.0-0.dll', 'libcairo-gobject-2.dll')]
    queue.extend((runtime / 'lib').rglob('*.pyd'))
    queue.extend(runtime / PIXBUF / 'loaders' / name for name in LOADERS)
    seen = set()
    while queue:
        path = queue.pop()
        if path in seen:
            continue
        seen.add(path)
        pe = subprocess.check_output([CROSS + 'objdump', '-p', path], text=True,
                                     env=dict(os.environ, LC_ALL='C'))
        for name in re.findall(r'DLL Name: (\S+)', pe):
            if name.lower() in dlls:
                queue.append(dlls[name.lower()])
            elif name.lower().startswith(('lib', 'python')):
                raise RuntimeError(f'{path.name} requires missing {name}')
    for path in set(dlls.values()) - seen:
        path.unlink()


def stage(app, packages, version):
    runtime = app / 'runtime'
    notices = ['TokenLens uses the following unmodified MSYS2 UCRT64 components.',
               'See runtime/share/licenses for bundled license texts.',
               'Package files and checksums are listed in packages.sha256.',
               'Binary packages are available from ' + BASE,
               'Build recipes and source locations are available from',
               'https://github.com/msys2/MINGW-packages', '']
    notices.extend(extract(path, runtime) for path in packages)
    shutil.copyfile(ROOT / 'LICENSE', app / 'LICENSE.txt')
    (app / 'THIRD-PARTY.txt').write_text('\n'.join(notices) + '\n', encoding='utf-8')
    trim_dlls(runtime)
    schemas = runtime / 'share/glib-2.0/schemas'
    subprocess.run(['glib-compile-schemas', '--strict', schemas], check=True)
    shutil.copyfile(HERE / 'loaders.cache', runtime / PIXBUF / 'loaders.cache')
    icon = runtime / 'share/icons/hicolor/scalable/apps/tokenlens.svg'
    icon.parent.mkdir(parents=True)
    shutil.copyfile(ROOT / 'tl/tokenlens.svg', icon)
    (app / 'tl').mkdir()
    for name in [f'{module}.py' for module in SOURCES] + ['style.css', 'tokenlens.svg']:
        shutil.copyfile(ROOT / 'tl' / name, app / 'tl' / name)
    for name in ('TokenLens.ico', 'start.py', 'packages.sha256', 'Quickstart.txt'):
        shutil.copyfile(HERE / name, app / name)
    resource = app.parent / 'launcher.o'
    template = (HERE / 'launcher.manifest.in').read_text(encoding='utf-8')
    (app.parent / 'launcher.manifest').write_text(template.replace('@VERSION@', version), encoding='utf-8')
    subprocess.run([CROSS + 'windres', '-DVERSION_TUPLE=' + version.replace('.', ',') + ',0',
                    '-DVERSION_STRING=' + version, '-I', HERE, HERE / 'launcher.rc', '-O', 'coff', '-o', resource],
                   cwd=app.parent, check=True)
    for name, flags in [('TokenLens', ['-mwindows', '-DDESKTOP']), ('tokenlens-cli', ['-mconsole'])]:
        subprocess.run([CROSS + 'gcc', '-municode', '-Os', '-s', '-static', '-Wall', '-Wextra',
                        '-Werror', '-Wl,--no-insert-timestamp', *flags, 'launcher.c', resource,
                        '-o', app / (name + '.exe')], cwd=HERE, check=True)


def manifest(app):
    """Never recursively remove an install directory that may contain user files."""
    paths = sorted(app.rglob('*'))
    for group, command in ((paths, 'Delete'), (reversed(paths), 'RMDir')):
        for item in group:
            if item.is_dir() != (command == 'RMDir'):
                continue
            name = str(item.relative_to(app)).replace('/', '\\').replace('$', '$$')
            if any(c in name for c in '\n\r"*?'):
                raise ValueError(f'Invalid Windows path {name!r}')
            yield f'{command} "$INSTDIR\\{name}"\n'


def build(output, cache):
    version, = re.findall(r'__version__ = "(\d+\.\d+\.\d+)"', (ROOT / 'tl/__init__.py').read_text())
    stem = f'TokenLens-{version}-windows-x64'
    output.mkdir(parents=True, exist_ok=True)
    cache.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=5) as pool:
        packages = list(pool.map(lambda row: package(cache, row),
                                 (HERE / 'packages.sha256').read_text().splitlines()))
    print(f'Verified {len(packages)} runtime packages.', flush=True)
    with tempfile.TemporaryDirectory(dir=output) as temp:
        work = Path(temp)
        app = work / 'TokenLens'
        stage(app, packages, version)
        archive = work / (stem + '.zip')
        setup = work / (stem + '-setup.exe')
        with zipfile.ZipFile(archive, 'w', compression=zipfile.ZIP_DEFLATED) as bundle:
            for path in sorted(app.rglob('*')):
                if path.is_file():
                    bundle.writestr(path.relative_to(work).as_posix(), path.read_bytes())
        listing = work / 'uninstall.nsh'
        listing.write_text(''.join(manifest(app)), encoding='utf-8')
        subprocess.run(['makensis', '-WX', '-V3', f'-DVERSION={version}', f'-DAPPDIR={app}',
                        f'-DOUTFILE={setup}', f'-DMANIFEST={listing}', HERE / 'setup.nsi'], check=True)
        checksums = work / 'SHA256SUMS'
        checksums.write_text(''.join(f'{digest(p)}  {p.name}\n' for p in (archive, setup)), encoding='ascii')
        for path in (archive, setup, checksums):
            print(path.name, path.stat().st_size, 'bytes')
            path.replace(output / path.name)


if __name__ == '__main__':
    if sys.version_info < (3, 14):
        sys.exit('Building the Windows runtime needs Python 3.14+ with zstd support.')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--packages', type=Path, default=ROOT / '.cache/windows-packages')
    parser.add_argument('--output', type=Path, default=ROOT / 'dist')
    options = parser.parse_args()
    build(options.output.resolve(), options.packages.resolve())
