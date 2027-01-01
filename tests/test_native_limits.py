"""Synthetic native sources cannot publish overflowing SQLite report sums."""
import os
import sqlite3
from contextlib import closing
from unittest.mock import patch

from tests.helpers import TlTest
from tests.test_gemini import message, metadata
from tests.test_goose import ledger
from tests.test_pi import entry, header, usage, write
from tests.test_qwen import record
from tl import gemini, goose, pi, qwen
from tl.collector_utils import SchemaError


class TestNativeLimits(TlTest):
    def snapshot(self, agent):
        return {table: sorted(self.cache.con.execute(
            f"SELECT * FROM {table} WHERE agent=?", (agent,)).fetchall())
            for table in ("usage", "usage_hour", "usage_minute", "provider_usage")}

    def assert_report_sum(self, agent, table, column, expected):
        self.assertEqual(self.cache.con.execute(
            f"SELECT SUM({column}),TYPEOF(SUM({column})) FROM {table} WHERE agent=?",
            (agent,)).fetchone(), (expected, "integer"))

    def test_gemini_rejects_source_overflow_across_days_and_keeps_last_good_cache(self):
        maximum = 2**63 - 1
        path = self.path("gemini.jsonl")
        for field in ("canonical", "provider"):
            with self.subTest(field=field):
                def event(mid, count, day):
                    return message(mid, timestamp=f"2026-06-{day:02}T12:00:00Z",
                                   tokens={"input": count if field == "canonical" else 0,
                                           "output": 0, "total": count})
                rows = [metadata(), event("a", maximum, 1)]
                write(path, rows)
                gemini.scan(self.cache, path)
                before = self.snapshot("gemini")
                for table in ("usage", "usage_hour", "usage_minute"):
                    self.assert_report_sum("gemini", table, "total",
                                           maximum if field == "canonical" else 0)
                self.assert_report_sum("gemini", "provider_usage", "provider_total", maximum)
                write(path, [*rows, event("b", 1, 2)])
                with self.assertRaisesRegex(SchemaError, "supported range"):
                    gemini.scan(self.cache, path)
                self.assertEqual(self.snapshot("gemini"), before)

    def test_qwen_rejects_source_overflow_including_reasoning_and_provider_totals(self):
        maximum = 2**63 - 1
        path = self.path("qwen.jsonl")
        for field in ("canonical", "reasoning", "provider"):
            with self.subTest(field=field):
                def event(mid, count, day):
                    return record(mid, timestamp=f"2026-06-{day:02}T12:00:00Z",
                        usageMetadata={"promptTokenCount": count if field == "canonical" else 0,
                            "candidatesTokenCount": 0,
                            "thoughtsTokenCount": count if field == "reasoning" else 0,
                            "totalTokenCount": count if field != "reasoning" else 0})
                rows = [event("a", maximum, 1)]
                write(path, rows)
                qwen.scan(self.cache, path)
                before = self.snapshot("qwen")
                for table in ("usage", "usage_hour", "usage_minute"):
                    self.assert_report_sum("qwen", table, "total",
                                           maximum if field == "canonical" else 0)
                self.assert_report_sum("qwen", "usage", "reasoning",
                                       maximum if field == "reasoning" else 0)
                self.assert_report_sum("qwen", "provider_usage", "provider_total",
                                       maximum if field != "reasoning" else 0)
                write(path, [*rows, event("b", 1, 2)])
                with self.assertRaisesRegex(SchemaError, "supported range"):
                    qwen.scan(self.cache, path)
                self.assertEqual(self.snapshot("qwen"), before)

    def test_pi_rejects_source_overflow_across_batches_and_keeps_last_good_cache(self):
        root = self.path("pi")
        path = os.path.join(root, "session.jsonl")
        for field in ("canonical", "reasoning"):
            with self.subTest(field=field), patch("tl.pi.BATCH", 1):
                def event(index, count):
                    return entry(str(index), at=f"2026-06-{index+1:02}T12:00:00Z",
                        counters=usage(count if field == "canonical" else 0, 0, 0, 0,
                                       count if field == "reasoning" else 0))
                rows = [header("s"), *(event(index, 2**60 - 1) for index in range(8))]
                write(path, rows)
                pi.scan(self.cache, root)
                before = self.snapshot("pi")
                for table in ("usage", "usage_hour", "usage_minute"):
                    self.assert_report_sum("pi", table, "total",
                                           2**63 - 8 if field == "canonical" else 0)
                self.assert_report_sum("pi", "usage", "reasoning",
                                       2**63 - 8 if field == "reasoning" else 0)
                write(path, [*rows, event(8, 8)])
                with self.assertRaisesRegex(SchemaError, "supported range"):
                    pi.scan(self.cache, root)
                self.assertEqual(self.snapshot("pi"), before)

    def test_goose_rejects_source_overflow_across_batches_and_keeps_last_good_cache(self):
        def event(index, count):
            return (index + 1, "s", 1780315200 + index * 86400, "m",
                    count, 0, count, 0, 0, None, None, 0)
        path = ledger(self.path("goose.db"), [event(index, 2**60 - 1) for index in range(8)])
        with patch("tl.goose.BATCH", 1):
            goose.scan(self.cache, path)
            before = self.snapshot("goose")
            for table in ("usage", "usage_hour", "usage_minute"):
                self.assert_report_sum("goose", table, "total", 2**63 - 8)
            with closing(sqlite3.connect(path)) as con, con:
                con.execute("INSERT INTO usage_ledger VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", event(8, 8))
            with self.assertRaisesRegex(SchemaError, "supported range"):
                goose.scan(self.cache, path)
            self.assertEqual(self.snapshot("goose"), before)
