"""Locate agent databases and the Codex rollout root without reading logs."""
import glob
import os


def _home(home=None):
    return home or os.environ.get("TOKENLENS_HOME") or os.path.expanduser("~")


def windows_data_dir():
    """Keep per-user state outside the program, including portable installs."""
    base = os.getenv('LOCALAPPDATA') or os.path.join(os.path.expanduser('~'), 'AppData', 'Local')
    return os.path.abspath(os.path.join(base, 'TokenLens'))


def resolve_windows_paths(env):
    """Resolve overrides before the dashboard, tray or scanner changes cwd."""
    # OPENCODE_DB is relative to OpenCode's data folder, never the launch folder.
    for key in ('LOCALAPPDATA', 'TOKENLENS_HOME', 'TOKENLENS_CACHE', 'CODEX_HOME',
                'CLAUDE_CONFIG_DIR', 'TOKENLENS_IMPORT_DIR',
                'QWEN_HOME', 'QWEN_RUNTIME_DIR', 'PI_CODING_AGENT_DIR',
                'PI_CODING_AGENT_SESSION_DIR', 'GOOSE_PATH_ROOT',
                'CONTINUE_GLOBAL_DIR', 'TOKENLENS_CLINE_DIR', 'TOKENLENS_ROO_DIR'):
        value = env.get(key)
        if not value or (key == 'TOKENLENS_CACHE' and value == ':memory:'):
            continue
        # Goose ignores relative roots. Resolving one here would enable an
        # override that the application itself does not use.
        if key == 'GOOSE_PATH_ROOT' and not os.path.isabs(value):
            continue
        path = os.path.abspath(os.path.expanduser(value))
        if path != value:
            env[key] = path


def _dedup(paths):
    seen = set()
    out = []
    for p in paths:
        rp = os.path.normcase(os.path.realpath(p))
        if rp not in seen:
            seen.add(rp)
            out.append(p)
    return out


def _profiles(home):
    directory = os.path.join(home, '.hermes', 'profiles')
    # A user's profile directory may itself contain literal brackets.
    return sorted(glob.glob(os.path.join(glob.escape(directory), '*', 'state.db')))


def hermes_dbs(home=None):
    """~/.hermes/state.db plus any profile DBs (hidden/.deleted dirs skipped)."""
    home = _home(home)
    out = []
    main = os.path.join(home, ".hermes", "state.db")
    if os.path.exists(main):
        out.append(main)
    out.extend(_profiles(home))  # glob's * excludes hidden profiles, including .deleted
    return _dedup(out)


def zcode_dbs(home=None):
    home = _home(home)
    p = os.path.join(home, ".zcode", "cli", "db", "db.sqlite")
    return [p] if os.path.exists(p) else []


def _opencode(home):
    """Return both detected files and missing locations for doctor."""
    override = os.getenv('OPENCODE_DB') if not home and not os.getenv('TOKENLENS_HOME') else None
    root = _home(home)
    data = os.path.join(root, '.local', 'share', 'opencode')
    if override:
        if override == ':memory:':
            return [], [('opencode', override, 'in-memory database')]
        path = os.path.abspath(os.path.join(data, override))
        return ([path], []) if os.path.isfile(path) else ([], [('opencode', path, 'not found')])
    found, missing = [], []
    for directory in (data, os.path.join(root, '.config', 'opencode')):
        paths = sorted(glob.glob(os.path.join(glob.escape(directory), '*.db')))
        found.extend(paths)
        if not paths:
            missing.append(('opencode', os.path.join(directory, '*.db'), 'no DB files'))
    return _dedup(found), missing


def opencode_dbs(home=None):
    return _opencode(home)[0]


def claude_home(home=None):
    """Honor Claude's config override unless TokenLens isolates the home."""
    if not home and not os.environ.get('TOKENLENS_HOME') and os.getenv('CLAUDE_CONFIG_DIR'):
        return os.path.abspath(os.path.expanduser(os.environ['CLAUDE_CONFIG_DIR']))
    return os.path.join(_home(home), '.claude')


def claude_files(home=None):
    """Find project transcripts and Claude's documented subagent transcripts.

    Restrict nested discovery to the subagents layout so memory, tool results,
    and other JSONL artifacts cannot be mistaken for usage transcripts.
    """
    root = glob.escape(os.path.join(claude_home(home), 'projects'))
    paths = glob.glob(os.path.join(root, '*', '*.jsonl'))
    paths += glob.glob(os.path.join(root, '*', '*', 'subagents', 'agent-*.jsonl'))
    return _dedup(sorted(paths))


def dsh_files(home=None):
    """DeepSeek Harness sessions: one zstd frame per session directory."""
    root = os.path.join(_home(home), '.dsh', 'sessions')
    return sorted(glob.glob(os.path.join(glob.escape(root), '*', '*',
                                         'session.v*.jsonl.zstd')))


def codex_home(home=None):
    # An explicitly isolated home (including tests) must never leak into the
    # user's real Codex data via an inherited environment variable.
    if not home and not os.environ.get('TOKENLENS_HOME') and os.getenv('CODEX_HOME'):
        return os.path.abspath(os.path.expanduser(os.environ['CODEX_HOME']))
    return os.path.join(_home(home), '.codex')


def has_rollout_dirs(root):
    return any(os.path.isdir(os.path.join(root, subdir))
               for subdir in ('sessions', 'archived_sessions'))


def all_sources(home=None, *, read_settings=True):
    """[(agent, path), ...]; read_settings=False keeps status stat-only."""
    srcs = [("hermes", p) for p in hermes_dbs(home)]
    srcs += [("zcode", p) for p in zcode_dbs(home)]
    srcs += [("opencode", p) for p in opencode_dbs(home)]
    root = codex_home(home)
    if has_rollout_dirs(root):
        srcs.append(('codex', root))
    srcs += [("claude", p) for p in claude_files(home)]
    srcs += [("deepseek", p) for p in dsh_files(home)]
    from . import gemini, qwen, pi, goose, editors, usage_import
    for agent, module in (('gemini', gemini), ('qwen', qwen),
                          ('pi', pi), ('goose', goose)):
        paths = module.discover(home, read_settings=read_settings) if agent == 'pi' else module.discover(home)
        srcs.extend((agent, path) for path in paths)
    for module in (editors, usage_import):
        srcs.extend(module.discover(home))
    if os.name == 'nt':
        # SQLite keys are case sensitive. Ask Windows for the actual spelling
        # so drive letter changes and directory aliases keep one history.
        return [(agent, os.path.realpath(path)) for agent, path in srcs]
    return srcs


def expected_but_missing(home=None):
    """Canonical paths that were NOT found (informational, for doctor)."""
    original_home = home
    root = codex_home(home)
    _, missing_opencode = _opencode(home)
    claude_root = os.path.join(claude_home(home), 'projects')
    found_claude = claude_files(home)
    home = _home(home)
    out = []
    if not has_rollout_dirs(root):
        out.append(('codex', root, 'no sessions or archived_sessions directory'))
    hmain = os.path.join(home, ".hermes", "state.db")
    if not os.path.exists(hmain):
        out.append(("hermes", hmain, "not found"))
    if not _profiles(home):
        out.append(("hermes", os.path.join(home, ".hermes", "profiles", "*", "state.db"),
                    "no profile DBs (glob empty)"))
    z = os.path.join(home, ".zcode", "cli", "db", "db.sqlite")
    if not os.path.exists(z):
        out.append(("zcode", z, "not found"))
    out.extend(missing_opencode)
    if not found_claude:
        out.append(("claude", os.path.join(claude_root, "*", "*.jsonl"),
                    "no transcript files"))
    dsh_root = os.path.join(home, ".dsh", "sessions")
    if not dsh_files(home):
        out.append(("deepseek", os.path.join(dsh_root, "*", "*",
                                             "session.v*.jsonl.zstd"),
                    "no zstd session files"))
    from . import gemini, qwen, pi, goose, editors, usage_import
    for module in (gemini, qwen, pi, goose, editors, usage_import):
        out.extend(module.missing(original_home))
    return out
