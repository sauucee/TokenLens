"""Pi JSONL fixtures derived from pi-mono 1b2b86ba26ee0624c9538c14824562798e45b07b.

Source contracts: coding-agent/src/core/session-manager.ts (v3 entries and
forkFrom); ai/src/types.ts Usage; ai/src/api/anthropic-messages.ts accounting.
Changing counters to add reasoning/cacheWrite1h, using active-branch-only usage,
or deduplicating unrelated short IDs would break these hand-checked results.
"""
import importlib
import json
import os
from pathlib import Path
from unittest.mock import patch

from tests.helpers import TlTest
from tl.collectors import SchemaError


def usage(i=10, o=5, cr=20, cw=3, r=2):
    return {"input": i, "output": o, "cacheRead": cr, "cacheWrite": cw,
            "cacheWrite1h": cw, "reasoning": r, "totalTokens": i+o+cr+cw,
            "cost": {"input": 0, "output": 0, "cacheRead": 0,
                     "cacheWrite": 0, "total": 0}}


def header(sid, parent=None):
    value = {"type": "session", "version": 3, "id": sid,
             "timestamp": "2026-06-01T00:00:00.000Z", "cwd": "/project"}
    if parent:
        value["parentSession"] = parent
    return value


def entry(eid="a1b2c3d4", kind="message", at="2026-06-01T12:34:00.000Z",
          model="model-a", counters=None):
    row = {"type": kind, "id": eid, "parentId": None, "timestamp": at}
    if kind == "message":
        row["message"] = {"role": "assistant", "content": [],
                          "api": "anthropic-messages", "provider": "anthropic",
                          "model": model, "usage": counters or usage(),
                          "stopReason": "stop", "timestamp": 1780317240000}
    else:
        row["usage"] = counters or usage()
        if kind == "usage":
            row.update(kind="cache_warm", provider="anthropic", model=model)
        elif kind == "compaction":
            row.update(summary="unused", firstKeptEntryId="first", tokensBefore=200)
        elif kind == "branch_summary":
            row.update(summary="unused", fromId="old-branch")
    return row


def write(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(row)+"\n")
    return path


class TestPi(TlTest):
    def setUp(self):
        super().setUp()
        try:
            self.pi = importlib.import_module("tl.pi")
        except ModuleNotFoundError:
            self.pi = None
        self.assertIsNotNone(self.pi, "Pi collector is not implemented")
        self.root = self.path("sessions")

    def test_counts_messages_compaction_branch_and_auxiliary_usage(self):
        # Every event is 38 tokens; reasoning and one-hour cache writes are subsets.
        path = write(os.path.join(self.root, "--cwd--", "s.jsonl"), [
            header("session-a"),
            {"type": "model_change", "id": "model", "parentId": None,
             "timestamp": "2026-06-01T12:00:00Z",
             "provider": "anthropic", "modelId": "model-a"},
            entry(), entry("compact", "compaction"),
            entry("branch", "branch_summary"), entry("warm", "usage"),
        ])
        original = Path(path).read_bytes()
        stats = self.pi.scan(self.cache, self.root)
        self.assertEqual(stats.rows, 4)
        self.assertEqual(stats.anomalies, {})
        rows = self.usage("pi")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][:2], ("session-a", "model-a"))
        self.assertEqual(rows[0][3:], (40, 20, 80, 12, 8, 152, 4))
        self.assertEqual(self.cache.con.execute(
            "SELECT total,events FROM usage_minute WHERE agent='pi'").fetchall(), [(152, 4)])
        self.pi.scan(self.cache, self.root)
        self.assertEqual(self.usage("pi"), rows)
        self.assertEqual(Path(path).read_bytes(), original)

    def test_forks_deduplicate_inherited_history_across_cwd_directories(self):
        original = os.path.join(self.root, "z-cwd", "original.jsonl")
        copied = entry()
        write(original, [header("original"), copied])
        write(os.path.join(self.root, "a-cwd", "fork.jsonl"), [
            header("fork", original), copied, entry("new-call")])
        # Short entry IDs are unique only within each session, not globally.
        write(os.path.join(self.root, "other", "unrelated.jsonl"), [
            header("unrelated"), copied])
        self.pi.scan(self.cache, self.root)
        self.assertEqual([(r[0], r[8], r[9]) for r in self.usage("pi")],
                         [("fork", 38, 1), ("original", 38, 1), ("unrelated", 38, 1)])

    def test_branched_session_deduplicates_usage_reparented_around_labels(self):
        # createBranchedSession removes label tree entries and re-chains the
        # retained path. Neither copied assistant nor compaction is a new call.
        original = os.path.join(self.root, "original.jsonl")
        user = {"type": "message", "id": "user", "parentId": None,
                "timestamp": "2026-06-01T12:00:00Z",
                "message": {"role": "user", "content": []}}
        def label(eid, parent):
            return {"type": "label", "id": eid, "parentId": parent,
                    "timestamp": "2026-06-01T12:01:00Z", "targetId": "user",
                    "label": "checkpoint"}
        first, compact = entry("call"), entry("compact", "compaction")
        first["parentId"], compact["parentId"] = "label-b", "label-c"
        write(original, [header("original"), user,
            label("label-a", "user"), label("label-b", "label-a"), first,
            label("label-c", "call"), compact])
        write(os.path.join(self.root, "branch.jsonl"), [header("branch", original),
            user, {**first, "parentId": "user"}, {**compact, "parentId": "call"}])
        self.pi.scan(self.cache, self.root)
        self.assertEqual([(r[0], r[8], r[9]) for r in self.usage("pi")],
                         [("original", 76, 2)])

    def test_orphan_forks_do_not_open_the_parent_outside_source(self):
        outside = write(self.path("outside.jsonl"), [header("outside"), entry("outside-only")])
        write(os.path.join(self.root, "fork.jsonl"), [header("fork", outside), entry()])
        self.pi.scan(self.cache, self.root)
        self.assertEqual([(r[0], r[8]) for r in self.usage("pi")], [("fork", 38)])

    def test_rewrite_removes_old_usage_and_recovers_a_partial_tail(self):
        path = write(os.path.join(self.root, "s.jsonl"), [header("s"), entry()])
        with open(path, "a") as stream:
            stream.write('{"type":"message"')
        stats = self.pi.scan(self.cache, self.root)
        self.assertEqual(stats.anomalies.get("invalid_json"), 1)
        self.assertEqual(self.usage("pi")[0][8], 38)
        write(path, [header("s"), entry("replacement", counters=usage(1, 2, 0, 0, 0))])
        self.pi.scan(self.cache, self.root)
        self.assertEqual(self.usage("pi")[0][3:], (1, 2, 0, 0, 0, 3, 1))

    def test_future_or_invalid_header_preserves_cached_usage(self):
        path = write(os.path.join(self.root, "s.jsonl"), [header("s"), entry()])
        self.pi.scan(self.cache, self.root)
        previous = self.usage("pi")
        future = header("s"); future["version"] = 99
        write(path, [future, entry()])
        self.assertFalse(self.pi.check_schema(self.root)[0])
        with self.assertRaises(SchemaError):
            self.pi.scan(self.cache, self.root)
        self.assertEqual(self.usage("pi"), previous)

    def test_source_failure_preserves_cached_usage(self):
        path = write(os.path.join(self.root, "s.jsonl"), [header("s"), entry()])
        self.pi.scan(self.cache, self.root)
        previous = self.usage("pi")
        os.unlink(path)
        os.rmdir(self.root)
        with self.assertRaises(OSError):
            self.pi.scan(self.cache, self.root)
        self.assertEqual(self.usage("pi"), previous)

    def test_local_time_buckets_and_invalid_timestamp(self):
        # Build the fixture from local wall time so the expected keys are portable.
        from datetime import datetime, timezone
        stamps = [datetime(2026, 6, 1, 23, 59).astimezone().astimezone(timezone.utc).isoformat(),
                  datetime(2026, 6, 2, 0, 1).astimezone().astimezone(timezone.utc).isoformat()]
        write(os.path.join(self.root, "s.jsonl"), [header("s"),
            entry("one", at=stamps[0]), entry("two", at=stamps[1]),
            entry("bad-time", at="nonsense")])
        stats = self.pi.scan(self.cache, self.root)
        self.assertEqual([(r[2], r[8]) for r in self.usage("pi")],
                         [("2026-06-01", 38), ("2026-06-02", 38)])
        self.assertEqual(self.cache.con.execute(
            "SELECT minute,total,events FROM usage_minute WHERE agent='pi' ORDER BY minute").fetchall(),
            [("2026-06-01T23:59", 38, 1), ("2026-06-02T00:01", 38, 1)])
        self.assertEqual(stats.anomalies.get("invalid_timestamp"), 1)

    def test_discovery_honors_custom_roots_and_home_isolation(self):
        default = str(Path(self.path("home/.pi/agent/sessions")))
        custom = self.path("custom-sessions")
        agent = self.path("custom-agent")
        for root in (default, custom, os.path.join(agent, "sessions")):
            os.makedirs(root)
        with patch.dict(os.environ, {"PI_CODING_AGENT_SESSION_DIR": custom,
                                     "PI_CODING_AGENT_DIR": agent,
                                     "TOKENLENS_HOME": ""}):
            self.assertEqual(self.pi.discover(), [custom])
            self.assertEqual(self.pi.discover(self.path("home")), [default])
            with patch.dict(os.environ, {"PI_CODING_AGENT_SESSION_DIR": ""}):
                self.assertEqual(self.pi.discover(), [os.path.join(agent, "sessions")])
        with patch.dict(os.environ, {"TOKENLENS_HOME": self.path("home"),
                                     "PI_CODING_AGENT_SESSION_DIR": custom}):
            self.assertEqual(self.pi.discover(), [default])
        self.assertEqual(self.pi.missing(self.path("absent"))[0][:2],
                         ("pi", str(Path(self.path("absent/.pi/agent/sessions")))))

    def test_discovery_reads_global_session_dir_and_expands_isolated_home(self):
        # getSessionDir() normalizes the scalar global setting; an env source
        # takes priority. Tilde must resolve under TOKENLENS_HOME in isolation.
        home = self.path("configured-home")
        agent = os.path.join(home, ".pi", "agent")
        selected = os.path.join(home, "my-sessions")
        override = self.path("env-sessions")
        for path in (agent, selected, override):
            os.makedirs(path)
        settings = Path(agent, "settings.json")
        settings.write_text(json.dumps({"sessionDir": "~/my-sessions"}), encoding="utf-8-sig")
        before = settings.read_bytes()
        with patch.dict(os.environ, {"TOKENLENS_HOME": home,
                                     "PI_CODING_AGENT_SESSION_DIR": override}):
            self.assertEqual(self.pi.discover(), [selected])
            self.assertEqual(self.pi.discover(home), [selected])
        settings.write_text(json.dumps({"sessionDir": selected}), encoding="utf-8")
        with patch.dict(os.environ, {"TOKENLENS_HOME": "",
                                     "PI_CODING_AGENT_DIR": agent,
                                     "PI_CODING_AGENT_SESSION_DIR": ""}):
            self.assertEqual(self.pi.discover(), [selected])
            with patch.dict(os.environ, {"PI_CODING_AGENT_SESSION_DIR": override}):
                self.assertEqual(self.pi.discover(), [override])
        self.assertTrue(before.startswith(b"\xef\xbb\xbf"))

    def test_short_id_collision_inside_fork_family_keeps_distinct_calls(self):
        original = write(os.path.join(self.root, "original.jsonl"), [header("original"), entry()])
        write(os.path.join(self.root, "fork.jsonl"), [header("fork", original), entry(),
            entry(counters=usage(1, 2, 0, 0, 0))])
        self.pi.scan(self.cache, self.root)
        self.assertEqual([(r[0], r[8], r[9]) for r in self.usage("pi")],
                         [("fork", 3, 1), ("original", 38, 1)])

    def test_metadata_discovery_can_skip_settings_file_reads(self):
        home = self.path("home")
        default = os.path.join(home, ".pi", "agent", "sessions")
        os.makedirs(default)
        Path(os.path.dirname(default), "settings.json").write_text(
            json.dumps({"sessionDir": self.path("custom")}), encoding="utf-8")
        with patch("builtins.open", side_effect=AssertionError("opened a file")):
            self.assertEqual(self.pi.discover(home, read_settings=False), [default])
            self.assertEqual(self.pi.missing(home, read_settings=False), [])

    def test_oversized_record_does_not_hide_next_usage_entry(self):
        huge = entry("huge"); huge["message"]["content"] = "x" * 3000
        write(os.path.join(self.root, "s.jsonl"), [header("s"), huge, entry()])
        with patch("tl.pi.MAX_RECORD", 1024):
            stats = self.pi.scan(self.cache, self.root)
        self.assertEqual(stats.anomalies.get("oversized_records"), 1)
        self.assertEqual(self.usage("pi")[0][8:], (38, 1))

    def test_empty_directory_replaces_removed_file_usage(self):
        path = write(os.path.join(self.root, "s.jsonl"), [header("s"), entry()])
        self.pi.scan(self.cache, self.root)
        os.unlink(path)
        self.pi.scan(self.cache, self.root)
        self.assertEqual(self.usage("pi"), [])

    def test_late_failure_rolls_back_all_daily_hour_and_minute_buckets(self):
        path = write(os.path.join(self.root, "s.jsonl"), [header("s"), entry()])
        self.pi.scan(self.cache, self.root)
        previous = self.usage("pi")
        write(path, [header("s"), entry("new-one", counters=usage(1, 2, 0, 0, 0)),
                     entry("new-two", counters=usage(1, 2, 0, 0, 0))])
        def fail(_):
            raise OSError("source unavailable")
        with patch("tl.pi.BATCH", 1), patch("tl.pi.PROGRESS_EVERY", 2):
            with self.assertRaises(OSError):
                self.pi.scan(self.cache, self.root, fail)
        self.assertEqual(self.usage("pi"), previous)
        for table in ("usage_hour", "usage_minute"):
            self.assertEqual(self.cache.con.execute(
                f"SELECT total,events FROM {table} WHERE agent='pi'").fetchall(), [(38, 1)])
