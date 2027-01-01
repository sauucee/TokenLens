"""Goose ledger fixtures pinned to 9bbd8136fd893031fddde06e3b11a19f8c8e0c77.

Schema and insert: crates/goose/src/session/session_manager.rs (schema 18).
Counters: crates/oi-kit-provider-types/src/conversation/token_usage.rs.
Paths: crates/goose/src/config/paths.rs and pinned etcetera 0.11.0.
The tests catch adding session aggregates, treating gross input as net,
reading timestamps as milliseconds, and replacing cache on source failures.
"""
import importlib
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from tests.helpers import TlTest
from tl.collectors import SchemaError


def ledger(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with closing(sqlite3.connect(path)) as con, con:
        con.execute("""CREATE TABLE usage_ledger(
            id INTEGER PRIMARY KEY, session_id TEXT NOT NULL,
            created_timestamp INTEGER NOT NULL, model TEXT, input_tokens INTEGER,
            output_tokens INTEGER, total_tokens INTEGER, cache_read_tokens INTEGER,
            cache_write_tokens INTEGER, cost REAL, cost_source TEXT, is_compaction INTEGER)""")
        con.executemany("INSERT INTO usage_ledger VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", rows)
        # Aggregates duplicate spend and must never be read or added.
        con.execute("CREATE TABLE sessions(id TEXT, accumulated_total_tokens INTEGER)")
        con.execute("INSERT INTO sessions VALUES('s',999999)")
    return path


class TestGoose(TlTest):
    def setUp(self):
        super().setUp()
        try:
            self.goose = importlib.import_module("tl.goose")
        except ModuleNotFoundError:
            self.goose = None
        self.assertIsNotNone(self.goose, "Goose collector is not implemented")
        self.ts = int(time.mktime(time.strptime("2026-06-01 23:59:00", "%Y-%m-%d %H:%M:%S")))

    def test_ledger_input_is_gross_of_both_cache_subsets_and_includes_compaction(self):
        path = ledger(self.path("goose.db"), [
            (1, "s", self.ts, "model", 100, 20, 120, 30, 10, 0.1, "estimated", 0),
            (2, "s", self.ts, "model", 50, 5, 55, 20, 5, 0.1, "estimated", 1)])
        before = Path(path).read_bytes()
        stats = self.goose.scan(self.cache, path)
        self.assertEqual(stats.rows, 2)
        self.assertEqual(stats.anomalies, {})
        self.assertEqual(self.usage("goose"),
            [("s", "model", "2026-06-01", 85, 25, 50, 15, 0, 175, 2)])
        self.assertEqual(self.cache.con.execute(
            "SELECT minute,total,events FROM usage_minute WHERE agent='goose'").fetchall(),
            [("2026-06-01T23:59", 175, 2)])
        self.assertEqual(self.goose.check_schema(path)[2]["ledger_rows"], 2)
        self.goose.scan(self.cache, path)
        self.assertEqual(self.usage("goose")[0][8:], (175, 2))
        self.assertEqual(Path(path).read_bytes(), before)

    def test_rescan_handles_deletion_and_local_midnight(self):
        path = ledger(self.path("goose.db"), [
            (1, "s", self.ts, "m", 10, 2, 12, 0, 0, None, None, 0),
            (2, "s", self.ts+120, "m", 20, 3, 23, 0, 0, None, None, 0)])
        self.goose.scan(self.cache, path)
        self.assertEqual([(r[2], r[8]) for r in self.usage("goose")],
                         [("2026-06-01", 12), ("2026-06-02", 23)])
        with closing(sqlite3.connect(path)) as con, con:
            con.execute("DELETE FROM usage_ledger WHERE id=1")
        self.goose.scan(self.cache, path)
        self.assertEqual(self.usage("goose"),
                         [("s", "m", "2026-06-02", 20, 3, 0, 0, 0, 23, 1)])

    def test_old_schema_and_read_failure_preserve_existing_usage(self):
        path = ledger(self.path("goose.db"), [
            (1, "s", self.ts, "m", 10, 2, 12, 0, 0, None, None, 0)])
        self.goose.scan(self.cache, path)
        previous = self.usage("goose")
        with closing(sqlite3.connect(path)) as con, con:
            con.execute("DROP TABLE usage_ledger")
        self.assertFalse(self.goose.check_schema(path)[0])
        with self.assertRaises(SchemaError):
            self.goose.scan(self.cache, path)
        self.assertEqual(self.usage("goose"), previous)
        os.unlink(path)
        with self.assertRaises((OSError, sqlite3.Error)):
            self.goose.scan(self.cache, path)
        self.assertEqual(self.usage("goose"), previous)
        self.assertFalse(os.path.exists(path))

    def test_invalid_counters_are_diagnosed_without_inventing_usage(self):
        path = ledger(self.path("goose.db"), [
            (1, "s", self.ts, None, 5, -2, 3, 8, 1, None, None, 0),
            (2, "s", self.ts, "m", "invalid", 9, 9, 0, 0, None, None, 0),
            (3, "s", "invalid", "m", 10, 1, 11, 0, 0, None, None, 0)])
        stats = self.goose.scan(self.cache, path)
        self.assertEqual(stats.anomalies.get("negative_counters"), 1)
        self.assertEqual(stats.anomalies.get("net_input_negative"), 1)
        self.assertEqual(stats.anomalies.get("invalid_counters"), 1)
        self.assertEqual(stats.anomalies.get("invalid_timestamp"), 1)
        self.assertEqual(self.usage("goose"),
                         [("s", "(unknown)", "2026-06-01", 0, 0, 8, 1, 0, 9, 1)])

    @patch("tl.goose.sys.platform", "linux")
    def test_discovery_uses_source_override_and_ignores_it_for_isolated_home(self):
        isolated = str(Path(self.path("home/.local/share/goose/sessions/sessions.db")))
        custom = str(Path(self.path("goose-root/data/sessions/sessions.db")))
        for path in (isolated, custom):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            open(path, "w").close()
        with patch.dict(os.environ, {"GOOSE_PATH_ROOT": self.path("goose-root"),
                                     "TOKENLENS_HOME": ""}):
            self.assertEqual(self.goose.discover(), [custom])
            self.assertEqual(self.goose.discover(self.path("home")), [isolated])
        with patch.dict(os.environ, {"GOOSE_PATH_ROOT": self.path("goose-root"),
                                     "TOKENLENS_HOME": self.path("home")}):
            self.assertEqual(self.goose.discover(), [isolated])
        self.assertEqual(self.goose.missing(self.path("absent"))[0][:2],
            ("goose", str(Path(self.path("absent/.local/share/goose/sessions/sessions.db")))))

    def test_platform_data_paths_and_xdg_precedence(self):
        xdg = str(Path(self.path("xdg/goose/sessions/sessions.db")))
        win = str(Path(self.path("roaming/Block/goose/data/sessions/sessions.db")))
        for path in (xdg, win):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            open(path, "w").close()
        with patch.dict(os.environ, {"GOOSE_PATH_ROOT": "relative-is-ignored",
                                     "XDG_DATA_HOME": self.path("xdg"),
                                     "APPDATA": self.path("roaming"), "TOKENLENS_HOME": ""}):
            with patch("tl.goose.sys.platform", "darwin"):
                self.assertEqual(self.goose.discover(), [xdg])
            with patch("tl.goose.sys.platform", "win32"):
                self.assertEqual(self.goose.discover(), [win])

    def test_late_failure_rolls_back_already_published_batches(self):
        path = ledger(self.path("goose.db"), [
            (1, "s", self.ts, "m", 10, 2, 12, 0, 0, None, None, 0)])
        self.goose.scan(self.cache, path)
        previous = self.usage("goose")
        with closing(sqlite3.connect(path)) as con, con:
            con.execute("UPDATE usage_ledger SET input_tokens=20,total_tokens=22")
            con.execute("INSERT INTO usage_ledger VALUES(2,'s',?,'m',20,2,22,0,0,NULL,NULL,0)",
                        (self.ts,))
        def fail(_):
            raise OSError("source unavailable")
        with patch("tl.goose.BATCH", 1), patch("tl.goose.PROGRESS_EVERY", 2):
            with self.assertRaises(OSError):
                self.goose.scan(self.cache, path, fail)
        self.assertEqual(self.usage("goose"), previous)
        for table in ("usage_hour", "usage_minute"):
            self.assertEqual(self.cache.con.execute(
                f"SELECT total,events FROM {table} WHERE agent='goose'").fetchall(), [(12, 1)])
