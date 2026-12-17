# ASOgenic

ASOgenic is an open-source, local Model Context Protocol (MCP) server for App
Store Connect and App Store Optimization workflows. It runs as a local stdio
process under your AI client and uses only the App Store Connect credentials
you provide on your machine.

It supports practical work such as inspecting apps, researching listings,
preparing metadata, managing releases, working with screenshots and previews,
and checking post-launch readiness.

> ASOgenic is not affiliated with Apple. Review every proposed App Store
> change before it is submitted or published.

## Choose your setup

Use this repository when you want to run ASOgenic as a local MCP server and
keep your App Store Connect API key on your own machine.

Prefer a managed setup? Visit [asogenic.com](https://asogenic.com/) for the
hosted ASOgenic experience.

## Requirements

- Python 3.11 or later and Git
- [uv](https://docs.astral.sh/uv/getting-started/installation/) (provides `uvx` for automatic updates; optional for a fixed installation)
- An App Store Connect API key with access appropriate for the actions you
  intend to take
- Your key ID, issuer ID, and the path to the downloaded `.p8` private-key
  file

Keep the `.p8` file outside this repository. Do not commit it, paste it into
an issue, or share it with an AI agent.

## Install from source

macOS and Linux:

```sh
git clone https://github.com/61403/ASOgenic.git
cd ASOgenic
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install .
```

Windows PowerShell (no activation required):

```powershell
git clone https://github.com/61403/ASOgenic.git
Set-Location ASOgenic
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install .
```

The selected Python must be 3.11 or newer. The Windows server executable is
`.\.venv\Scripts\asogenic-local.exe`. The macOS/Linux shell commands in the
manual client examples below use Unix paths and line continuations; on Windows,
use guided setup or the client's settings UI with Windows paths instead.

## Workflow guidance

Research and source optimization return a `pool_ref`. Pass it to
`asogenic_assemble_locale` or `asogenic_list_brand_candidates` to reuse the
signed pool. Alternatively, pass the complete signed pool unchanged. References
are scoped to the workspace and may expire or be evicted; run research again
if a reference is unavailable.

App lookup accepts either a bundle identifier or a numeric App Store ID.
Publishing requires an approved session for the same app, platform, and version.
Hosted media uploads require a staged upload ID where supported, or Base64
within the request limit. Local file paths are available in the local server.

## Updates

With `uvx` on the MCP client's PATH, ASOgenic checks GitHub's latest published
stable release when the client starts the server. If that release has a newer
numeric `vX.Y.Z` tag, it prepares the tagged source in uv's isolated cache and
starts it for that session. Already-running servers are not interrupted.
Drafts, prereleases and releases without numeric tags are ignored. Release tags
must match the package version. A stable GitHub Release must actually be published
before this can deliver updates; pushing to `main` alone does not trigger one.

If `uvx` is missing, the network or GitHub is unavailable, or installation fails,
the server starts the copy installed in the virtual environment. That fallback may
be older than a release used in an earlier session. Update checks use GitHub and
can delay startup; no App Store Connect credentials are passed to the installation
subprocess. The started server still receives its normal credentials. Set
`ASOGENIC_AUTO_UPDATE=0` in the MCP server environment to keep the installed copy
and disable update checks. To pin a specific release, install that release into
the virtual environment and disable auto-updates. Updating the launcher itself
requires a manual reinstall.

### Upgrade an existing installation

Users on 1.5.4 or 1.5.5 need a one-time manual reinstall to get the corrected
updater. From a clean source checkout on its tracking branch, on macOS or Linux:

```sh
git pull --ff-only
.venv/bin/python -m pip install .
```

In Windows PowerShell, from the checkout:

```powershell
git pull --ff-only
.\.venv\Scripts\python.exe -m pip install .
```

If Git refuses the pull, resolve local changes or branch state first. Restart the
client or reload MCP, and call `asogenic_list_capabilities` in a new session to
inspect the running version. Existing guided or direct registrations and credential
files remain usable when their paths are unchanged. For future automatic updates,
ensure `uvx` is on the PATH visible to the MCP client: check `command -v uvx` on
macOS/Linux or `Get-Command uvx` in PowerShell. Desktop apps may inherit a different
PATH than a terminal, and remote workspaces need `uvx` in the environment where the
server runs. If it is unavailable, install uv, make it visible to the client and
restart the client. The installed copy continues to work without `uvx`.

Set `ASOGENIC_AUTO_UPDATE=0` in the MCP client's server environment to disable
checks; setting it in a terminal affects only processes launched from that terminal.
If you set it as a workaround for 1.5.5, remove it from the client environment and
restart the client to enable future updates. Update startup was validated on macOS;
the Windows and Linux commands below have not been validated end-to-end in this
release.

## Guided client setup

After installing, run `asogenic-setup` and choose Codex, Claude Code, Claude Desktop,
Cursor, VS Code, Copilot, Gemini CLI, or Windsurf. You can also specify the client,
for example `asogenic-setup claude-code`. The `generic` option prints a stdio entry for
other clients. Setup imports your existing ASC environment file or prompts locally,
stores settings in a private file, and registers the server without embedding credentials
in the client's configuration. It leaves existing conflicting registrations unchanged.

Restart the client or reload MCP, then use `asogenic_list_apps` to confirm Apple access.
Run `asogenic-setup doctor` for local startup and JWT checks, or add `--live` for a
read-only App Store Connect request. Client and credential setup must be performed where
the MCP server executes, including remote workspaces and containers.

Without activating the virtual environment, run guided setup on macOS/Linux with
`.venv/bin/asogenic-setup` or on Windows PowerShell with
`.\.venv\Scripts\asogenic-setup.exe`. For example, append `codex` to configure
Codex, or `doctor` to check the local server. Use your client's settings to add
`ASOGENIC_AUTO_UPDATE=0` if you want to disable updates for that client.

## Configure App Store Connect access

Set these environment variables in your shell or in your AI client's MCP
configuration. Use absolute paths.

```sh
export ASC_KEY_ID="YOUR_KEY_ID"
export ASC_ISSUER_ID="YOUR_ISSUER_ID"
export ASC_P8_PATH="$HOME/.config/asogenic/AuthKey_YOUR_KEY_ID.p8"
```

For the current Windows PowerShell session:

```powershell
$env:ASC_KEY_ID = "YOUR_KEY_ID"
$env:ASC_ISSUER_ID = "YOUR_ISSUER_ID"
$env:ASC_P8_PATH = "C:\path\to\AuthKey_YOUR_KEY_ID.p8"
```

Start the server manually to confirm it can launch:

```sh
.venv/bin/asogenic-local
```

On Windows PowerShell use `.\.venv\Scripts\asogenic-local.exe`.

The server communicates over standard input/output, so a successful manual
launch may appear to wait silently. Stop it with `Ctrl+C`; your AI client
starts it automatically after configuration.

### About the local signing secret

ASOgenic automatically generates and securely persists a random local
pool-signing secret on first run at
`~/.config/asogenic/pool-signing-secret`. You do not need to create, copy, or
share it. For controlled automation only, you may set
`ASOGENIC_POOL_SECRET`; otherwise leave it alone.

## Connect an AI agent

Use the absolute path to `asogenic-local` and pass the three App Store Connect
environment variables. Do not put real credentials in a configuration file that
you commit or share.

Replace these placeholders before use:

```text
/absolute/path/to/ASOgenic/.venv/bin/asogenic-local
/absolute/path/to/AuthKey_YOUR_KEY_ID.p8
YOUR_KEY_ID
YOUR_ISSUER_ID
```

### Codex

Codex CLI and Codex desktop share local MCP configuration on supported
installations. Add the server with:

```sh
codex mcp add asogenic \
  --env ASC_KEY_ID=YOUR_KEY_ID \
  --env ASC_ISSUER_ID=YOUR_ISSUER_ID \
  --env ASC_P8_PATH=/absolute/path/to/AuthKey_YOUR_KEY_ID.p8 \
  -- /absolute/path/to/ASOgenic/.venv/bin/asogenic-local
```

Check the result with `codex mcp list`.

### Claude Code

```sh
claude mcp add --scope user \
  -e ASC_KEY_ID=YOUR_KEY_ID \
  -e ASC_ISSUER_ID=YOUR_ISSUER_ID \
  -e ASC_P8_PATH=/absolute/path/to/AuthKey_YOUR_KEY_ID.p8 \
  asogenic -- /absolute/path/to/ASOgenic/.venv/bin/asogenic-local
```

Run `claude mcp list` or use `/mcp` in Claude Code to verify the connection.

### Claude Desktop, Cursor, and Windsurf

Add this entry using each client's MCP settings UI. Claude Desktop also
supports its local MCP configuration file; Cursor reads `~/.cursor/mcp.json`;
and Windsurf exposes the same fields through its MCP Servers settings.

```json
{
  "mcpServers": {
    "asogenic": {
      "type": "stdio",
      "command": "/absolute/path/to/ASOgenic/.venv/bin/asogenic-local",
      "env": {
        "ASC_KEY_ID": "YOUR_KEY_ID",
        "ASC_ISSUER_ID": "YOUR_ISSUER_ID",
        "ASC_P8_PATH": "/absolute/path/to/AuthKey_YOUR_KEY_ID.p8"
      }
    }
  }
}
```

For Claude Desktop on macOS, use **Settings → Developer → Edit Config** and
merge the `asogenic` object into `mcpServers`. Fully restart the client after
editing its configuration.

### VS Code and GitHub Copilot

In VS Code, open **Chat: Open Customizations**, select **MCP Servers**, and add
a **Command (stdio)** server. Enter the executable path and the three
environment variables above. Choose a personal configuration for your own
machine, rather than committing credentials to a workspace file.

For GitHub Copilot CLI, use:

```sh
copilot mcp add asogenic \
  --env ASC_KEY_ID=YOUR_KEY_ID \
  --env ASC_ISSUER_ID=YOUR_ISSUER_ID \
  --env ASC_P8_PATH=/absolute/path/to/AuthKey_YOUR_KEY_ID.p8 \
  -- /absolute/path/to/ASOgenic/.venv/bin/asogenic-local
```

Verify it with `copilot mcp list`.

### Gemini CLI

```sh
gemini mcp add asogenic /absolute/path/to/ASOgenic/.venv/bin/asogenic-local \
  --env ASC_KEY_ID=YOUR_KEY_ID \
  --env ASC_ISSUER_ID=YOUR_ISSUER_ID \
  --env ASC_P8_PATH=/absolute/path/to/AuthKey_YOUR_KEY_ID.p8
```

For another MCP-compatible client, create a local **stdio** server entry with
the same executable and environment. Consult that client's current MCP setup
guide if its configuration format differs.

## First use

Ask your agent to call `asogenic_auth_status` first. Once it reports the
expected App Store Connect account, begin with a read-only request, such as
listing apps or inspecting one app's current metadata. Give the agent a clear
instruction whenever a task might change App Store Connect state.

## Development and release checks

```sh
python -m pip install -e ".[test]"
python -m pytest
python scripts/verify_public_artifact.py verify . --manifest release/public-artifact.toml
python scripts/verify_public_artifact.py build-check . --manifest release/public-artifact.toml
```

For a reproducible development environment with the reviewed dependency lock,
use `uv sync --extra test --locked` and run tests with `uv run pytest`.

The pull-request workflow also builds the wheel and source distribution,
compares them against the reviewed allowlist, runs the offline local-MCP
behavior tests, and smoke-tests the installed local MCP server.

## Community

Feedback, ideas, bugs, and improvements are welcome:

- Read [CONTRIBUTING.md](CONTRIBUTING.md) before opening a pull request.
- Use [SUPPORT.md](SUPPORT.md) to choose the right channel for questions,
  bugs, feature ideas, and security reports.
- Follow the [Code of Conduct](CODE_OF_CONDUCT.md) in all project spaces.
- Never post credentials, private keys, customer data, or sensitive App Store
  information. See [SECURITY.md](SECURITY.md) for private reporting.

## License

MIT. See [LICENSE](LICENSE).

## Publishing metadata safely in 2.0

Metadata publishing supports a dry run and can retain a baseline and receipt for
eligible rollback. Before a real `asogenic_publish` write, explicitly confirm
retention with `confirm_retention=true`. Changes that cannot be restored
automatically, or that span separate Apple resources, are blocked by default;
the corresponding override requires explicit acceptance. Apple does not offer
a cross-resource transaction or compare-and-swap, so inspect the returned
per-locale results and read-back. Review keyword relevance and App Privacy in
App Store Connect; the server cannot independently verify either.
