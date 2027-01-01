"""Synthetic editor accounting fixtures, with pinned upstream contracts.

Continue 0.2.0: continuedev/continue@5522c6f44ca0ac3528b37244818fbfa39b5af470
core/data/log.ts; packages/config-yaml/src/schemas/data/tokensGenerated/v0.2.0.ts.
Cline 4.1.30: cline/cline@9989d14323e87ca176c90916100e9437751b9129
apps/vscode/src/shared/{getApiMetrics,combineApiRequests}.ts and
apps/vscode/src/sdk/message-translator.ts.
Roo 3.53.0: RooCodeInc/Roo-Code@b867ec9145750d0ae1ff7f02d35406e9bf2a0b16
packages/core/src/message-utils/{consolidateTokenUsage,consolidateApiRequests}.ts.
These are constructed usage records, never real conversation content.
"""
import importlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from tests.helpers import TlTest
from tl.collectors import SchemaError, minute_of

STAMP = int(datetime(2026, 12, 20, 12, tzinfo=timezone.utc).timestamp() * 1000)


class TestEditors(TlTest):
    def collector(self):
        self.assertIsNotNone(importlib.util.find_spec("tl.editors"),
                             "editor usage collectors are not implemented")
        return importlib.import_module("tl.editors")

    def write(self, value, name="task-a/ui_messages.json", jsonl=False):
        path = str(Path(self.path(name)))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as stream:
            if jsonl:
                stream.write("\n".join(json.dumps(row) for row in value) + "\n")
            else:
                json.dump(value, stream)
        return path

    def test_continue_events_are_deltas_and_do_not_use_profile_as_session(self):
        # Summing these two equal events is correct; payload dedup would lose one.
        row = {"timestamp": "2026-12-20T12:00:00Z", "schema": "0.2.0",
               "eventName": "tokensGenerated", "model": "model-a",
               "provider": "provider-a", "userId": "private-user",
               "userAgent": "continue/test", "selectedProfileId": "profile-a",
               "promptTokens": 10, "generatedTokens": 3}
        path = self.write([row, row], "dev_data/0.2.0/tokensGenerated.jsonl", True)
        collector = self.collector()
        stats = collector.scan(self.cache, "continue", path)
        collector.scan(self.cache, "continue", path)
        self.assertEqual(self.usage("continue"), [("(unknown)", "model-a",
                          minute_of(STAMP, ms=True)[:10], 20, 6, 0, 0, 0, 26, 2)])
        self.assertEqual(stats.rows, 2)
        self.assertEqual(self.cache.minute_total(minute_of(STAMP, ms=True),
                                                minute_of(STAMP, ms=True)), 26)
        ok, _, counts = collector.check("continue", path)
        self.assertTrue(ok)
        self.assertEqual(counts["usage_events"], 2)

    def message(self, say="api_req_started", ts=STAMP, model=None, **usage):
        row = {"type": "say", "say": say, "ts": ts, "text": json.dumps(usage)}
        if model:
            row["modelInfo"] = {"modelId": model, "providerId": "test", "mode": "act"}
        return row

    def test_cline_finish_overrides_start_without_counting_twice(self):
        path = self.write([
            self.message(tokensIn=999, model="model-a"),
            self.message("api_req_finished", STAMP + 90000, tokensIn=10,
                         tokensOut=4, cacheReads=5, cacheWrites=2),
        ])
        stats = self.collector().scan(self.cache, "cline", path)
        self.assertEqual(self.usage("cline"), [("task-a", "model-a",
            minute_of(STAMP, ms=True)[:10], 10, 4, 5, 2, 0, 21, 1)])
        self.assertEqual(stats.rows, 1)
        self.assertEqual(self.cache.minute_total(minute_of(STAMP, ms=True),
                                                minute_of(STAMP, ms=True)), 21)

    def test_cline_deleted_and_subagent_usage_are_additive_not_status_snapshots(self):
        subagent = self.message("subagent_usage", STAMP + 1, tokensIn=4,
                               tokensOut=8, cacheWrites=2, cacheReads=1)
        subagent["seq"] = 2
        stale = {**subagent, "seq": 1, "text": json.dumps({"tokensIn": 1000})}
        path = self.write([
            self.message(tokensIn=10, tokensOut=20, cacheWrites=3, cacheReads=1),
            subagent, stale,
            self.message("subagent", STAMP + 2, tokensIn=4, tokensOut=8),
            self.message("deleted_api_reqs", STAMP + 3, tokensIn=6,
                         tokensOut=9, cacheWrites=1, cacheReads=0),
        ])
        collector = self.collector()
        stats = collector.scan(self.cache, "cline", path)
        collector.scan(self.cache, "cline", path)
        self.assertEqual(self.usage("cline"), [
            ("task-a", "(unknown)", "(unknown)", 6, 9, 0, 1, 0, 16, 1),
            ("task-a", "(unknown)", minute_of(STAMP, ms=True)[:10],
             14, 28, 2, 5, 0, 49, 2)])
        self.assertEqual(stats.rows, 3)
        self.assertIn("timing", stats.notes)
        self.assertEqual(self.cache.minute_total(minute_of(STAMP, ms=True),
                                                minute_of(STAMP, ms=True)), 49)

    def test_roo_ignores_condensation_context_estimates(self):
        path = self.write([self.message(tokensIn=100, tokensOut=20),
                           {"type": "say", "say": "condense_context",
                            "ts": STAMP + 1, "contextCondense":
                            {"prevContextTokens": 9000, "newContextTokens": 2000}}])
        stats = self.collector().scan(self.cache, "roo", path)
        self.assertEqual(self.usage("roo"), [("task-a", "(unknown)",
            minute_of(STAMP, ms=True)[:10], 100, 20, 0, 0, 0, 120, 1)])
        self.assertEqual(stats.rows, 1)

    def test_roo_ambiguous_cached_history_preserves_last_successful_scan(self):
        path = self.write([self.message(tokensIn=10, tokensOut=2)])
        collector = self.collector()
        collector.scan(self.cache, "roo", path)
        # Roo 3.29 and 3.30 persist this same shape with different input semantics.
        self.write([self.message(tokensIn=100, tokensOut=20,
                                 cacheReads=40, cacheWrites=10, apiProtocol="anthropic")])
        with self.assertRaisesRegex(SchemaError, "cache.*ambiguous"):
            collector.scan(self.cache, "roo", path)
        self.assertEqual(self.usage("roo")[0][8], 12)
        self.assertFalse(collector.check("roo", path)[0])

    def test_roo_legacy_pairing_uses_most_recent_unmatched_start(self):
        path = self.write([
            self.message(ts=STAMP, tokensIn=10),
            self.message(ts=STAMP + 60000, tokensIn=20),
            self.message("api_req_finished", STAMP + 60001, tokensOut=2),
            self.message("api_req_finished", STAMP + 60002, tokensOut=1),
            self.message("api_req_finished", STAMP + 60003, tokensIn=1000),
        ])
        self.collector().scan(self.cache, "roo", path)
        self.assertEqual(self.usage("roo")[0][3:], (30, 3, 0, 0, 0, 33, 2))
        minute = minute_of(STAMP, ms=True)
        self.assertEqual(self.cache.minute_total(minute, minute), 11)

    def test_corrupt_array_preserves_last_successful_scan(self):
        path = self.write([self.message(tokensIn=10, tokensOut=2)])
        collector = self.collector()
        collector.scan(self.cache, "cline", path)
        with open(path, "w") as stream:
            stream.write("[{\"type\":\"say\"")
        with self.assertRaises(SchemaError):
            collector.scan(self.cache, "cline", path)
        self.assertEqual(self.usage("cline")[0][8], 12)
        self.assertFalse(collector.check("cline", path)[0])
        self.write([self.message(tokensIn=20, tokensOut=2)])
        collector.scan(self.cache, "cline", path)
        self.assertEqual(self.usage("cline")[0][8], 22)

    def test_continue_untimed_legacy_events_do_not_acquire_file_time(self):
        path = self.write([{ "model": "m", "provider": "p",
                             "promptTokens": 10, "generatedTokens": 2}],
                          "dev_data/0.1.0/tokensGenerated.jsonl", True)
        collector = self.collector()
        self.assertFalse(collector.check("continue", path)[0])
        with self.assertRaises(SchemaError):
            collector.scan(self.cache, "continue", path)
        self.assertEqual(self.usage("continue"), [])

    def test_continue_unknown_schema_and_missing_counters_are_not_guessed(self):
        row = {"timestamp": "2026-12-20T12:00:00Z", "schema": "0.2.0",
               "eventName": "tokensGenerated", "promptTokens": 10, "generatedTokens": 2}
        collector = self.collector()
        for invalid in ({**row, "schema": "9.0.0"},
                        {key: value for key, value in row.items() if key != "generatedTokens"}):
            with self.subTest(invalid=invalid):
                path = self.write([invalid], "tokensGenerated.jsonl", True)
                with self.assertRaises(SchemaError):
                    collector.scan(self.cache, "continue", path)

    def test_malformed_usage_payload_preserves_last_successful_scan(self):
        collector = self.collector()
        for agent in ("cline", "roo"):
            with self.subTest(agent=agent):
                path = self.write([self.message(tokensIn=10, tokensOut=2)])
                collector.scan(self.cache, agent, path)
                self.write([{**self.message(), "text": "{\"tokensIn\":"}])
                with self.assertRaises(SchemaError):
                    collector.scan(self.cache, agent, path)
                self.assertEqual(self.usage(agent)[0][8], 12)

    def test_cline_malformed_start_does_not_acquire_finish_usage(self):
        path = self.write([
            {**self.message(), "text": "{\"tokensIn\":"},
            self.message("api_req_finished", STAMP + 1, tokensIn=1000),
            self.message(ts=STAMP + 2, tokensIn=10, tokensOut=1),
        ])
        stats = self.collector().scan(self.cache, "cline", path)
        self.assertEqual(self.usage("cline")[0][8], 11)
        self.assertEqual(stats.anomalies.get("invalid_usage_json"), 1)

    def test_continue_partial_tail_retains_complete_records_then_recovers(self):
        row = {"timestamp": "2026-12-20T12:00:00Z", "eventName": "tokensGenerated",
               "schema": "0.2.0", "model": "m", "promptTokens": 10, "generatedTokens": 2}
        path = self.write([row], "tokensGenerated.jsonl", True)
        with open(path, "a") as stream:
            stream.write("{\"timestamp\":")
        collector = self.collector()
        stats = collector.scan(self.cache, "continue", path)
        self.assertEqual(self.usage("continue")[0][8], 12)
        self.assertEqual(stats.anomalies.get("invalid_json"), 1)
        self.write([row, row], "tokensGenerated.jsonl", True)
        collector.scan(self.cache, "continue", path)
        self.assertEqual(self.usage("continue")[0][8], 24)

    def test_missing_timestamps_are_unknown_and_invalid_counters_are_skipped(self):
        missing_time = self.message(tokensIn=7, tokensOut=2)
        del missing_time["ts"]
        path = self.write([missing_time, self.message(ts=STAMP + 1, tokensIn=True),
                           self.message(ts=STAMP + 2, tokensIn=-1),
                           self.message(ts=STAMP + 3, tokensIn=float("nan")),
                           self.message(ts=STAMP + 4, tokensIn=10 ** 400),
                           self.message(ts=STAMP + 5, tokensIn=float("inf")),
                           self.message(ts=STAMP + 6, tokensIn=1.25)])
        stats = self.collector().scan(self.cache, "cline", path)
        self.assertEqual(self.usage("cline"), [("task-a", "(unknown)",
                                             "(unknown)", 7, 2, 0, 0, 0, 9, 1)])
        self.assertEqual(sum(stats.anomalies.values()), 7)
        self.assertEqual(self.cache.con.execute("SELECT COUNT(*) FROM usage_minute").fetchone()[0], 0)

    def test_aggregate_integer_overflow_preserves_last_successful_scan(self):
        path = self.write([self.message(tokensIn=10, tokensOut=2)])
        collector = self.collector()
        collector.scan(self.cache, "cline", path)
        self.write([self.message(tokensIn=2 ** 62),
                    self.message(ts=STAMP + 1, tokensIn=2 ** 62)])
        with self.assertRaisesRegex(SchemaError, "integer range"):
            collector.scan(self.cache, "cline", path)
        self.assertEqual(self.usage("cline")[0][8], 12)
        self.assertFalse(collector.check("cline", path)[0])

    def test_cross_day_overflow_rejects_source_and_preserves_last_successful_scan(self):
        collector = self.collector()
        tables = ("usage", "usage_hour", "usage_minute", "activity")
        for agent in ("continue", "cline", "roo"):
            with self.subTest(agent=agent):
                jsonl = agent == "continue"
                name = agent + ("/tokensGenerated.jsonl" if jsonl else "/task-a/ui_messages.json")
                if jsonl:
                    original = [{"timestamp": "2026-12-20T12:00:00Z", "schema": "0.2.0",
                                 "eventName": "tokensGenerated", "model": "m",
                                 "promptTokens": 10, "generatedTokens": 2}]
                    overflowing = [{**original[0], "timestamp": stamp,
                                    "promptTokens": 2 ** 62, "generatedTokens": 0}
                                   for stamp in ("2026-12-20T12:00:00Z", "2026-12-21T12:00:00Z")]
                else:
                    original = [self.message(tokensIn=10, tokensOut=2)]
                    overflowing = [self.message(ts=STAMP + days * 86400000,
                                                tokensIn=2 ** 62) for days in (0, 1)]
                path = self.write(original, name, jsonl)
                collector.scan(self.cache, agent, path)
                before = {table: self.cache.con.execute(
                    "SELECT * FROM " + table).fetchall() for table in tables}
                self.write(overflowing, name, jsonl)

                with self.assertRaisesRegex(SchemaError, "integer range"):
                    collector.scan(self.cache, agent, path)

                self.assertEqual({table: self.cache.con.execute(
                    "SELECT * FROM " + table).fetchall() for table in tables}, before)
                self.assertFalse(collector.check(agent, path)[0])

    def test_editor_discovery_covers_profiles_platforms_and_isolates_overrides(self):
        home = self.path("home[private]")
        relative = [
            ".continue/dev_data/0.2.0/tokensGenerated.jsonl",
            ".config/Code/User/globalStorage/saoudrizwan.claude-dev/tasks/a/ui_messages.json",
            ".config/Cursor/User/profiles/p/globalStorage/rooveterinaryinc.roo-cline/tasks/b/ui_messages.json",
            "Library/Application Support/Code/User/globalStorage/saoudrizwan.claude-dev/tasks/c/ui_messages.json",
            "AppData/Roaming/Code/User/globalStorage/rooveterinaryinc.roo-cline/tasks/d/ui_messages.json",
            ".vscode-server/data/User/globalStorage/saoudrizwan.claude-dev/tasks/e/ui_messages.json",
        ]
        paths = []
        for name in relative:
            path = str(Path(home, name))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as stream:
                stream.write("[]")
            paths.append(path)
        collector = self.collector()
        self.assertTrue(hasattr(collector, "discover"), "editor discovery is not implemented")
        with patch.dict(os.environ, CONTINUE_GLOBAL_DIR="/ignored", APPDATA="/ignored",
                        XDG_CONFIG_HOME="/ignored", TOKENLENS_CLINE_DIR="/ignored",
                        TOKENLENS_ROO_DIR="/ignored", TOKENLENS_HOME=""):
            found = collector.discover(home)
            self.assertEqual(set(path for _, path in found), set(paths))
            self.assertEqual(collector.missing(home), [])
            os.environ["TOKENLENS_HOME"] = home
            self.assertEqual(collector.discover(), found)

    def test_custom_storage_and_continue_global_overrides(self):
        cline = self.write([], "custom-cline/tasks/a/ui_messages.json")
        roo = self.write([], "custom-roo/b/ui_messages.json")
        cont = self.write([], "custom-continue/dev_data/0.2.0/tokensGenerated.jsonl", True)
        collector = self.collector()
        self.assertTrue(hasattr(collector, "discover"), "editor discovery is not implemented")
        with patch.dict(os.environ, TOKENLENS_HOME="",
                        TOKENLENS_CLINE_DIR=self.path("custom-cline"),
                        TOKENLENS_ROO_DIR=self.path("custom-roo"),
                        CONTINUE_GLOBAL_DIR=self.path("custom-continue")):
            self.assertEqual(set(collector.discover()),
                             {("cline", cline), ("roo", roo), ("continue", cont)})
