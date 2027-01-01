# TokenLens for Windows

Use the x64 installer or portable ZIP on Windows 10 or 11. Both include the dashboard, notification area icon, CLI and their Python and GTK runtime. You can use them without administrator rights, WSL or a separate Python installation.

## Verify the packages

**Version 1.1.0 is unsigned.** Windows may show an unknown publisher warning. Open PowerShell in your download folder and paste the block for your file before running setup or extracting the ZIP. You only need the file you downloaded.

**[Installer](https://github.com/sauucee/TokenLens/releases/download/v1.1.0/TokenLens-1.1.0-windows-x64-setup.exe)**

```powershell
if ((Get-FileHash -LiteralPath '.\TokenLens-1.1.0-windows-x64-setup.exe' -Algorithm SHA256 -ErrorAction Stop).Hash -ne
    'fa3671db8d8336609a16cdbb152774f9dac1e4ab50e7f3af7cf02559374cfcdf') {
    throw 'Installer checksum mismatch. Do not open this file.'
} else {
    'Installer matches TokenLens 1.1.0.'
}
```

**[Portable ZIP](https://github.com/sauucee/TokenLens/releases/download/v1.1.0/TokenLens-1.1.0-windows-x64.zip)**

```powershell
if ((Get-FileHash -LiteralPath '.\TokenLens-1.1.0-windows-x64.zip' -Algorithm SHA256 -ErrorAction Stop).Hash -ne
    '4e15a4fa69bc69da1d27694a75d0aea33b146f4658b52ccf33cf05cd6aea6ec8') {
    throw 'ZIP checksum mismatch. Do not extract this file.'
} else {
    'ZIP matches TokenLens 1.1.0.'
}
```

If the check fails, stop and download a fresh copy from the [1.1.0 release](https://github.com/sauucee/TokenLens/releases/tag/v1.1.0). A match confirms the file has the same SHA-256 hash as the [original Windows build](https://github.com/sauucee/TokenLens/actions/runs/52153194717). It cannot verify the publisher’s identity. The same hashes are in [SHA256SUMS](https://github.com/sauucee/TokenLens/releases/download/v1.1.0/SHA256SUMS).

## Install or unpack

- **Installer** — Run `TokenLens-1.1.0-windows-x64-setup.exe`. Setup installs to `%LOCALAPPDATA%\Programs\TokenLens` for the current user and adds **TokenLens** and **TokenLens Tray** to Start. Select **Start tray at sign-in** if you want background scans after signing in. This option starts off unchecked.
- **Portable ZIP** — Extract `TokenLens-1.1.0-windows-x64.zip` into a fresh folder. Open `TokenLens\TokenLens.exe`. Keep `runtime` and the other files beside the executables. The portable package uses the same per-user data folder as the installer.

Open **Data sources** (Ctrl+I) to review detected sources and the last scan. The dashboard checks for changes while open. For usage in the notification area, choose **Start system tray** in its menu. Click the icon to open the dashboard. Right-click for today's usage, the last seven or 30 days, individual agents and **Scan now**. Selecting a period or agent opens that view in the dashboard.

The tray scans on startup and every three minutes. Closing the dashboard leaves the tray running. Choose **Quit tray** to stop it. When both are closed, TokenLens schedules no further scans.

## PowerShell commands

For an installed copy, run `Set-Location "$env:LOCALAPPDATA\Programs\TokenLens"`. For a portable copy, open PowerShell in the extracted folder that contains `tokenlens-cli.exe`.

```powershell
.\tokenlens-cli.exe doctor
.\tokenlens-cli.exe scan
.\tokenlens-cli.exe status --json
.\tokenlens-cli.exe dashboard --days 7 --agent codex
.\tokenlens-cli.exe audit
```

If the dashboard fails to open, run `.\tokenlens-cli.exe dashboard` to see the error. If the runtime is missing, extract the complete ZIP again or rerun setup.

### Missing Codex usage

1. Check **Data sources** or `.\tokenlens-cli.exe doctor`. By default TokenLens looks in `%USERPROFILE%\.codex\sessions` and `%USERPROFILE%\.codex\archived_sessions`. A separate Windows account or WSL distribution can have a different home folder.
2. If your logs live elsewhere, close the dashboard and quit the tray. Set `CODEX_HOME` to the parent of `sessions` or `archived_sessions` and run the commands below from the same PowerShell window. Replace the sample folder with your own. An explicit `TOKENLENS_HOME` takes precedence over `CODEX_HOME`.
3. Check the date range and agent filter. Only local logs containing token counts can contribute usage. See [how TokenLens counts tokens](../../README.md#what-the-counts-mean).

```powershell
$env:CODEX_HOME = 'D:\Agent data\.codex'
.\tokenlens-cli.exe doctor
.\tokenlens-cli.exe scan --force
.\TokenLens.exe
```

This setting applies to programs launched from that PowerShell session. For Start menu launches, set `CODEX_HOME` in your Windows user environment and restart the app and tray after the change takes effect.

## Update or remove

This source checkout adds **Check for updates…** to the dashboard menu. It shows the installed version and checks the latest stable public GitHub release only when you select it. No usage records, logs or local source paths are sent. When this copy is newer than the release, it reports that instead of offering a downgrade.

For an installed copy, the download action opens the published installer in your browser; a portable copy opens the portable ZIP. A missing matching package directs you to the release page. TokenLens does not download in the background, replace its files or run setup for you. Store or provider-managed copies instead direct you to update through the supplying Store or provider.

Close the dashboard, choose **Quit tray** and let any scan finish. Run the new installer to upgrade. Setup remembers the existing sign-in shortcut. To update a portable copy, unpack the new version into a fresh folder.

The published **1.1.0 packages do not include the update menu**. Users of 1.1.0 need to download and install a newer release manually once to gain it. No new release containing this feature has been published yet; the links and checksums in this guide remain for 1.1.0. Verify a newer package against that release’s own checksums and [build attestation](#verify-a-newer-github-build), rather than the 1.1.0 hashes above.

To uninstall, open **Settings → Apps**, find **TokenLens** and choose **Uninstall**. For a portable copy, remove the unpacked folder. Both approaches keep `%LOCALAPPDATA%\TokenLens\tokenlens.db` and `%LOCALAPPDATA%\TokenLens\appearance`. The cache can contain history that is no longer available in the original logs.

For unattended installation, pass `/S` to setup. Add `/TRAYSTARTUP` to enable the sign-in shortcut. Silent setup returns exit code 32 when the app is in use. Close it and retry.

## Build on Linux

Use Python 3.14 or newer, `glib-compile-schemas`, NSIS (`makensis`) and the x64 MinGW-w64 cross-tools (`x86_64-w64-mingw32-gcc`, `x86_64-w64-mingw32-windres` and `x86_64-w64-mingw32-objdump`). On Ubuntu, install the build tools below and ensure `python3` points to a suitable Python interpreter. Run the build from the repository root.

```sh
sudo apt-get install gcc-mingw-w64-x86-64 binutils-mingw-w64-x86-64 nsis libglib2.0-bin
python3 --version
python3 install/windows/build.py --output dist
(cd dist && sha256sum --check SHA256SUMS)
```

The build writes the ZIP, setup program and checksum manifest to `dist`. Add `--packages /path/to/cache` to reuse a directory of downloaded runtime packages.

### Test on Windows

Use a clean, disposable Windows account with a separate Python installation. Copy the three build outputs into `dist` under the checkout. Compare the hashes with that build’s `SHA256SUMS` before running the tests. A rebuild can have different hashes from the published release.

The installer test creates and removes a real per-user installation, Start menu entries, a startup shortcut and registry entries. It refuses to run if it finds an existing installation or data directory.

```powershell
python -m pip install --only-binary=:all: Pillow
python -m unittest discover -s tests -t .
python tests/windows_installer.py .\dist\TokenLens-1.1.0-windows-x64-setup.exe
Expand-Archive .\dist\TokenLens-1.1.0-windows-x64.zip -DestinationPath .\dist
python tests/windows_bundle.py .\dist\TokenLens
```

The bundle test uses synthetic Codex records and a temporary profile. It opens the packaged dashboard and tray, checks that repeat launches reuse the existing windows, and verifies incremental scans and totals.

## Verify a newer GitHub build

The published v1.1.0 release predates build attestations. Use the [checks above](#verify-the-packages) for that release.

For subsequent pushes to `main` or a version tag, the [Windows workflow](../../.github/workflows/windows.yml) signs a record of the ZIP, installer and checksum file after the Windows tests pass. The record links those exact bytes to the workflow, Git ref and source commit. Windows still needs a trusted publisher signature to identify the publisher of an EXE.

To check a newer download with the [GitHub CLI](https://cli.github.com/manual/gh_attestation_verify), supply the file and the release tag you expect. For an Actions build from `main`, use `refs/heads/main` as the ref and pass `--source-digest` with the full commit ID from the run.

```powershell
$file = Read-Host 'Path to the downloaded file'
$tag = Read-Host 'Release tag including v'
gh attestation verify $file --repo sauucee/TokenLens `
  --signer-workflow sauucee/TokenLens/.github/workflows/windows.yml `
  --source-ref "refs/tags/$tag" --deny-self-hosted-runners
```

## Prepare a Microsoft Store submission

The Store route is optional. Microsoft signs [MSIX packages distributed through the Store](https://learn.microsoft.com/windows/apps/package-and-deploy/code-signing-options) after certification. This does not sign downloads on GitHub. Eligible individual developers can [register for free](https://learn.microsoft.com/windows/apps/publish/faq/get-started-with-the-microsoft-store). Check availability for your account and region before enrolling.

1. Complete the publisher identity check and reserve the app name in Partner Center. Under **Product management → Product identity**, copy the values exactly.
2. In the GitHub repository, add the following **Actions variables**. They appear in the package manifest and may be visible to anyone with access to the public workflow. No certificate, password or Store access token is required.

   | Variable | Partner Center value |
   | --- | --- |
   | `STORE_IDENTITY_NAME` | Package/Identity/Name |
   | `STORE_PUBLISHER` | Package/Identity/Publisher, including `CN=` |
   | `STORE_PUBLISHER_DISPLAY_NAME` | Package/Properties/PublisherDisplayName |
   | `STORE_DISPLAY_NAME` | Reserved app name, defaults to TokenLens |

3. Open **Actions → Windows → Run workflow** on the reviewed revision. Select **Prepare a Microsoft Store submission**. When it passes, download the separate `TokenLens-store-submission` artifact within seven days. Extract the unsigned `TokenLens.msix` for Partner Center. The workflow never submits or publishes it.
4. Review the listing, privacy disclosures and package in Partner Center. Explain the `runFullTrust` capability during certification. TokenLens uses a Win32 desktop app and tray to read the current user’s local agent logs and databases and to write a usage cache. It runs without administrator privileges.

For a local build on Windows, install the Windows SDK and Pillow. Extract the verified ZIP for the matching source version into an empty `dist` folder and set the same identity values as environment variables. From the repository root, run the command below. Use a new output filename for each attempt.

```powershell
python install/windows/msix.py --app dist/TokenLens --output dist/TokenLens.msix `
  --identity-name "$env:STORE_IDENTITY_NAME" --publisher "$env:STORE_PUBLISHER" `
  --publisher-display-name "$env:STORE_PUBLISHER_DISPLAY_NAME"
```

Add `--display-name` if the reserved name differs from TokenLens. The package targets Windows 10 build 19041 or later on x64. It exposes `tokenlens-cli.exe` as an app execution alias. Start the tray from the dashboard menu. Windows may isolate and remove newly created [packaged app data](https://learn.microsoft.com/windows/msix/desktop/desktop-to-uwp-behind-the-scenes) on uninstall. Export any history you need to keep first.
