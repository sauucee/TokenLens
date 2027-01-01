# PR #1 integration review

Historical audit from January 1, 2027. [PR #1: Add Claude Code and DeepSeek Harness token history][pr] was inspected at revision `3fc34cbea318ae59facd0849c506d7cca9ac67f8`, based on `2d24da569b56a03746d91f448398e7594fb106df`. The findings and reproduction below describe that pinned revision.

The PR is now merged, and its runtime changes are delivered in [TokenLens 1.2.0](https://github.com/sauucee/TokenLens/releases/tag/v1.2.0). Both reproduced discovery omissions have been fixed: documented nested subagent transcripts are discovered, and `CLAUDE_CONFIG_DIR` is honored outside isolated homes. Added discovery and synthetic parent/subagent scan tests cover those changes. The accounting questions below remain validation items for additional formats and versions. See the [current integration inventory](integrations.md) for release test evidence and supported contracts.

## Reproduced discovery gaps

### Nested Claude subagent transcripts are omitted

The PR's [`claude_files()`][discovery] scans only `projects/*/*.jsonl`. Claude documents subagent transcripts at `projects/<project>/<sessionId>/subagents/agent-<agentId>.jsonl`, in the same format as parent transcripts. A synthetic parent transcript was discovered while its nested subagent transcript was omitted. Any usage available only in the omitted file cannot reach the scanner. See the [directory reference][directory] and [subagent history documentation][subagents].

Add the explicit subagent pattern alongside the parent pattern and correct the function's comment that subdirectories contain only compaction artifacts. Validate parent/child accounting and request identity with versioned transcript fixtures before declaring subagent usage complete. Avoid unrestricted recursive discovery: the directory also contains non-transcript files and retained transcript copies.

### `CLAUDE_CONFIG_DIR` is ignored

The same function always scans `<home>/.claude/projects`. Claude documents `CLAUDE_CONFIG_DIR` as relocating its personal configuration and session history. With that override set, the reproduction discovers the default-root fixture and misses the configured-root fixture. See the [directory reference][directory].

Resolve the override consistently in discovery and missing-source diagnostics. Follow TokenLens's existing Codex isolation rule: an explicit `home` argument or `TOKENLENS_HOME` must take precedence over inherited agent-specific overrides. Cover normal discovery, missing paths, literal glob characters, Windows path handling and isolated-home behavior.

## Reproduce against the audited PR

Use a checkout of the pinned revision above. From its root, run the following Python snippet. It imports only discovery code and creates temporary synthetic paths; it does not inspect personal transcripts. The assertions describe the audited omissions, so they should fail once those omissions are fixed.

```bash
python3 - <<'PY'
import importlib.util
import json
from pathlib import Path
import tempfile
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    'pr_discover', Path.cwd() / 'tl/discover.py')
discover = importlib.util.module_from_spec(spec)
spec.loader.exec_module(discover)

with tempfile.TemporaryDirectory(prefix='tokenlens-claude-review-') as temp:
    home = Path(temp) / 'home'
    project = home / '.claude/projects/-synthetic-project'
    parent = project / 'session-1.jsonl'
    subagent = project / 'session-1/subagents/agent-agent-1.jsonl'
    for path in (parent, subagent):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{}\n', encoding='utf-8')
    found = discover.claude_files(str(home))
    assert str(parent) in found, found
    assert str(subagent) not in found, found
    print(json.dumps({'scenario': 'nested subagent transcript',
                      'parent_discovered': True,
                      'subagent_discovered': False}))

    config = Path(temp) / 'custom-claude-config'
    custom = config / 'projects/-custom-project/session-2.jsonl'
    custom.parent.mkdir(parents=True)
    custom.write_text('{}\n', encoding='utf-8')
    with patch.dict(discover.os.environ,
                    {'CLAUDE_CONFIG_DIR': str(config)}, clear=True), \
         patch.object(discover.os.path, 'expanduser', return_value=str(home)):
        found = discover.claude_files()
    assert str(custom) not in found, found
    assert str(parent) in found, found
    print(json.dumps({'scenario': 'CLAUDE_CONFIG_DIR override',
                      'custom_transcript_discovered': False,
                      'default_home_transcript_discovered': True}))
PY
```

Both scenarios reproduced with exit code 0. Expected output:

```json
{"scenario": "nested subagent transcript", "parent_discovered": true, "subagent_discovered": false}
{"scenario": "CLAUDE_CONFIG_DIR override", "custom_transcript_discovered": false, "default_home_transcript_discovered": true}
```

## Accounting questions requiring fixtures

These are validation items, not reproduced accounting defects:

- The PR's [`scan_claude()`][collector] sums assistant `message.usage` without message-ID deduplication. Claude's [SDK cost documentation][costs] warns about repeated assistant IDs and placeholder per-step output. Verify the persisted CLI transcript contract independently; streamed SDK semantics alone do not prove that the PR double-counts or undercounts saved transcripts.
- Retained orphaned or superseded transcripts need an explicit inclusion and deduplication policy. Test overlapping requests, forks, resumes and subagent histories with versioned fixtures before broadening discovery.
- Establish which transcript records provide final output counters, model identity and timestamps across compaction and interrupted writes. Preserve unknown or incomplete usage rather than treating it as a measured zero.

## Test evidence and limits

The repository supplied to this audit is a source snapshot without usable Git metadata. A separate complete copy was made and the downloaded PR diff applied there. The binary `tools/icons/claude.png` change was excluded because the downloaded diff did not contain its payload; all textual changes were applied.

From that isolated PR copy:

```bash
python3 -m unittest discover -s tests -t .
```

Result: **246 tests, 42 skipped, no failures, exit code 0**. The synthetic discovery reproduction above also exited 0. GUI tests were not enabled; live Windows behavior and the PR's binary icon were not validated. No authenticated usage APIs or personal agent histories were used. Passing tests do not cover the two omissions reproduced above.

[pr]: https://github.com/sauucee/TokenLens/pull/1
[discovery]: https://github.com/sauucee/TokenLens/blob/3fc34cbea318ae59facd0849c506d7cca9ac67f8/tl/discover.py#L85-L92
[collector]: https://github.com/sauucee/TokenLens/blob/3fc34cbea318ae59facd0849c506d7cca9ac67f8/tl/collectors.py#L391
[directory]: https://code.claude.com/docs/en/claude-directory.md
[subagents]: https://code.claude.com/docs/en/sub-agents.md#resume-subagents
[costs]: https://code.claude.com/docs/en/agent-sdk/cost-tracking
