"""Guided local MCP registration; credentials stay in a private local file."""
from __future__ import annotations

import argparse
import asyncio
import getpass
import importlib.metadata
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

_KEYS = ("ASC_KEY_ID", "ASC_ISSUER_ID", "ASC_P8_PATH")
_RELEASE_URL = "https://api.github.com/repos/61403/ASOgenic/releases/latest"
_RELEASE_REDIRECT = "https://github.com/61403/ASOgenic/releases/latest"
_REPOSITORY_URL = "https://github.com/61403/ASOgenic.git"
_UPDATE_GUARD = "ASOGENIC_UPDATE_CHILD"


def _stable_version(value: str) -> tuple[int, int, int] | None:
    match = re.fullmatch(r"v?(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", value)
    return (int(match.group(1)), int(match.group(2)), int(match.group(3))) if match else None


def _latest_release_tag() -> str | None:
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "asogenic-local-updater"}
    request = urllib.request.Request(_RELEASE_URL, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=3) as response:
            release = json.loads(response.read(65537))
    except urllib.error.HTTPError as exc:
        if exc.code not in (403, 429):
            raise
        # GitHub's unauthenticated API rate limit can be shared by many users.
        # Its public latest-release redirect provides the same stable-release tag.
        request = urllib.request.Request(_RELEASE_REDIRECT, headers=headers, method="HEAD")
        with urllib.request.urlopen(request, timeout=3) as response:
            target = urllib.parse.urlsplit(response.geturl())
        prefix = "/61403/ASOgenic/releases/tag/"
        if (target.scheme != "https" or target.netloc.lower() != "github.com" or
                target.query or target.fragment or not target.path.startswith(prefix)):
            return None
        tag = target.path.removeprefix(prefix)
        return tag if _stable_version(tag) else None
    if not isinstance(release, dict) or release.get("draft") or release.get("prerelease"):
        return None
    tag = release.get("tag_name")
    return tag if isinstance(tag, str) else None


def try_auto_update(*, direct: bool = False) -> None:
    """Prepare a newer stable release before starting; retain the installed copy on failure."""
    if os.environ.get("ASOGENIC_AUTO_UPDATE", "1") == "0" or os.environ.get(_UPDATE_GUARD) == "1":
        return
    uvx = shutil.which("uvx")
    if not uvx:
        return
    try:
        current = _stable_version(importlib.metadata.version("asogenic"))
        if current is None:
            return
        tag = _latest_release_tag()
        version = _stable_version(tag) if tag else None
        if version is None or version <= current:
            return
        source = f"git+{_REPOSITORY_URL}@{tag}"
        env = os.environ.copy()
        # Installation runs before credentials are loaded; avoid passing inherited secrets to build tools.
        for key in (*_KEYS, "ASC_P8_PEM", "ASOGENIC_POOL_SECRET"):
            env.pop(key, None)
        env[_UPDATE_GUARD] = "1"
        probe = ("import importlib.metadata, json, sys; "
                 "print(json.dumps([sys.executable, importlib.metadata.version('asogenic')]))")
        check = subprocess.run([uvx, "--from", source, "python", "-c", probe],
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, env=env, timeout=30, check=False, text=True)
        if check.returncode:
            return
        python, installed = json.loads(check.stdout)
        if (not isinstance(python, str) or not Path(python).is_absolute() or
                not isinstance(installed, str) or _stable_version(installed) != version):
            return
        # Start the prepared environment directly, avoiding a second Git resolution.
        child_env = os.environ.copy()
        child_env[_UPDATE_GUARD] = "1"
        command = ["-m", "asogenic.local_server"] if direct else ["-m", "asogenic.local_setup", "serve"]
        os.execve(python, [python, *command], child_env)
    except (OSError, ValueError, TypeError, subprocess.TimeoutExpired, importlib.metadata.PackageNotFoundError):
        return


def credential_path() -> Path:
    return Path.home() / ".config" / "asogenic" / "asc.env"


def read_env(path: Path) -> dict[str, str]:
    """Read simple dotenv assignments, never execute the file as shell code."""
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.removeprefix("export ").split("=", 1)
        name = name.strip()
        if name not in _KEYS:
            continue
        lexer = shlex.shlex(value, posix=True)
        lexer.whitespace_split = True
        lexer.commenters = "#"
        lexer.escape = ""
        parts = list(lexer)
        if len(parts) > 1:
            raise ValueError(f"Invalid value for {name}; quote values containing spaces")
        if parts:
            values[name] = parts[0]
    return values


def write_env(path: Path, values: dict[str, str]) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        for key in _KEYS:
            f.write(f"{key}={shlex.quote(values[key])}\n")


def check_values(values: dict[str, str]) -> None:
    from asogenic.config import ASCCredentials
    from asogenic.services.asc_auth import mint_jwt

    if any(not values.get(key) for key in _KEYS):
        raise ValueError("ASC_KEY_ID, ASC_ISSUER_ID and ASC_P8_PATH are required")
    pem = Path(values["ASC_P8_PATH"]).expanduser().read_text(encoding="utf-8")
    mint_jwt(ASCCredentials(key_id=values["ASC_KEY_ID"], issuer_id=values["ASC_ISSUER_ID"], p8_pem=pem))


def prepare_credentials() -> bool:
    path = credential_path()
    if path.exists():
        values = read_env(path)
        print(f"Using existing credential file: {path}")
    else:
        existing = input("Existing ASC .env file path (or press Enter to enter values): ").strip()
        if existing:
            source = Path(existing).expanduser().resolve()
            values = read_env(source)
            if values.get("ASC_P8_PATH") and not Path(values["ASC_P8_PATH"]).expanduser().is_absolute():
                values["ASC_P8_PATH"] = str(source.parent / values["ASC_P8_PATH"])
        else:
            values = {
                "ASC_KEY_ID": getpass.getpass("App Store Connect Key ID: ").strip(),
                "ASC_ISSUER_ID": getpass.getpass("App Store Connect Issuer ID: ").strip(),
                "ASC_P8_PATH": input("Absolute path to .p8 file: ").strip(),
            }
        if values.get("ASC_P8_PATH"):
            values["ASC_P8_PATH"] = str(Path(values["ASC_P8_PATH"]).expanduser().resolve())
    try:
        check_values(values)
    except Exception:  # noqa: BLE001 - avoid printing sensitive paths or key material
        print("Credential check failed. Check the IDs and readable .p8 path; no credentials were printed.", file=sys.stderr)
        return False
    if not path.exists():
        write_env(path, values)
        print(f"Saved protected credential settings to {path}.")
    return True


def server_entry() -> dict[str, Any]:
    return {"command": sys.executable, "args": ["-m", "asogenic.local_setup", "serve"]}


def config_path(client: str) -> Path:
    home = Path.home()
    if client == "cursor":
        return home / ".cursor" / "mcp.json"
    if client == "copilot":
        return Path(os.environ.get("COPILOT_HOME") or home / ".copilot").expanduser() / "mcp-config.json"
    if client == "vscode":
        if sys.platform == "darwin":
            return home / "Library" / "Application Support" / "Code" / "User" / "mcp.json"
        if sys.platform == "win32":
            appdata = os.environ.get("APPDATA")
            if not appdata:
                raise ValueError("APPDATA is not set")
            return Path(appdata) / "Code" / "User" / "mcp.json"
        return Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "Code" / "User" / "mcp.json"
    if client == "gemini":
        return home / ".gemini" / "settings.json"
    if client == "windsurf":
        return home / ".codeium" / "windsurf" / "mcp_config.json"
    if client == "claude-desktop":
        if sys.platform == "darwin":
            return home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
        if sys.platform == "win32":
            appdata = os.environ.get("APPDATA")
            if not appdata:
                raise ValueError("APPDATA is not set")
            return Path(appdata) / "Claude" / "claude_desktop_config.json"
        return Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "Claude" / "claude_desktop_config.json"
    raise ValueError(f"Unsupported client: {client}")


def add_json_server(path: Path, entry: dict[str, object], *, server_key: str = "mcpServers") -> str:
    """Preserve existing settings and refuse malformed JSON or conflicting server names."""
    if path.is_symlink():
        raise ValueError(f"Refusing to modify symlink: {path}")
    original = path.read_bytes() if path.exists() else None
    data = json.loads(original.decode("utf-8")) if original is not None else {}
    if not isinstance(data, dict):
        raise TypeError("Configuration must be a JSON object")
    servers = data.setdefault(server_key, {})
    if not isinstance(servers, dict):
        raise TypeError(f"{server_key} must be a JSON object")
    if "asogenic-local" in servers:
        return "unchanged" if servers["asogenic-local"] == entry else "conflict"
    servers["asogenic-local"] = entry
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".asogenic-", dir=path.parent)
    try:
        if original is not None and hasattr(os, "fchmod"):
            os.fchmod(fd, path.stat().st_mode & 0o777)
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(data, file, indent=2, ensure_ascii=False)
            file.write("\n")
        if path.is_symlink() or (path.read_bytes() if path.exists() else None) != original:
            raise ValueError("Configuration changed during setup; retry")
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return "added"


def setup_client(client: str) -> int:
    cli = {"codex": "codex", "claude-code": "claude"}.get(client)
    if cli and not shutil.which(cli):
        print(f"{cli} CLI not found. Install it and rerun this command.", file=sys.stderr)
        return 1
    if not prepare_credentials():
        return 1
    entry = server_entry()
    if client == "generic":
        print("Add this stdio server to your client configuration (adjust its schema if needed):")
        print(json.dumps({"asogenic-local": entry}, indent=2))
        print("The command reads your private local credential file when it starts.")
        return 0
    if cli:
        check = subprocess.run([cli, "mcp", "get", "asogenic-local"], capture_output=True, text=True, check=False)
        if check.returncode == 0:
            print(f"An asogenic-local registration already exists. It was left unchanged; inspect it with {cli} mcp get asogenic-local.")
            return 0
        args = ([cli, "mcp", "add", "asogenic-local", "--"] if client == "codex" else
                [cli, "mcp", "add", "--transport", "stdio", "--scope", "user", "asogenic-local", "--"])
        completed = subprocess.run([*args, entry["command"], *entry["args"]], check=False)
        if completed.returncode:
            print("Registration failed; check the client CLI output above.", file=sys.stderr)
            return completed.returncode
    else:
        path = config_path(client)
        # Copilot native user configuration accepts the portable stdio format.
        if client == "copilot":
            entry = {"type": "stdio", **entry, "tools": ["*"]}
        if client == "vscode":
            entry = {"type": "stdio", **entry}
        result = add_json_server(path, entry, server_key="servers" if client == "vscode" else "mcpServers")
        if result == "conflict":
            print(f"{path} already has a different asogenic-local entry; left unchanged. Inspect it before retrying.", file=sys.stderr)
            return 1
        print(f"{client} configuration {result}: {path}")
    print("Start a new chat or reload MCP in the client, then call asogenic_auth_status and asogenic_list_apps.")
    print("JWT signing succeeded locally; the read-only list apps call separately verifies Apple access.")
    return 0


def setup_codex() -> int:
    return setup_client("codex")


async def doctor(live: bool) -> int:
    from fastmcp import Client
    from fastmcp.client.transports import StdioTransport

    print(f"Python executable: {sys.executable}")
    try:
        values = read_env(credential_path())
        check_values(values)
    except Exception:  # noqa: BLE001 - do not display credential paths or material
        print("Credentials: missing, unreadable, or unable to sign. Run asogenic-setup <client> to configure.")
        return 1
    print("Credentials: present; JWT signing succeeded (Apple not yet checked).")
    try:
        async with Client(StdioTransport(command=sys.executable, args=["-m", "asogenic.local_setup", "serve"])) as client:
            tools = await client.list_tools()
            print(f"Local stdio handshake: succeeded; {len(tools)} tools available.")
            status = (await client.call_tool("asogenic_auth_status", {})).data
            if not status.get("asc_valid"):
                print("Server credential check failed; check the local credential file.")
                return 1
            if live:
                result = (await client.call_tool("asogenic_list_apps", {"limit": 1})).data
                print(f"Apple read-only request: succeeded; {len(result['apps'])} app(s) in first page.")
            else:
                print("Apple access: not checked. Run asogenic-setup doctor --live to check.")
    except Exception:  # noqa: BLE001 - do not expose credentials from errors
        print("MCP or Apple check failed. Verify server startup, network access, and Apple permissions.")
        return 1
    print("Client registration and current chat discovery must be checked in the client.")
    return 0


def serve() -> None:
    try_auto_update()
    # Values are read at launch rather than copied into Codex's configuration.
    values = read_env(credential_path())
    os.environ.pop("ASC_P8_PEM", None)
    for key in _KEYS:
        os.environ.pop(key, None)
        if key in values:
            os.environ[key] = values[key]
    from asogenic.local_server import main

    main()


def serve_direct() -> None:
    """Start with credentials provided by the client environment."""
    try_auto_update(direct=True)
    from asogenic.local_server import main

    main()


def main() -> None:
    parser = argparse.ArgumentParser(description="Set up or diagnose the local ASOgenic MCP server")
    parser.add_argument("command", nargs="?", choices=("codex", "claude-code", "claude-desktop", "cursor", "copilot", "vscode", "gemini", "windsurf", "generic", "doctor", "serve"))
    parser.add_argument("--live", action="store_true", help="For doctor, make a read-only App Store Connect request")
    args = parser.parse_args()
    if args.command is None:
        if not sys.stdin.isatty():
            parser.print_help()
            raise SystemExit(2)
        print("Choose a client: codex, claude-code, claude-desktop, cursor, copilot, vscode, gemini, windsurf, or generic")
        args.command = input("Client: ").strip().lower()
        if args.command not in ("codex", "claude-code", "claude-desktop", "cursor", "copilot", "vscode", "gemini", "windsurf", "generic"):
            parser.error("Unknown client")
    if args.live and args.command != "doctor":
        parser.error("--live is only supported with doctor")
    if args.command == "serve":
        serve()
    else:
        try:
            result = asyncio.run(doctor(args.live)) if args.command == "doctor" else setup_client(args.command)
            raise SystemExit(result)
        except (OSError, ValueError, TypeError) as exc:
            print(f"Setup failed ({type(exc).__name__}): {exc}", file=sys.stderr)
            raise SystemExit(1) from None


if __name__ == "__main__":
    main()
