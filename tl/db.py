"""Read-only access to agent databases, plus our own writable cache.

Agent DBs are opened with mode=ro and a short busy timeout so the live
Hermes gateway (WAL) is never blocked or disturbed.
"""
import os
import hashlib
import stat
import sqlite3
import sys

BUSY_TIMEOUT_MS = 2000


def readonly_uri(path):
    """Escape literal %, ? and # without treating a UNC host as URI authority."""
    from urllib.parse import quote_from_bytes
    path = os.path.abspath(path)
    if sys.platform == 'win32':
        # SQLite expects /C:/... or //host/share/... after the empty authority.
        path = os.fsdecode(path).replace('\\', '/')
        if not path.startswith('/'):
            path = '/' + path
        return 'file://' + quote_from_bytes(path.encode('utf-8'), safe='/:') + '?mode=ro'
    return 'file:' + quote_from_bytes(os.fsencode(path)) + '?mode=ro'


def ro_open(path):
    """Open an agent DB read-only with a short busy timeout (WAL-safe)."""
    con = sqlite3.connect(readonly_uri(path), uri=True,
                          timeout=BUSY_TIMEOUT_MS / 1000.0)
    con.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    return con


def file_state(path):
    """A committed SQLite write may only touch the write-ahead log."""
    st = os.stat(path)
    try:
        wal = os.stat(os.fspath(path) + '-wal')
    except FileNotFoundError:
        return st.st_mtime, st.st_size
    return max(st.st_mtime, wal.st_mtime), st.st_size + wal.st_size


def directory_state(path):
    """Fingerprint the recursive JSONL inventory, including file removals."""
    if not stat.S_ISDIR(os.stat(path).st_mode):
        raise NotADirectoryError(path)
    digest = hashlib.sha256()
    size = 0
    def failed(error):
        raise error
    for directory, dirs, files in os.walk(path, onerror=failed):
        dirs[:] = sorted(d for d in dirs if not d.startswith('.') and
                         not os.path.islink(os.path.join(directory, d)))
        for name in sorted(files):
            if (name.startswith('.') or not name.endswith('.jsonl') or
                    os.path.islink(os.path.join(directory, name))):
                continue
            full = os.path.join(directory, name)
            st = os.stat(full)
            if not stat.S_ISREG(st.st_mode):
                continue
            entry = (os.path.relpath(full, path), st.st_mtime_ns, st.st_size)
            digest.update(repr(entry).encode('utf-8', errors='surrogatepass'))
            size += st.st_size
    # 52 bits round-trip exactly through the source registry's REAL column.
    return int(digest.hexdigest()[:13], 16), size
