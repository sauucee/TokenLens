"""status command tests: cache-only enforcement, SQL-side totals, JSON shape,
stale marking, Argos format."""
import io
import json
import os
import time
import unittest
from contextlib import redirect_stdout
from datetime import date, timedelta
from importlib.util import find_spec
from unittest import mock

from pathlib import Path

from tl.panel import compact as _human
from tl.cli import (burn_and_projection, delta_pct, main, milestone,
                    provider_split, streak_gt, week_compare)
from tests.helpers import TlTest


def register_hermes(cache, home, rows):
    # A discoverable but deliberately invalid database catches any accidental
    # read of agent data during a cache-only status request.
    db = Path(home) / '.hermes/state.db'
    db.parent.mkdir(exist_ok=True)
    db.write_bytes(b'not a database')
    st = db.stat()
    cache.mark_source('hermes', str(db), st.st_mtime, st.st_size, rows)


class TestStatus(TlTest):
    def setUp(self):
        super().setUp()
        self.home = self.path("home")
        os.makedirs(self.home, exist_ok=True)
        self._saved = {}
        for k, v in (("TOKENLENS_CACHE", self.cache.path),
                     ("TOKENLENS_HOME", self.home)):
            self._saved[k] = os.environ.get(k)
            os.environ[k] = v
        self.addCleanup(self._restore_env)

    def _restore_env(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def today(self):
        return time.strftime("%Y-%m-%d", time.localtime())

    def seed(self):
        """Two hermes sessions today + one old-day row; registry marked fresh
        for a fake source path (no real DB exists — status must not care)."""
        day = self.today()
        yday = (date.today() - timedelta(days=1)).isoformat()
        self.cache.replace_usage("hermes", "/fake/hermes.db", {
            ("s1", "m1", day): (100, 10, 50, 5, 7, 172, 1),
            ("s1", "m2", day): (200, 20, 0, 0, 0, 220, 1),
            ("s2", "m1", day): (30, 3, 0, 0, 0, 33, 1),
            ("s9", "m1", "2020-01-01"): (999, 99, 0, 0, 0, 1098, 1),
        }, hours={f"{day}T{time.localtime().tm_hour:02d}": (425, 2),
                  f"{yday}T{time.localtime().tm_hour:02d}": (1000, 3)},
            minutes={time.strftime("%Y-%m-%dT%H:%M"): (425, 2)})
        register_hermes(self.cache, self.home, 4)

    def run_status(self, *flags):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = main(["status", *flags])
        self.assertEqual(rc, 0)
        return buf.getvalue()

    def test_json_totals_match_sql(self):
        self.seed()
        payload = json.loads(self.run_status("--json"))
        # independent SQL check of the same day
        sql_total = self.cache.con.execute(
            "SELECT COALESCE(SUM(total),0) FROM usage WHERE day=?",
            (self.today(),)).fetchone()[0]
        self.assertEqual(payload["total"], sql_total)
        self.assertEqual(payload["total"], 172 + 220 + 33)
        self.assertEqual(payload["sessions"], 2)  # s1, s2 (s9 is 2020)
        hermes = next(a for a in payload["agents"] if a["agent"] == "hermes")
        self.assertEqual(hermes["total"], 425)
        self.assertEqual(hermes["sessions"], 2)
        m1 = next(m for m in hermes["models"] if m["model"] == "m1")
        self.assertEqual((m1["total"], m1["sessions"]), (205, 2))
        self.assertEqual((m1["input"], m1["output"], m1["cache_read"],
                          m1["cache_write"], m1["reasoning"]),
                         (130, 13, 50, 5, 7))
        self.assertFalse(payload["stale"])
        self.assertIsInstance(payload["elapsed_ms"], float)

    def test_never_opens_agent_db_or_scans(self):
        """Hard enforcement: any DB open or scan call during status = test
        failure. status must be cache-only."""
        self.seed()
        boom = AssertionError("status touched an agent DB or ran a scan")
        with mock.patch("tl.collectors.ro_open", side_effect=boom), \
                mock.patch("tl.db.ro_open", side_effect=boom), \
                mock.patch("tl.collectors.scan_hermes", side_effect=boom), \
                mock.patch("tl.collectors.scan_zcode", side_effect=boom), \
                mock.patch("tl.collectors.scan_opencode", side_effect=boom), \
                mock.patch("tl.codex.scan_codex", side_effect=boom):
            for flags in ([], ["--json"], ["--argos"]):
                out = self.run_status(*flags)
                self.assertTrue(out.strip())

    def test_stale_when_source_changed(self):
        # NEW RULE: STALE only when last scan > 6 min old — a source whose
        # stat fingerprint differs must NOT mark the button stale.
        zdir = os.path.join(self.home, ".zcode", "cli", "db")
        os.makedirs(zdir, exist_ok=True)
        zpath = os.path.join(zdir, "db.sqlite")
        with open(zpath, "wb") as f:
            f.write(b"\x00" * 16)  # not even a valid DB — status must stat-only
        self.cache.mark_source("zcode", zpath, 1.0, 1, 0, "ok", None)
        payload = json.loads(self.run_status("--json"))
        self.assertFalse(payload["stale"])
        self.assertEqual(payload["stale_reasons"], [])
        argos = self.run_status("--argos")
        self.assertNotIn("dialog-warning", argos.splitlines()[0])
        self.assertNotIn("STALE", argos)

    def test_directory_sources_use_scan_age_without_walking_or_reading(self):
        roots = {
            'pi': Path(self.home) / '.pi' / 'agent' / 'sessions',
            'sdk': Path(self.home) / '.local' / 'share' / 'tokenlens' / 'imports',
        }
        for agent, root in roots.items():
            root.mkdir(parents=True)
            (root / 'invalid.jsonl').write_text('not a usage record')
            # The stored fingerprint describes the recursive inventory, so
            # comparing it to the directory stat would falsely mark it changed.
            # Scans store canonical Windows paths, including expanded temp
            # directory aliases; register the fixture with the same identity.
            self.cache.mark_source(agent, os.path.realpath(root), 123, 456, 1)
        boom = AssertionError('cache-only status enumerated or read usage logs')
        with mock.patch('os.walk', side_effect=boom), \
                mock.patch('builtins.open', side_effect=boom):
            payload = json.loads(self.run_status('--json'))
        self.assertEqual(len(payload['sources']), 2)
        self.assertEqual({s['agent']: s['state'] for s in payload['sources']},
                         {'pi': 'fresh', 'sdk': 'fresh'})
        self.assertFalse(payload['stale'])
        self.cache.con.execute('UPDATE sources SET scanned_at=?', (time.time() - 900,))
        self.cache.commit()
        with mock.patch('os.walk', side_effect=boom), \
                mock.patch('builtins.open', side_effect=boom):
            payload = json.loads(self.run_status('--json'))
        self.assertEqual({s['state'] for s in payload['sources']}, {'stale'})
        self.assertTrue(payload['stale'])

    def test_stale_when_last_scan_old(self):
        self.cache.mark_source("hermes", "/fake/hermes.db", 1.0, 1, 0, "ok",
                               None)
        self.cache.con.execute(
            "UPDATE sources SET scanned_at=?", (time.time() - 90000,))
        self.cache.commit()
        payload = json.loads(self.run_status("--json"))
        self.assertTrue(payload["stale"])
        self.assertTrue(any("last scan" in r for r in payload["stale_reasons"]))

    def test_today_and_sessions_flag_an_old_unchanged_cache(self):
        self.seed()
        self.cache.con.execute("UPDATE sources SET scanned_at=?", (time.time() - 900,))
        self.cache.commit()
        for command in ('today', 'sessions'):
            with self.subTest(command=command), redirect_stdout(io.StringIO()) as out:
                self.assertEqual(main([command]), 0)
                self.assertIn('cache: STALE', out.getvalue())
                self.assertNotIn('cache: fresh', out.getvalue())

    def test_a_recent_source_cannot_hide_an_overdue_one(self):
        from tl import dashboard, wintray
        self.seed()
        self.cache.con.execute("UPDATE sources SET scanned_at=?", (time.time() - 900,))
        self.cache.commit()
        root = Path(self.home) / '.codex'
        (root / 'sessions').mkdir(parents=True)
        self.cache.mark_source('codex', str(root), 1, 1, 0)
        for report in (json.loads(self.run_status('--json')), dashboard.load_status(compact=True)):
            self.assertTrue(report['stale'])
            self.assertLess(report['last_scan_age_s'], 60)
            self.assertTrue(any('hermes' in reason for reason in report['stale_reasons']))
            states = {s['agent']: s['state'] for s in report['sources']}
            self.assertEqual(states, {'hermes': 'stale', 'codex': 'fresh'})
        menu = self.run_status('--argos')
        self.assertIn('dialog-warning', menu.splitlines()[0])
        self.assertIn('Scan overdue · Hermes', menu)
        self.assertNotIn('Updated just now', menu)
        self.assertIn('out of date', wintray.snapshot().tip())
        register_hermes(self.cache, self.home, 4)
        self.assertFalse(json.loads(self.run_status('--json'))['stale'])
        self.assertIsNone(wintray.snapshot().problem)

    def test_empty_cache(self):
        payload = json.loads(self.run_status("--json"))
        self.assertEqual(payload["total"], 0)
        self.assertEqual(payload["sessions"], 0)
        self.assertEqual(payload["agents"], [])
        self.assertTrue(payload["stale"])  # never scanned
        argos = self.run_status("--argos")
        self.assertEqual(argos.splitlines()[0], "0 | iconName=dialog-warning-symbolic")
        self.assertIn('No local usage sources found', argos)
        # empty sections are hidden: no Models/Breakdown/hour/Records rows
        self.assertNotIn("Models today", argos)
        self.assertNotIn("Breakdown", argos)
        self.assertNotIn("Today by hour", argos)
        self.assertNotIn("Best day:", argos)
        plain = self.run_status()
        self.assertIn("cache-only", plain)
        self.assertIn("Today", plain)

    def test_dashboard_and_cli_share_the_same_cache_report(self):
        """The desktop reads the CLI report directly without JSON serialization."""
        from tl import dashboard
        self.seed()
        d = dashboard.load_status(self.cache.path)
        compact = dashboard.load_status(self.cache.path, compact=True)
        self.assertEqual(compact['detail'], d['detail'])
        self.assertEqual(compact['sources'], d['sources'])
        self.assertEqual(d["total"], 425)
        self.assertEqual(d["sessions"], 2)
        self.assertEqual(d["burn"]["last60"], 425)   # actual last-60-min
        self.assertEqual(d["daily30"][-1]["day"], d["today"])
        self.assertEqual(d["agents"][0]["agent"], "hermes")
        self.assertEqual(d["agents"][0]["total"], 425)
        # unknown-model rows keep the honest label, never the agent name
        self.seed_unknown()
        d = dashboard.load_status(self.cache.path)
        self.assertTrue(any(
            m["model"] == "unknown (no model recorded)"
            for a in d["agents"] for m in a["models"]))
        self.assertFalse(any(
            m["model"] in ("hermes", "opencode", "zcode")
            for a in d["agents"] for m in a["models"]))

    def seed_unknown(self):
        day = self.today()
        self.cache.replace_usage(
            "hermes", "/fake/hermes.db",
            {("s1", "GLM-5.3-Flash", day): (300, 30, 50, 5, 7, 390, 1),
             ("s3", "(unknown)", day): (200, 20, 0, 0, 0, 220, 1)},
            hours={f"{day}T{time.localtime().tm_hour:02d}": (425, 2),
                   f"{(date.today() - timedelta(days=1)).isoformat()}"
                   f"T{time.localtime().tm_hour:02d}": (1000, 3)})

    def test_audit_passes_on_seed(self):
        from tl import dashboard
        day = self.today()
        self.cache.replace_usage('hermes', '/test.db', {
            ('s1', 'model', day): (100, 20, 50, 0, 7, 170, 1),
        }, hours={day + 'T12': (170, 1)}, minutes={day + 'T12:34': (170, 1)})
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = dashboard.audit(self.cache.path)
        self.assertEqual(rc, 0)
        self.assertIn("all PASS", buf.getvalue())

    def test_top_model_lines_never_show_agent_names(self):
        """No agent name may appear in the models list; a session with no
        model recorded renders 'unknown (no model recorded)', never the
        agent name (the old 'hermes as a model' bug)."""
        day = self.today()
        self.seed()
        self.cache.replace_usage(
            "hermes", "/fake/hermes.db",
            {
                ("s1", "GLM-5.3-Flash", day): (300, 30, 50, 5, 7, 390, 1),
                ("s3", "(unknown)", day): (200, 20, 0, 0, 0, 220, 1),
            },
            hours={f"{day}T{time.localtime().tm_hour:02d}": (425, 2)})
        argos = self.run_status("--argos")
        top = [l for l in argos.splitlines()
               if l.startswith("--Top model")]
        self.assertEqual(top, [])          # Argos is glance-only now
        plain = self.run_status().splitlines()
        model_lines = [l for l in plain if l.startswith("    ")
                       and "·" in l]
        for l in model_lines:
            for agent in ("hermes", "alpha", "mid", "ghost"):
                self.assertFalse(l.strip().startswith(agent + " —"))
        self.assertTrue(any("unknown (no model recorded)" in l
                            for l in plain))
        self.assertNotIn("(unknown)", argos)  # bare placeholder gone
        jm = json.loads(self.run_status("--json"))["agents"]
        self.assertTrue(any(m["model"] == "unknown (no model recorded)"
                            or m["model"] == "(unknown)"
                            for a in jm for m in a["models"]))

    def test_argos_format(self):
        self.seed()
        lines = self.run_status("--argos").splitlines()
        self.assertEqual(lines[:2], ["425 | iconName=tokenlens-symbolic", "---"])
        self.assertIn('425</span>  tokens today', lines[2])
        self.assertIn('<b>425</b> last 60 min', lines[3])
        self.assertIn('2 sessions', lines[3])
        self.assertTrue(any('Hermes' in line and '425' in line and '100.0%' in line for line in lines))
        self.assertIn('Last 7 days    <b>425</b>', lines)
        self.assertIn('Last 30 days    <b>425</b>', lines)
        self.assertTrue(lines[-2].startswith('Open dashboard |'))
        self.assertIn('Updated just now', lines[-1])
        self.assertIn('refresh=true', lines[-1])
        self.assertNotIn('status --argos', '\n'.join(lines))
        self.assertFalse(any(line.startswith('----') for line in lines))

    def test_human(self):
        self.assertEqual(_human(270_713_318), "270.7M")
        self.assertEqual(_human(999), "999")
        self.assertEqual(_human(1_500), "1.5k")
        self.assertEqual(_human(2_500_000_000), "2.5B")
        self.assertEqual(_human(0), "0")


    def test_windows_match_sql(self):
        """Yesterday/7d/30d windows + daily + agent splits vs direct SQL."""
        today = date.today()
        d = lambda off: (today - timedelta(days=off)).strftime("%Y-%m-%d")
        # (offset, session, model, total); -40d is outside the 30d window
        plan = [(0, "s1", "m1", 110), (0, "s2", "m2", 220),
                (1, "s3", "m1", 330), (3, "s4", "m3", 55),
                (10, "s5", "m1", 77), (25, "s6", "m2", 99),
                (40, "s7", "m1", 999)]
        rows = {(sid, model, d(off)): (t, 0, 0, 0, 0, t, 1)
                for off, sid, model, t in plan}
        self.cache.replace_usage("hermes", "/fake/hermes.db", rows)
        payload = json.loads(self.run_status("--json"))
        w = payload["windows"]

        # independent direct SQL on the cache (separate code path)
        def sql_total(start, end):
            return self.cache.con.execute(
                "SELECT COALESCE(SUM(total),0) FROM usage"
                " WHERE day>=? AND day<=?", (start, end)).fetchone()[0]

        self.assertEqual(w["yesterday"]["total"], sql_total(d(1), d(1)))
        self.assertEqual(w["yesterday"]["total"], 330)
        self.assertEqual(w["days7"]["total"], sql_total(d(6), d(0)))
        self.assertEqual(w["days7"]["total"], 110 + 220 + 330 + 55)
        self.assertEqual(w["days7"]["sessions"], 4)
        self.assertEqual(w["days30"]["total"], sql_total(d(29), d(0)))
        self.assertEqual(w["days30"]["total"], 110 + 220 + 330 + 55 + 77 + 99)
        self.assertEqual(w["days30"]["sessions"], 6)   # s7 (-40d) excluded
        # daily arrays: 7 and 30 entries, chronological, gap days = 0
        self.assertEqual(len(payload["daily7"]), 7)
        self.assertEqual(len(payload["daily30"]), 30)
        by7 = {r["day"]: r["total"] for r in payload["daily7"]}
        self.assertEqual(by7[d(0)], 330)
        self.assertEqual(by7[d(1)], 330)
        self.assertEqual(by7[d(3)], 55)
        self.assertEqual(by7[d(6)], 0)   # gap day present with zero
        by30 = {r["day"]: r["total"] for r in payload["daily30"]}
        self.assertEqual(by30[d(10)], 77)
        self.assertEqual(by30[d(25)], 99)
        self.assertNotIn(d(40), by30)
        # agent splits (SQL GROUP BY agent over the window)
        self.assertEqual(payload["agents7"][0]["agent"], "hermes")
        self.assertEqual(payload["agents7"][0]["total"], 715)
        self.assertEqual(payload["agents7"][0]["days"], 3)  # d0, d1, d3
        self.assertEqual(payload["agents30"][0]["total"], 891)
        self.assertEqual(payload["agents30"][0]["days"], 5)

    def test_bar_scaling(self):
        from tl.cli import _bar
        self.assertEqual(_bar(100, 100), "█" * 10)        # max day = full
        self.assertEqual(_bar(0, 100), "░" * 10)          # zero day = empty
        self.assertEqual(_bar(50, 100), "█" * 5 + "░" * 5)
        self.assertEqual(_bar(5, 0), "░" * 10)            # all-zero window
        self.assertEqual(_bar(0, 0), "░" * 10)
        self.assertEqual(_bar(1, 3), "███" + "░" * 7)     # round(3.33) = 3
        for v in (0, 1, 7, 999):
            self.assertEqual(len(_bar(v, 9)), 10)         # fixed width

    def test_zero_agents_hidden(self):
        """Agents with no rows in a window must not appear in that section."""
        today = date.today()
        d = lambda off: (today - timedelta(days=off)).strftime("%Y-%m-%d")
        self.cache.replace_usage("alpha", "/fake/a.db",
                                 {("a1", "m1", d(0)): (10, 1, 0, 0, 0, 11, 1)})
        self.cache.replace_usage("mid", "/fake/m.db",
                                 {("m1s", "m1", d(10)): (10, 1, 0, 0, 0, 11, 1)})
        self.cache.replace_usage("ghost", "/fake/g.db",
                                 {("g1", "m1", d(40)): (10, 1, 0, 0, 0, 11, 1)})
        self.cache.mark_source('alpha', '/fake/a.db', 1, 1, 1)
        lines = self.run_status('--argos').splitlines()
        split = next(i for i, line in enumerate(lines) if line.startswith('Last 7 days'))
        month = next(i for i, line in enumerate(lines) if line.startswith('Last 30 days'))
        self.assertTrue(any('Alpha' in line for line in lines[:split]))
        self.assertTrue(any('Alpha' in line for line in lines[split:month]))
        self.assertFalse(any('Mid' in line for line in lines[:month]))
        self.assertTrue(any('Mid' in line for line in lines[month:]))
        self.assertFalse(any('Ghost' in line for line in lines))

    def test_days_note(self):
        from tl.cli import _days_note
        self.assertEqual(_days_note(30), "")
        self.assertEqual(_days_note(45), "")
        self.assertEqual(_days_note(12), " (12 days of data)")
        self.assertEqual(_days_note(1), " (1 day of data)")

    def test_history_block(self):
        self.seed()
        payload = json.loads(self.run_status("--json"))
        h = payload["history"]["hermes"]
        self.assertEqual(h["earliest"], "2020-01-01")
        self.assertEqual(h["latest"], self.today())
        self.assertEqual(h["days"], 2)


    def test_agent_lines_use_named_icons(self):
        import base64
        from tl import icons
        self.seed()
        lines = self.run_status('--argos').splitlines()
        row = next(line for line in lines if 'Hermes' in line and not line.startswith('--'))
        self.assertIn('iconName=tokenlens-hermes', row)
        self.assertNotIn('image=', row)
        for agent in ('codex', 'hermes', 'opencode', 'zcode'):
            self.assertEqual(base64.b64decode(icons.AGENT_ICONS[agent])[:4], b'\x89PNG')

    def test_unknown_agent_is_text_only(self):
        self.seed()
        self.cache.replace_usage('other', '/new', {
            ('session', 'model', self.today()): (1, 2, 3, 4, 0, 10, 1)})
        lines = self.run_status('--argos').splitlines()
        row = next(line for line in lines if 'Other' in line)
        self.assertNotIn('iconName=', row)
        self.assertNotIn('bash=', row)

    def test_status_opens_no_files(self):
        """status reads the cache DB (C-level sqlite3, bypassing
        builtins.open) and NOTHING else — icons are compiled-in constants.
        Only our own chart PNG cache (.cache/*.png) is opened, never agent
        or source files."""
        import builtins
        self.seed()
        real_open = builtins.open
        opened = []

        def spy(file, *a, **k):
            opened.append(str(file))
            return real_open(file, *a, **k)

        with mock.patch("builtins.open", side_effect=spy):
            self.run_status("--json")
        cache_root = os.path.realpath(
            os.path.join(os.path.dirname(os.path.dirname(
                os.path.abspath(__file__))), ".cache"))
        outside = [f for f in opened
                   if not os.path.realpath(f).startswith(cache_root)]
        self.assertEqual(outside, [], f"status opened: {outside}")

class TestStage4(TlTest):
    """Stage 4: chart image, Pango escaping, feature-pack math."""

    def setUp(self):
        super().setUp()
        self.home = self.path("home")
        os.makedirs(self.home, exist_ok=True)
        self._saved = {}
        for k, v in (("TOKENLENS_CACHE", self.cache.path),
                     ("TOKENLENS_HOME", self.home)):
            self._saved[k] = os.environ.get(k)
            os.environ[k] = v
        self.addCleanup(self._restore_env)

    def _restore_env(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def run_status(self, *extra):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = main(["status", *extra])
        self.assertEqual(rc, 0)
        return buf.getvalue()

    @unittest.skipUnless(find_spec('PIL'), 'optional Pillow chart renderer')
    def test_chart_png_valid_and_dimensions(self):
        from PIL import Image
        from tl import chart
        days = [f"2026-12-{d:02d}" for d in range(1, 31)]
        totals = [i * 1_000_000 for i in range(30)]
        data = chart.render_daily_chart(days, totals, days[-1])
        self.assertEqual(data[:4], b"\x89PNG")
        img = Image.open(io.BytesIO(data))
        self.assertEqual(img.size, (680, 180))   # rendered at imageWidth=340
        self.assertEqual(img.mode, "RGBA")   # transparent background
        seg = [("input", 30, (1, 2, 3)), ("output", 70, (4, 5, 6))]
        sdata = chart.render_stacked(seg)
        self.assertEqual(sdata[:4], b"\x89PNG")
        self.assertEqual(Image.open(io.BytesIO(sdata)).size, (680, 24))

    @unittest.skipUnless(find_spec('PIL'), 'optional Pillow chart renderer')
    def test_chart_cache_hit(self):
        from tl import chart
        cache_dir = self.path("charts")
        calls = []
        def gen():
            calls.append(1)
            return b"\x89PNGdata"
        with mock.patch.object(chart, "CACHE_DIR", cache_dir):
            b1, cached1 = chart.cached_png("t", "key", gen)
            self.assertEqual(calls, [1])      # generated once
            b2, cached2 = chart.cached_png("t", "key", gen)
            self.assertEqual(calls, [1])      # cache hit, no regeneration
            other, _ = chart.cached_png("t", "other-key", gen)
        self.assertFalse(cached1)
        self.assertTrue(cached2)
        self.assertEqual(b1, b2)
        self.assertNotEqual(other, None)

    def test_markup_escaping(self):
        from tl.panel import escape as _esc
        self.cache.replace_usage(
            "hermes", "/fake/h.db",
            {("s1", "A<B&Co>", "2026-12-24"): (10, 1, 0, 0, 0, 11, 1)})
        # escaping helper: markup-hostile names become entities
        self.assertEqual(_esc("A<B&Co>"), "A&lt;B&amp;Co&gt;")
        # and the dropdown still renders (nothing raw breaks Pango)
        out = self.run_status("--argos")
        self.assertIn("---", out)
        self.assertNotIn("<B&Co>", out)   # raw markup would break Pango

    def test_burn_projection_math(self):
        # running hour extrapolated at its pace: 10M in 15 min -> 40M/h
        rate, last60, proj = burn_and_projection(
            10_000_000, 20_000_000, 15.0, 100_000_000)
        self.assertEqual(rate, 40_000_000)
        self.assertEqual(last60, 20_000_000 * 0.75 + 10_000_000)
        # projection uses the LAST-60-MIN rate, capped at 6h horizon
        self.assertEqual(proj, 100_000_000 + 25_000_000 * 6)
        # zero pace falls back to previous hour
        rate2, last60_2, _ = burn_and_projection(0, 30_000_000, 15.0, 0)
        self.assertEqual(rate2, 30_000_000)
        self.assertEqual(last60_2, 30_000_000 * 0.75)
        self.assertEqual(burn_and_projection(100, 100, 30, 500, hour=23)[2], 575)
        # nothing at all -> zeros
        self.assertEqual(burn_and_projection(0, 0, 15.0, 0), (0.0, 0.0, 0.0))

    def test_delta_pct(self):
        self.assertEqual(delta_pct(120, 100), 20.0)
        self.assertEqual(delta_pct(80, 100), -20.0)
        self.assertIsNone(delta_pct(50, 0))  # empty reference -> no delta

    def test_streak_week_milestone_providers(self):
        today = date.today()
        def d(off):
            return (today - timedelta(days=off)).strftime("%Y-%m-%d")
        pairs = [(d(0), 150_000_000), (d(1), 120_000_000),
                 (d(2), 99_000_000), (d(3), 130_000_000)]
        # streak breaks at the 99M day (offset 2)
        self.assertEqual(streak_gt(pairs, 100_000_000, today), 2)
        # today below threshold and yesterday too -> zero streak
        self.assertEqual(streak_gt([(d(0), 50_000_000), (d(1), 60_000_000)],
                                   100_000_000, today), 0)
        # The same weekday last week stays in the comparison even on Mondays.
        t, l, pct = week_compare([(d(0), 200), (d(7), 100)], today)
        self.assertEqual((t, l, round(pct, 1)), (200, 100, 100.0))
        self.assertEqual(milestone(130_000_000, 50_000_000),
                         (150_000_000, 130_000_000 / 150_000_000 * 100))
        rows = [("tokenlab/m1", 1, 60), ("tokenlab/m2", 1, 20),
                ("plain", 1, 20)]
        self.assertEqual(provider_split(rows),
                         [("tokenlab", 80), ("(direct)", 20)])

    def test_chart_fail_fallback(self):
        """Chart generation failure -> dropdown still renders text-only."""
        self.cache.replace_usage(
            "hermes", "/fake/h.db",
            {("s1", "m1", "2026-12-24"): (10, 1, 0, 0, 0, 11, 1)})
        with mock.patch("tl.chart.cached_png",
                        side_effect=RuntimeError("boom")):
            out = self.run_status("--argos")
        self.assertIn("---", out)
        self.assertNotIn("LAST 30 DAYS", out)
        self.assertNotIn("IN·CACHE·OUT", out)

    def test_hourly_and_burn_json(self):
        today = date.today().isoformat()
        now = time.localtime().tm_hour
        self.cache.replace_usage(
            "hermes", "/fake/h.db",
            {("s1", "m1", today): (750, 50, 0, 0, 0, 800, 8)},
            hours={f"{today}T{now:02d}": (500, 5),
                   f"{today}T{(now - 1) % 24:02d}": (300, 3)},
            last_ts=time.time())
        payload = json.loads(self.run_status("--json"))
        self.assertEqual(payload["burn"]["cur_hour"], 500)
        total = sum(h["total"] for h in payload["hourly_today"])
        self.assertEqual(total, 800)
        self.assertTrue(payload["activity"]["hermes"]["active_10m"])
        self.assertGreater(payload["projection_today"], 0)


class TestStage3a(TlTest):
    """Stage 3a data layer: windows/splits/top-model/burn in status --json,
    all verified against independent SQL on the same cache."""

    def setUp(self):
        super().setUp()
        self.home = self.path("home")
        os.makedirs(self.home, exist_ok=True)
        self._saved = {}
        for k, v in (("TOKENLENS_CACHE", self.cache.path),
                     ("TOKENLENS_HOME", self.home)):
            self._saved[k] = os.environ.get(k)
            os.environ[k] = v
        self.addCleanup(self._restore_env)

    def _restore_env(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def run_status(self, *extra):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = main(["status", *extra])
        self.assertEqual(rc, 0)
        return buf.getvalue()

    def _min(self, minutes_ago):
        return time.strftime("%Y-%m-%dT%H:%M",
                             time.localtime(time.time() - minutes_ago * 60))

    def seed3(self):
        """3 agents, today + 10d ago + 40d ago; minutes at 0/59/61 min ago."""
        today = date.today()
        d = lambda off: (today - timedelta(days=off)).isoformat()
        self.cache.replace_usage("hermes", "/fake/h.db", {
            ("h1", "mA", d(0)): (100, 10, 50, 5, 7, 165, 1),
            ("h1", "mB", d(0)): (200, 20, 0, 0, 0, 220, 1),
            ("h2", "(unknown)", d(0)): (10, 1, 0, 0, 0, 11, 1),
            ("h3", "mA", d(10)): (1000, 100, 500, 50, 0, 1650, 1),
            ("h4", "mA", d(40)): (9999, 0, 0, 0, 0, 9999, 1),
        }, minutes={self._min(0): (165, 1), self._min(59): (220, 1),
                    self._min(61): (9999, 1)})
        self.cache.replace_usage("opencode", "/fake/o.db", {
            ("o1", "mA", d(0)): (50, 5, 10, 1, 2, 68, 1),
            ("o1", "mA", d(10)): (100, 10, 0, 0, 0, 110, 1),
        }, minutes={self._min(0): (68, 1)})
        self.cache.replace_usage("zcode", "/fake/z.db", {
            ("z1", "mC", d(0)): (30, 3, 0, 0, 0, 33, 1),
        }, minutes={self._min(59): (33, 1)})
        register_hermes(self.cache, self.home, 1)

    def test_windows_agents_splits_vs_sql(self):
        self.seed3()
        today = date.today()
        d = lambda off: (today - timedelta(days=off)).isoformat()
        p = json.loads(self.run_status("--json"))
        # windows vs direct SQL
        for key, start, end in (("today", d(0), d(0)), ("days7", d(6), d(0)),
                                ("days30", d(29), d(0))):
            exp = self.cache.con.execute(
                "SELECT COALESCE(SUM(total),0) FROM usage"
                " WHERE day>=? AND day<=?", (start, end)).fetchone()[0]
            self.assertEqual(p["windows"][key]["total"], exp, key)
        self.assertEqual(p["windows"]["today"]["total"], 165 + 220 + 11 + 68 + 33)
        self.assertEqual(p["windows"]["days7"]["total"], p["windows"]["today"]["total"])
        self.assertEqual(p["windows"]["days30"]["total"],
                         p["windows"]["today"]["total"] + 1650 + 110)
        # per-agent for each window
        self.assertEqual({a["agent"]: a["total"] for a in p["agents"]},
                         {"hermes": 396, "opencode": 68, "zcode": 33})
        self.assertEqual({a["agent"]: a["total"] for a in p["agents30"]},
                         {"hermes": 2046, "opencode": 178, "zcode": 33})
        # splits vs direct SQL (cache = cache_read + cache_write)
        for key, start, end in (("today", d(0), d(0)), ("30d", d(29), d(0))):
            row = self.cache.con.execute(
                "SELECT SUM(input), SUM(output), SUM(cache_read),"
                " SUM(cache_write), SUM(reasoning), SUM(total) FROM usage"
                " WHERE day>=? AND day<=?", (start, end)).fetchone()
            s = p["split"][key]
            self.assertEqual((s["input"], s["output"], s["cache_read"],
                              s["cache_write"], s["reasoning"], s["total"]),
                             tuple(row), key)
            self.assertEqual(s["cache"], s["cache_read"] + s["cache_write"])
        self.assertEqual(p["split"]["today"]["total"], p["total"])
        self.assertEqual(p["split"]["30d"]["total"], p["windows"]["days30"]["total"])

    def test_daily30_order_and_sum(self):
        self.seed3()
        p = json.loads(self.run_status("--json"))
        today = date.today()
        self.assertEqual(len(p["daily30"]), 30)
        self.assertEqual(p["daily30"][0]["day"],
                         (today - timedelta(days=29)).isoformat())
        self.assertEqual(p["daily30"][-1]["day"], today.isoformat())
        days = [r["day"] for r in p["daily30"]]
        self.assertEqual(days, sorted(days))  # oldest first, today last
        self.assertEqual(sum(r["total"] for r in p["daily30"]),
                         p["windows"]["days30"]["total"])
        self.assertEqual(len(p["daily7"]), 7)
        self.assertEqual(p["daily7"][-1]["day"], today.isoformat())

    def test_top_model_agent_and_share(self):
        self.seed3()
        p = json.loads(self.run_status("--json"))
        tm = p["records"]["top_model_today"]
        # grouped by (agent, model) the winner is hermes/mB (220), never
        # bare "hermes" — and not merged across agents.
        self.assertEqual((tm["agent"], tm["model"], tm["total"]),
                         ("hermes", "mB", 220))
        self.assertEqual(tm["share_pct"],
                         round(220 / p["total"] * 100, 1))
        self.assertEqual(p["records"]["record_day"],
                         {"day": (date.today() - timedelta(days=40)).isoformat(),
                          "total": 9999})
        # "(unknown)" is labelled in JSON model lists; agent names never
        # appear as a model value anywhere in the payload.
        for a in p["agents"]:
            for m in a["models"]:
                self.assertNotIn(m["model"], ("hermes", "opencode", "zcode"))
                self.assertNotEqual(m["model"], "(unknown)")
        self.assertTrue(any(m["model"] == "unknown (no model recorded)"
                            for a in p["agents"] for m in a["models"]))

    def test_burn_actual_last_60_minutes(self):
        self.seed3()
        p = json.loads(self.run_status("--json"))
        # minutes 0 and 59 included (hermes 165+220, opencode 68, zcode 33);
        # the 61-minute-old 9999 bucket is excluded. No extrapolation.
        self.assertEqual(p["burn"]["last60"], 165 + 220 + 68 + 33)
        self.assertEqual(p["burn"]["basis"], "minute_buckets")
        start, end = p["burn"]["window"].split("..")
        exp = self.cache.con.execute(
            "SELECT COALESCE(SUM(total),0) FROM usage_minute"
            " WHERE minute>=? AND minute<=?", (start, end)).fetchone()[0]
        self.assertEqual(p["burn"]["last60"], exp)
        self.assertTrue(p["last_scan"])
        self.assertFalse(p["stale"])


if __name__ == "__main__":
    unittest.main()
