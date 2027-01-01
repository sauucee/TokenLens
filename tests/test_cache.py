"""Cache storage tests: delta accumulation, atomic replace, reporting queries."""
import os
import unittest

from tests.helpers import TlTest


class TestCache(TlTest):
    def test_alias_keeps_the_registered_source_and_last_scan_error(self):
        folder = self.path('profile')
        os.mkdir(folder)
        old = os.path.join(folder, '..', 'profile')
        self.cache.mark_source('codex', old, 1, 2, 0, 'busy', 'in use')
        sources, missing = self.cache.match_sources([('codex', folder)])
        self.assertEqual(missing, [])
        self.assertEqual(len(sources), 1)
        self.assertEqual(self.cache.source_state(*sources[0])[4:], ('busy', 'in use'))

    def test_distinct_or_unavailable_sources_keep_separate_history(self):
        folder = self.path('profile')
        os.mkdir(folder)
        other = self.path('other')
        os.mkdir(other)
        for agent, path in [('codex', other), ('codex', self.path('missing')), ('hermes', folder)]:
            self.cache.mark_source(agent, path, 1, 2, 1)
        current = [('codex', folder)]
        sources, missing = self.cache.match_sources(current)
        self.assertEqual(sources, current)
        self.assertCountEqual(missing, [('codex', other), ('codex', self.path('missing')),
                                        ('hermes', folder)])

    def test_add_usage_delta_accumulates_on_conflict(self):
        self.cache.add_usage_delta("opencode", "/x", ("s", "m", "2026-01-01"),
                                   (10, 5, 0, 0, 0))
        self.cache.add_usage_delta("opencode", "/x", ("s", "m", "2026-01-01"),
                                   (2, 3, 1, 1, 1))
        row = self.usage("opencode")[0]
        self.assertEqual(row[3:8], (12, 8, 1, 1, 1))
        self.assertEqual(row[8], 12 + 8 + 1 + 1 + 1)
        self.assertEqual(row[9], 2)  # events

    def test_replace_usage_swaps_atomically_per_source(self):
        self.cache.replace_usage("hermes", "/a", {
            ("s1", "m", "2026-01-01"): (1, 2, 3, 4, 5, 10, 1)})
        self.cache.replace_usage("zcode", "/b", {
            ("s2", "m", "2026-01-01"): (9, 9, 9, 9, 9, 45, 1)})
        # re-replace hermes with empty -> hermes rows gone, zcode kept
        self.cache.replace_usage("hermes", "/a", {})
        agents = {r[0] for r in self.cache.con.execute(
            "SELECT DISTINCT agent FROM usage").fetchall()}
        self.assertEqual(agents, {"zcode"})

    def test_add_usage_delta_accumulates_minutes(self):
        self.cache.add_usage_delta("opencode", "/x", ("s", "m", "2026-01-01"),
                                   (10, 5, 0, 0, 0), minute="2026-01-01T10:00")
        self.cache.add_usage_delta("opencode", "/x", ("s", "m", "2026-01-01"),
                                   (2, 3, 1, 1, 1), minute="2026-01-01T10:00")
        self.assertEqual(
            self.cache.minute_total("2026-01-01T10:00", "2026-01-01T10:00"),
            15 + 8)
        self.assertEqual(
            self.cache.minute_total("2026-01-01T09:59", "2026-01-01T09:59"),
            0)

    def test_source_state_roundtrip(self):
        self.assertIsNone(self.cache.source_state("hermes", "/x"))
        self.cache.mark_source("hermes", "/x", 1.0, 22, 7, "ok", None)
        row = self.cache.source_state("hermes", "/x")
        self.assertEqual((row[0], row[1], row[3], row[4]), (1.0, 22, 7, "ok"))
        self.cache.mark_source("hermes", "/x", 1.0, 22, 0, "busy", "locked")
        row = self.cache.source_state("hermes", "/x")
        self.assertEqual((row[4], row[5]), ("busy", "locked"))

    def test_day_usage_and_top_sessions(self):
        self.cache.replace_usage("hermes", "/a", {
            ("s1", "m1", "2026-12-22"): (100, 10, 0, 0, 0, 110, 1),
            ("s1", "m1", "2026-12-23"): (200, 20, 0, 0, 0, 220, 1),
            ("s2", "m2", "2026-12-23"): (50, 5, 0, 0, 0, 55, 1),
        })
        agents, models, sessions = self.cache.day_usage("2026-12-23")
        self.assertEqual(sessions, 2)
        self.assertEqual(len(agents), 1)
        self.assertEqual(agents[0][1:], (2, 275))  # hermes, 2 sessions, 275
        self.assertEqual(len(models), 2)
        top = self.cache.top_sessions(1)
        self.assertEqual(len(top), 1)
        self.assertEqual(top[0][1], "s1")  # s1 wins on total
        self.assertEqual(top[0][3], "2026-12-22")  # day range min
        self.assertEqual(top[0][4], "2026-12-23")

    def test_session_usage_lookup(self):
        self.cache.replace_usage("hermes", "/a", {
            ("s1", "m1", "2026-12-22"): (1, 2, 3, 4, 5, 10, 1),
            ("s1", "m2", "2026-12-23"): (6, 7, 8, 9, 10, 40, 1),
        })
        rows = self.cache.session_usage("hermes", "s1")
        self.assertEqual(len(rows), 2)
        self.assertEqual(sum(r[7] for r in rows), 50)

    def test_undated_usage_is_visible_in_all_time_sessions(self):
        self.cache.replace_usage('cline', '/a', {
            ('old', '(unknown)', '(unknown)'): (500, 0, 0, 0, 0, 500, 1),
            ('mixed', 'm', '(unknown)'): (200, 0, 0, 0, 0, 200, 1),
            ('mixed', 'm', '2026-12-23'): (10, 0, 0, 0, 0, 10, 1),
        })
        rows = self.cache.top_sessions(10)
        self.assertEqual([(r[1], r[3], r[4], r[-1]) for r in rows], [
            ('old', '(unknown)', '(unknown)', 500),
            ('mixed', '2026-12-23', '2026-12-23', 210),
        ])
        dated = self.cache.top_sessions(10, '2026-12-01', '2026-12-31')
        self.assertEqual([(r[1], r[-1]) for r in dated], [('mixed', 10)])

    def test_undated_usage_does_not_invent_calendar_coverage(self):
        self.cache.replace_usage('cline', '/a', {
            ('old', '(unknown)', '(unknown)'): (500, 0, 0, 0, 0, 500, 1),
        })
        self.assertEqual(self.cache.history(), [])
        self.assertIsNone(self.cache.record_day())
        self.assertEqual(self.cache.daily_totals_all(), [])
        self.cache.replace_usage('roo', '/b', {
            ('s', 'm', '(unknown)'): (999, 0, 0, 0, 0, 999, 1),
            ('s', 'm', '2026-12-23'): (10, 0, 0, 0, 0, 10, 1),
        })
        self.assertEqual(self.cache.history(), [
            ('roo', '2026-12-23', '2026-12-23', 1, 1)])
        self.assertEqual(self.cache.record_day(), ('2026-12-23', 10))
        self.assertEqual(self.cache.daily_totals_all(), [('2026-12-23', 10)])


if __name__ == "__main__":
    unittest.main()
