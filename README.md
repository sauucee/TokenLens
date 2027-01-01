# TokenLens

Track token usage across coding agents on your own computer. This source checkout reads Codex, Hermes, OpenCode, ZCode, Claude Code, DeepSeek Harness, Gemini CLI, Qwen Code, Pi, Goose, Continue, and supported Cline and Roo Code histories. See which models and sessions account for the most tokens, compare date ranges and export a CSV. Local collectors need no API key or account sign-in.

SDKs and custom harnesses can supply explicit [version 1 usage-event exports](docs/usage-import.md). See the [integration inventory](docs/integrations.md) for inspected formats, limits and future candidates. These additions are in the source checkout; the linked **1.1.0 downloads have not been rebuilt with them**.

**[Windows installer](https://github.com/sauucee/TokenLens/releases/download/v1.1.0/TokenLens-1.1.0-windows-x64-setup.exe)** · [Portable ZIP](https://github.com/sauucee/TokenLens/releases/download/v1.1.0/TokenLens-1.1.0-windows-x64.zip) · [Linux setup](#linux) · [Release notes and checksums](https://github.com/sauucee/TokenLens/releases/tag/v1.1.0)

![TokenLens showing a 30-day usage chart, agent totals, top models and token breakdown with sample data](docs/dashboard.png)

## Get started

### Windows 10 and 11 (x64)

Download one of the [Windows packages](https://github.com/sauucee/TokenLens/releases/tag/v1.1.0). Both include Python and GTK and run without administrator rights. **Version 1.1.0 is unsigned.** Windows may show an unknown publisher warning. [Check your download in PowerShell](install/windows/README.md#verify-the-packages) before opening it.

- **Install for your account** by running `TokenLens-1.1.0-windows-x64-setup.exe`. Open **TokenLens** from Start. **Start tray at sign-in** is optional and off by default.
- **Run without installing** by extracting `TokenLens-1.1.0-windows-x64.zip`. Keep the entire `TokenLens` folder together and open `TokenLens.exe`.

Open **Data sources** (Ctrl+I) to see which logs TokenLens found. The dashboard scans while open. To keep scanning every three minutes after you close it, choose **Start system tray** from the dashboard menu. Right-click the tray icon for usage by agent, **Scan now** or **Quit tray**.

See the [Windows guide](install/windows/README.md) for PowerShell commands, missing Codex usage, updates, removal and building from source.

### Linux

From a terminal with Git and Python 3.11 or newer, run the following commands. If you already have the repository, start with `./tokenlens doctor` in its directory.

    git clone https://github.com/sauucee/TokenLens.git
    cd TokenLens
    ./tokenlens doctor
    ./tokenlens scan
    ./tokenlens dashboard

The CLI and panel feed use Python’s standard library, except that DeepSeek compressed logs need Python's `compression.zstd` or the optional `zstandard` package. The desktop app also needs GTK 4.16+, libadwaita 1.6+, PyGObject and Pycairo with GI support. On Fedora the relevant packages are python3-gobject, python3-cairo, gtk4 and libadwaita. The program can use the system Python for the dashboard if your current interpreter lacks GTK bindings.

### Updates

This checkout adds **Check for updates…** to the dashboard menu. Choose it to compare your installed version with the latest stable public GitHub release. It checks only when requested and sends no usage records, logs or local source paths. The dialog shows both versions and offers no downgrade when the checkout is newer than the published release.

On Windows, the download action opens your browser for the installer or portable ZIP that matches your installation. You still close the dashboard, quit the tray and run the new installer, or unpack the ZIP into a fresh folder. Your per-user history and appearance settings stay in place. Store or provider-managed copies direct you to that provider for updates. See the [Windows update steps](install/windows/README.md#update-or-remove).

For a Linux Git checkout, copy the suggested command, close the dashboard, then run it in a terminal. It uses `git pull --ff-only` to update the checkout’s configured branch and reopens the dashboard. Keep the same checkout and its `.cache` directory to retain history. Resolve any local changes or Git errors before reopening with the updated code. A source copy without Git metadata directs you to the release instructions instead.

The published **1.1.0 downloads do not have this menu**. Existing users need one manual upgrade to a release containing it. These source changes have not yet been published in a new Windows release; the download links above still provide 1.1.0. TokenLens does not replace its own files or install updates automatically.

## Dashboard

**Overview** opens on the last 30 days. Choose Today, 7 days or 30 days, or use the calendar to set the end date. Dates use local time. Click the large token total to copy the exact number. The sidebar shows each agent’s usage in the selected period. Choose an agent to filter all three pages. On smaller windows, open the sidebar with the top-left button or Ctrl+B.

**Explore the timeline** with the pointer or arrow keys. Click a day or press Enter to see hourly totals. Alt+Up returns to your previous range. The activity calendar shows the most recent 13 calendar weeks for the selected agent. Pick a square to open that day, even if it’s outside the current chart.

Switch to stacked bars for usage by agent. Select a legend entry to isolate that agent. When a comparison is available, **Compare** adds the previous period as a dashed line. Hover over a point for exact numbers from both periods. Today’s comparison stops at the same local minute yesterday.

**Models and Sessions** support search and sorting across all matching rows. Select a column twice to reverse its order. On narrow windows, use the sort menu and the direction button beside it. Use the arrows below the table to browse 50 results at a time.

A session that uses multiple models counts once per agent. Sessions with no recorded tokens are excluded. Open a model and choose **View sessions** to see just its contribution to each session. Remove the model filter to return to full session totals for that agent.

Session details show the full ID and the recorded activity count. Most collectors count recorded requests; Hermes counts ledger batches, OpenCode counts updates observed by TokenLens, and Cline/Roo count retained accounting records, which can include aggregates. These units differ across agents. When only one model is active, Overview shows its busiest sessions.

**Copy summary** and **Export CSV** use the selected dates, agent and exact model filter. Each CSV row represents a session and model, including the full session ID. Search text only narrows the on-screen list. Choose System, Light or Dark from the menu. TokenLens saves this preference in `tokenlens/appearance` under the Linux user configuration directory or in `%LOCALAPPDATA%\TokenLens\appearance` on Windows.

**Data sources** shows the paths, scan results and any errors. Select **Scan now** to collect changes immediately. **Full rescan** checks every source again while retaining OpenCode’s cumulative baselines.

| Shortcut | Action |
| --- | --- |
| Ctrl+1, Ctrl+2, Ctrl+3 | Overview, Models, Sessions |
| Ctrl+B | Show or hide the sidebar |
| Ctrl+F | Find a model or session |
| Ctrl+T | Show today |
| Alt+Left, Alt+Right | Previous or next period |
| Alt+Up | Return from a chart drill-down |
| Arrow keys, Home, End | Inspect the focused chart or activity calendar |
| Enter, Escape | Open the selected day or clear the chart selection |
| Ctrl+R or F5 | Scan now |
| Ctrl+I | Inspect data sources |
| Ctrl+Shift+C | Copy summary |
| Ctrl+W or Ctrl+Q | Close the dashboard |

## GNOME integration

The panel uses the Argos GNOME Shell extension. Install and enable Argos separately if it is absent. Its extension ID is argos@pew.worldwidemann.com. The dashboard and CLI work independently of Argos.

    python3 install/integrate.py --dry-run
    python3 install/integrate.py
    systemctl --user daemon-reload
    systemctl --user enable --now tokenlens-scan.timer
    systemctl --user start tokenlens-scan.service

The installer writes a launcher, named icons, a user service and timer, and the Argos plugin. It honors XDG_CONFIG_HOME and XDG_DATA_HOME. The default paths are under ~/.config and ~/.local/share. These files point to this checkout. Re-run the installer and reload the user service manager if you move it.

The timer checks sources every three minutes. The panel reads the cache every minute and on opening. The dashboard checks the cache every minute. If the timer is absent or stops updating the cache, an open dashboard scans after four minutes without an update. It also picks up newly discovered sources. Select **Scan now** in either place for an immediate scan.

The panel shows today’s total, the last 60 minute buckets, session count, and usage by agent. Expand the 7-day and 30-day rows for longer ranges. Select an agent to open that period in the existing dashboard window. Argos adds an edit-plugin shortcut at the bottom.

The dashboard reads the selected period on a worker thread and exits when you close its window. It defaults to GTK’s Cairo renderer to keep memory use low and respects an existing GSK_RENDERER setting. To try hardware acceleration on a high-resolution display, run `GSK_RENDERER=vulkan ./tokenlens dashboard` after closing the current window.

The scanner and panel command exit after each run. The scheduled scanner runs at lower CPU priority with a 128 MiB memory limit. Hermes and ZCode scans process 2,000 rows at a time. OpenCode checks each session against its saved counters and skips writes for unchanged sessions. To check the most recent scheduled scan on your computer, run the following command.

    systemctl --user show tokenlens-scan.service -p Result -p MemoryPeak -p CPUUsageNSec

## What the counts mean

On Windows, `~` means `%USERPROFILE%`. The table summarizes this checkout's supported contracts; the linked collector notes document exact format and discovery limits. A custom `CODEX_HOME` points to the folder containing `sessions` or `archived_sessions`. Set `OPENCODE_DB` to select a specific OpenCode database.

| Agent | Local source | Accounting |
| --- | --- | --- |
| Codex | ~/.codex/sessions and ~/.codex/archived_sessions, or CODEX_HOME | Count new usage in token_count snapshots. Cache reads and writes belong to input. Reasoning belongs to output. |
| Hermes | ~/.hermes/state.db and profiles/*/state.db | Sum usage ledger batches at their last recorded timestamp. Input already excludes the cache. |
| OpenCode | *.db under ~/.local/share/opencode and ~/.config/opencode | Attribute initial counters to session creation and later increases to the update time. Reasoning is separate and included once. Earlier event times are unavailable. |
| ZCode | ~/.zcode/cli/db/db.sqlite | Subtract cache reads from gross input before displaying fresh input. Use the request start time for the chart. |
| Claude Code | ~/.claude/projects, or CLAUDE_CONFIG_DIR | Assistant usage from parent and documented nested subagent transcripts. [PR review and remaining accounting questions](docs/pr-1-review.md). |
| DeepSeek Harness | ~/.dsh/sessions/*/*/session.v*.jsonl.zstd | Recorded usage from compressed session logs; requires a Zstandard reader. |
| Gemini CLI | ~/.gemini/tmp/*/chats, including nested subagents | Replay current JSONL or legacy JSON and count surviving conversation usage. [Contract](docs/gemini-qwen-collectors.md). |
| Qwen Code | ~/.qwen/projects/*/chats, QWEN_RUNTIME_DIR or QWEN_HOME | Deduplicate persisted request identities and normalize reasoning using branch provider context. [Contract](docs/gemini-qwen-collectors.md). |
| Pi | ~/.pi/agent/sessions, environment override or global sessionDir | Include assistant, compaction and branch-summary usage; deduplicate copied fork entries within the selected directory. [Contract](docs/pi-goose-collectors.md). |
| Goose | XDG data directory, Windows app data or GOOSE_PATH_ROOT | Read usage_ledger only; older databases without it are unsupported. [Contract](docs/pi-goose-collectors.md). |
| Continue | ~/.continue/dev_data/0.2.0/tokensGenerated.jsonl, or CONTINUE_GLOBAL_DIR | Timed schema 0.2.0 events; session and separate cache/reasoning details are unavailable. [Editor contracts](docs/editor-integrations.md). |
| Cline | Supported editor globalStorage/saoudrizwan.claude-dev/tasks | Saved classic ui_messages.json only; newer SDK session stores are unsupported. [Editor contracts](docs/editor-integrations.md). |
| Roo Code | Supported editor globalStorage/rooveterinaryinc.roo-cline/tasks | Cache-free ui_messages.json requests only. Cached histories are rejected because their input conventions are ambiguous. [Editor contracts](docs/editor-integrations.md). |
| SDK / custom | TokenLens imports directory, or TOKENLENS_IMPORT_DIR | Explicit final request events from SDK/custom exporters; no automatic SDK instrumentation. [Export schema](docs/usage-import.md). |

The four breakdown categories add to the total. Output includes reasoning in the overview. The detail view and CSV preserve the individual counters from each source. A current-day comparison uses yesterday through the same local minute. Historical and multi-day ranges compare with the preceding calendar period.

Unavailable detail cannot be reconstructed. New collectors report partial-counter anomalies; observed provider totals are retained separately where supported rather than allocated to guessed categories. Some editor aggregates have no request timestamp: their counters use day `(unknown)` and are excluded from date-filtered charts, hourly/minute activity and date coverage. Run `doctor` and inspect source errors before interpreting incomplete history.

Codex usage reflects available local rollout records. Remote-only work, deleted logs and sessions without token events cannot be reconstructed. These numbers measure recorded tokens and do not estimate plan allowance, billing or time remaining. A scan follows moves between active and archived directories and excludes inherited usage from forks and resumed subagents.

TokenLens skips unchanged Codex files and normally reads just the added records in growing logs. It saves the last counters, model, file size and a fingerprint to resume. If you manually edit earlier lines inside a log, use **Full rescan** to rebuild its history. The doctor command checks file metadata, while normal panel and dashboard refreshes leave the rollout directories alone.

Agent databases are opened read-only. TokenLens stores counters, local times, source paths, session IDs and model names. It does not save conversations or tool output. Linux uses `.cache/tokenlens.db` beside the program. On Windows, both packages use `%LOCALAPPDATA%\TokenLens\tokenlens.db`. `TOKENLENS_CACHE` selects another cache. `TOKENLENS_HOME` selects an isolated source home and suppresses inherited per-source environment overrides. Pi settings are read only inside that selected home. Use a separate cache when testing with another home.

## CLI and troubleshooting

On Windows, open PowerShell in the app folder and use `.\tokenlens-cli.exe` in place of `./tokenlens`. The Argos feed and systemd commands are for Linux.

    ./tokenlens today --date 2026-12-23
    ./tokenlens sessions --limit 20
    ./tokenlens dashboard --days 7 --agent codex
    ./tokenlens status --json
    ./tokenlens status --json --details --days 7 --end 2026-12-23
    ./tokenlens status --argos
    ./tokenlens dashboard --check
    ./tokenlens audit
    ./tokenlens import usage.jsonl

`import` validates and installs a metadata-only export, then scans it. Repeated `(harness, event_id)` identities are counted once; conflicting duplicates reject the import. Use the [export contract](docs/usage-import.md) when writing an SDK adapter, and avoid exporting calls already covered by a native collector.

If numbers look old, check **Data sources** or run ./tokenlens doctor. A failed scan retains the previous good snapshot. A missing source remains visible so that saved history can be distinguished from current data. After restoring access, run ./tokenlens scan --force. The audit checks counter identities and compares daily usage to hour and minute buckets. Missing historical OpenCode event times may be unrecoverable for sessions that grew before time tracking was enabled.

    systemctl --user status tokenlens-scan.timer tokenlens-scan.service
    gnome-extensions info argos@pew.worldwidemann.com

## Tests

    python3 -m unittest discover -s tests -t .
    TOKENLENS_TEST_GUI=1 xvfb-run -a python3 -m unittest discover -s tests -t .

The GUI tests use synthetic usage. The optional icon rebuild tool uses Pillow. See FINDINGS.md for accounting details and PROOF.md for the original three-source SQL comparison.

## Code signing policy

The [Windows 1.1.0 downloads](https://github.com/sauucee/TokenLens/releases/tag/v1.1.0) are unsigned. [Check your file in PowerShell](install/windows/README.md#verify-the-packages) before opening it.

For newer builds, the Windows workflow records [signed build attestations](install/windows/README.md#verify-a-newer-github-build) for the installer, ZIP and checksums after the tests pass. These records let you check the source commit and workflow that produced a file. Windows uses a separate publisher signature for its trust prompts.

## License

TokenLens is available under the [MIT License](LICENSE). You can use, modify and redistribute the code. Keep the copyright and permission notices with copies or substantial portions of it.

Bundled libraries and third-party logos retain their own terms. The Windows packages list runtime dependencies in `THIRD-PARTY.txt` and include their license texts under `runtime/share/licenses`. The [agent icon sources](tl/icons.py) are documented separately.
