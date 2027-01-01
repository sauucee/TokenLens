"""Discovery tests: fake HOME trees, found + missing reporting."""
import os
import unittest
from contextlib import chdir
from unittest.mock import patch

from tl import discover


class TestDiscover(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory(prefix="tokenlens-home-")
        self.addCleanup(self.tmp.cleanup)
        self.home = self.tmp.name

    def touch(self, rel):
        p = os.path.normpath(os.path.join(self.home, rel))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write("")
        return p

    def test_finds_all_sources(self):
        self.touch(".hermes/state.db")
        self.touch(".hermes/profiles/p1/state.db")
        self.touch(".zcode/cli/db/db.sqlite")
        self.touch(".local/share/opencode/opencode.db")
        self.touch(".local/share/opencode/opencode-.db")
        os.makedirs(os.path.join(self.home, ".config/opencode"), exist_ok=True)
        srcs = discover.all_sources(self.home)
        agents = [a for a, _ in srcs]
        self.assertEqual(agents.count("hermes"), 2)
        self.assertEqual(agents.count("zcode"), 1)
        self.assertEqual(agents.count("opencode"), 2)
        # order: hermes, zcode, opencode
        self.assertEqual(agents[:3], ["hermes", "hermes", "zcode"])

    def test_empty_home_reports_missing(self):
        srcs = discover.all_sources(self.home)
        self.assertEqual(srcs, [])
        missing = {a for a, _, _ in discover.expected_but_missing(self.home)}
        self.assertEqual(missing, {"hermes", "zcode", "opencode", "codex",
                                   "claude", "deepseek", "gemini", "qwen", "pi",
                                   "goose", "continue", "cline", "roo", "sdk"})

    def test_partial_home(self):
        self.touch(".hermes/state.db")
        self.assertEqual(discover.zcode_dbs(self.home), [])
        self.assertEqual(discover.opencode_dbs(self.home), [])
        self.assertEqual(len(discover.hermes_dbs(self.home)), 1)
        # hermes main DB found; only the (informational) profiles-glob note remains
        missing = {a for a, _, _ in discover.expected_but_missing(self.home)}
        self.assertEqual(missing, {"hermes", "zcode", "opencode", "codex",
                                   "claude", "deepseek", "gemini", "qwen", "pi",
                                   "goose", "continue", "cline", "roo", "sdk"})
        hermes_notes = [w for a, _, w in discover.expected_but_missing(self.home)
                        if a == "hermes"]
        self.assertEqual(hermes_notes, ["no profile DBs (glob empty)"])

    def test_deleted_profile_dir_ignored(self):
        self.touch(".hermes/state.db")
        # .deleted is a hidden dir; glob skips it, and the explicit guard
        # covers programs that enumerate it.
        self.touch(".hermes/profiles/.deleted/state.db")
        dbs = discover.hermes_dbs(self.home)
        self.assertEqual(len(dbs), 1)

    def test_home_with_brackets_is_literal(self):
        self.home = os.path.join(self.home, 'A [東京] #3')
        self.touch('.hermes/profiles/test/state.db')
        self.touch('.local/share/opencode/history.db')
        self.assertEqual([a for a, _ in discover.all_sources(self.home)], ['hermes', 'opencode'])
        missing = discover.expected_but_missing(self.home)
        self.assertFalse(any('no profile DBs' in reason for _, _, reason in missing))
        self.assertEqual(sum(agent == 'opencode' for agent, *_ in missing), 1)

    def test_finds_claude_parent_and_documented_subagents_only(self):
        parent = self.touch(".claude/projects/-enc/session-a.jsonl")
        child = self.touch(".claude/projects/-enc/session-a/subagents/agent-child.jsonl")
        self.touch(".claude/projects/-enc/.hidden.jsonl")
        self.touch(".claude/projects/-enc/memory/summary.jsonl")  # artifact subdir
        self.touch(".claude/projects/-enc/a1e7063e/notes.txt")    # unrelated
        self.touch(".claude/projects/-enc/session-a/subagents/notes.jsonl")
        self.touch(".claude/projects/-enc/session-a/tool-results/result.jsonl")
        files = discover.claude_files(self.home)
        self.assertEqual(set(files), {child, parent})

    def test_claude_config_override_and_isolated_homes(self):
        custom = self.touch('custom [config]/projects/-enc/session.jsonl')
        standard = self.touch('.claude/projects/-enc/session.jsonl')
        config = os.path.dirname(os.path.dirname(os.path.dirname(custom)))
        with patch.dict(os.environ, CLAUDE_CONFIG_DIR=config, TOKENLENS_HOME='',
                        HOME=self.home, USERPROFILE=self.home):
            self.assertEqual(discover.claude_files(), [custom])
            self.assertNotIn('claude', {a for a, *_ in discover.expected_but_missing()})
            self.assertEqual(discover.claude_files(self.home), [standard])
            os.environ['TOKENLENS_HOME'] = self.home
            self.assertEqual(discover.claude_files(), [standard])

    def test_claude_override_missing_diagnostics_use_same_root(self):
        config = os.path.join(self.home, 'empty [config]')
        with patch.dict(os.environ, CLAUDE_CONFIG_DIR=config, TOKENLENS_HOME='',
                        HOME=self.home, USERPROFILE=self.home):
            self.assertEqual(discover.claude_files(), [])
            notes = [(path, why) for agent, path, why in discover.expected_but_missing()
                     if agent == 'claude']
            self.assertEqual(len(notes), 1)
            self.assertTrue(notes[0][0].startswith(os.path.join(config, 'projects')))

    def test_claude_override_expands_tilde_and_relative_paths(self):
        custom = self.touch('config/projects/-enc/session.jsonl')
        # Windows runners may check out the repo and create temp homes on
        # different drives; relative config paths need a same-drive cwd.
        with chdir(self.home):
            for config in ('~/config', os.path.relpath(os.path.join(self.home, 'config'))):
                with self.subTest(config=config), patch.dict(
                        os.environ, CLAUDE_CONFIG_DIR=config, TOKENLENS_HOME='',
                        HOME=self.home, USERPROFILE=self.home):
                    self.assertEqual(discover.claude_files(), [custom])

    def test_finds_dsh_zstd_sessions(self):
        self.touch(".dsh/sessions/--home--/session-1/session.v4.jsonl.zstd")
        self.touch(".dsh/sessions/--home--/session-2/session.v4.jsonl.zstd")
        self.touch(".dsh/sessions/--home--/session-2/notes.json")       # not zstd
        self.touch(".dsh/sessions/--home--/session-2/session.v3.txt")   # wrong suffix
        files = discover.dsh_files(self.home)
        self.assertEqual(len(files), 2)
        self.assertTrue(all(f.endswith("session.v4.jsonl.zstd") for f in files))

    def test_all_sources_appends_claude_and_deepseek(self):
        self.touch(".hermes/state.db")
        self.touch(".codex/sessions/1.jsonl")
        self.touch(".claude/projects/-enc/session-a.jsonl")
        self.touch(".dsh/sessions/--home--/session-1/session.v4.jsonl.zstd")
        agents = [a for a, _ in discover.all_sources(self.home)]
        self.assertEqual(agents, ["hermes", "codex", "claude", "deepseek"])

    def test_empty_home_reports_new_sources_missing(self):
        missing = discover.expected_but_missing(self.home)
        by_agent = {}
        for agent, path, why in missing:
            by_agent.setdefault(agent, []).append((path, why))
        self.assertIn("claude", by_agent)
        self.assertIn("deepseek", by_agent)

    def test_partial_home_dsh_present_claude_missing(self):
        self.touch(".dsh/sessions/ws/sid/session.v4.jsonl.zstd")
        missing = {a for a, _, _ in discover.expected_but_missing(self.home)}
        self.assertIn("claude", missing)      # no ~/.claude in this home
        self.assertNotIn("deepseek", missing)  # zstd session found

    def test_opencode_db_override_and_home_isolation(self):
        custom = os.path.normpath(self.touch('other/custom.sqlite'))
        standard = os.path.normpath(self.touch('.local/share/opencode/opencode.db'))
        with patch.dict(os.environ, OPENCODE_DB=custom, TOKENLENS_HOME=''), \
                patch('os.path.expanduser', return_value=self.home):
            self.assertEqual(discover.opencode_dbs(), [custom])
            self.assertFalse(any(a == 'opencode' for a, *_ in discover.expected_but_missing()))
            self.assertEqual(discover.opencode_dbs(self.home), [standard])
            os.environ['OPENCODE_DB'] = 'opencode.db'
            self.assertEqual(discover.opencode_dbs(), [standard])
            os.environ['OPENCODE_DB'] = ':memory:'
            self.assertEqual(discover.opencode_dbs(), [])
            os.environ['TOKENLENS_HOME'] = self.home
            self.assertEqual(discover.opencode_dbs(), [standard])


if __name__ == "__main__":
    unittest.main()
