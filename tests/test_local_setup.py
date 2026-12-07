from pathlib import Path
from types import SimpleNamespace

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from asogenic import local_setup


def test_reported_release_matches_package_version():
    import tomllib
    from asogenic import __version__
    from asogenic.release import SERVER_VERSION

    metadata = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())
    assert SERVER_VERSION == __version__ == metadata["project"]["version"]


def test_guided_setup_imports_credentials_and_registers_without_secrets(monkeypatch, tmp_path: Path):
    key = ec.generate_private_key(ec.SECP256R1())
    key_path = tmp_path / "private key.p8"
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    source = tmp_path / "old.env"
    source.write_text("ASC_KEY_ID='key-id'\nASC_ISSUER_ID='issuer-id'\nASC_P8_PATH='private key.p8'\n")
    target = tmp_path / "config" / "asc.env"
    commands = []
    monkeypatch.setattr(local_setup, "credential_path", lambda: target)
    monkeypatch.setattr(local_setup.shutil, "which", lambda _: "/usr/bin/codex")
    monkeypatch.setattr("builtins.input", lambda _: str(source))

    def run(command, **kwargs):
        commands.append(command)
        return SimpleNamespace(returncode=1 if "get" in command else 0)

    monkeypatch.setattr(local_setup.subprocess, "run", run)
    assert local_setup.setup_codex() == 0
    assert target.stat().st_mode & 0o777 == 0o600
    assert local_setup.read_env(target)["ASC_P8_PATH"] == str(key_path)
    assert "asogenic-local" in commands[-1]
    assert "key-id" not in str(commands)
    assert "issuer-id" not in str(commands)
    assert str(key_path) not in str(commands)


def test_dotenv_reader_does_not_execute_shell(tmp_path: Path):
    marker = tmp_path / "executed"
    source = tmp_path / "input.env"
    source.write_text(f"ASC_KEY_ID='$(touch {marker})'\nASC_ISSUER_ID=issuer\nASC_P8_PATH=/missing\n")
    assert local_setup.read_env(source)["ASC_KEY_ID"].startswith("$(touch")
    assert not marker.exists()


def test_dotenv_reader_preserves_windows_path_backslashes(tmp_path: Path):
    source = tmp_path / "input.env"
    source.write_text(r"ASC_P8_PATH=C:\keys\AuthKey.p8" + "\n")
    assert local_setup.read_env(source)["ASC_P8_PATH"] == r"C:\keys\AuthKey.p8"


def test_setup_does_not_replace_existing_registration(monkeypatch, tmp_path: Path):
    target = tmp_path / "asc.env"
    target.write_text("ASC_KEY_ID=id\nASC_ISSUER_ID=issuer\nASC_P8_PATH=/key\n")
    commands = []
    monkeypatch.setattr(local_setup, "credential_path", lambda: target)
    monkeypatch.setattr(local_setup.shutil, "which", lambda _: "codex")
    monkeypatch.setattr(local_setup, "check_values", lambda _: None)
    monkeypatch.setattr(local_setup.subprocess, "run", lambda command, **kwargs: commands.append(command) or SimpleNamespace(returncode=0))
    assert local_setup.setup_codex() == 0
    assert len(commands) == 1 and "get" in commands[0]


def test_json_registration_preserves_settings_and_is_idempotent(tmp_path: Path):
    import json
    config = tmp_path / "mcp.json"
    config.write_text(json.dumps({"setting": True, "mcpServers": {"other": {"command": "other"}}}))
    entry = local_setup.server_entry()
    assert local_setup.add_json_server(config, entry) == "added"
    result = json.loads(config.read_text())
    assert result["setting"] is True
    assert result["mcpServers"]["other"] == {"command": "other"}
    assert result["mcpServers"]["asogenic-local"] == entry
    assert local_setup.add_json_server(config, entry) == "unchanged"
    assert local_setup.add_json_server(config, {"command": "different"}) == "conflict"
    assert json.loads(config.read_text()) == result


def test_json_registration_refuses_invalid_config_without_modifying_it(tmp_path: Path):
    import pytest
    config = tmp_path / "mcp.json"
    config.write_text('{ // keep comment\n "mcpServers": {} }')
    original = config.read_bytes()
    with pytest.raises(ValueError):
        local_setup.add_json_server(config, local_setup.server_entry())
    assert config.read_bytes() == original


def test_client_destinations_and_copilot_entry(monkeypatch, tmp_path: Path):
    import json
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "copilot-custom"))
    monkeypatch.setattr(local_setup, "prepare_credentials", lambda: True)
    assert local_setup.setup_client("copilot") == 0
    settings = json.loads((tmp_path / "copilot-custom" / "mcp-config.json").read_text())
    entry = settings["mcpServers"]["asogenic-local"]
    assert entry["type"] == "stdio"
    assert entry["tools"] == ["*"]
    assert local_setup.setup_client("vscode") == 0
    editor = json.loads(local_setup.config_path("vscode").read_text())
    assert editor["servers"]["asogenic-local"] == {"type": "stdio", **local_setup.server_entry()}
    for name in ("cursor", "gemini", "windsurf", "claude-desktop"):
        assert local_setup.setup_client(name) == 0
        data = json.loads(local_setup.config_path(name).read_text())
        assert data["mcpServers"]["asogenic-local"] == local_setup.server_entry()


def test_claude_code_uses_user_scoped_registration(monkeypatch):
    calls = []
    monkeypatch.setattr(local_setup.shutil, "which", lambda _: "claude")
    monkeypatch.setattr(local_setup, "prepare_credentials", lambda: True)
    def run(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=1 if "get" in command else 0)
    monkeypatch.setattr(local_setup.subprocess, "run", run)
    assert local_setup.setup_client("claude-code") == 0
    assert calls[-1][:8] == ["claude", "mcp", "add", "--transport", "stdio", "--scope", "user", "asogenic-local"]
    assert calls[-1][8:] == ["--", *[local_setup.sys.executable, "-m", "asogenic.local_setup", "serve"]]


def test_json_registration_refuses_symlinks(tmp_path: Path):
    import pytest
    target = tmp_path / "target.json"
    target.write_text('{}')
    link = tmp_path / "link.json"
    link.symlink_to(target)
    with pytest.raises(ValueError, match="symlink"):
        local_setup.add_json_server(link, local_setup.server_entry())
    assert target.read_text() == '{}'


def test_existing_pool_secret_can_be_read_when_chmod_is_blocked(monkeypatch, tmp_path: Path):
    from asogenic.local_runtime import LocalRuntime

    monkeypatch.delenv('ASOGENIC_POOL_SECRET', raising=False)
    monkeypatch.setenv('ASOGENIC_LOCAL_STATE_DIR', str(tmp_path))
    secret = 'a' * 64
    (tmp_path / 'pool-signing-secret').write_text(secret)

    def deny_chmod(*args, **kwargs):
        raise PermissionError('sandbox')

    monkeypatch.setattr(Path, 'chmod', deny_chmod)
    assert LocalRuntime().ensure_pool_signing_secret() == secret


def test_auto_update_prepares_release_without_credentials_and_execs_offline(monkeypatch):
    import io
    import json
    import pytest

    monkeypatch.setattr(local_setup.shutil, "which", lambda name: "/usr/bin/uvx")
    monkeypatch.setattr(local_setup.importlib.metadata, "version", lambda name: "1.5.4")
    monkeypatch.setattr(local_setup.urllib.request, "urlopen", lambda *args, **kwargs: io.BytesIO(json.dumps({"tag_name": "v1.6.0", "draft": False, "prerelease": False}).encode()))
    monkeypatch.setenv("ASC_KEY_ID", "secret-id")
    monkeypatch.setenv("ASOGENIC_POOL_SECRET", "pool-secret")
    monkeypatch.delenv("ASOGENIC_AUTO_UPDATE", raising=False)
    monkeypatch.delenv(local_setup._UPDATE_GUARD, raising=False)
    calls = []
    def run(args, **kwargs):
        calls.append((args, kwargs))
        return SimpleNamespace(returncode=0, stdout='["/tmp/uv-env/bin/python", "1.6.0"]')
    def execute(path, args, env):
        calls.append((args, env))
        raise RuntimeError("exec")
    monkeypatch.setattr(local_setup.subprocess, "run", run)
    monkeypatch.setattr(local_setup.os, "execve", execute)
    with pytest.raises(RuntimeError, match="exec"):
        local_setup.try_auto_update()
    assert "@v1.6.0" in calls[0][0][2]
    assert "ASC_KEY_ID" not in calls[0][1]["env"]
    assert "ASOGENIC_POOL_SECRET" not in calls[0][1]["env"]
    assert calls[1][0] == ["/tmp/uv-env/bin/python", "-m", "asogenic.local_setup", "serve"]
    assert calls[1][1]["ASC_KEY_ID"] == "secret-id"
    assert calls[1][1]["ASOGENIC_POOL_SECRET"] == "pool-secret"
    assert calls[1][1][local_setup._UPDATE_GUARD] == "1"


def test_auto_update_ignores_bad_old_or_prerelease_tags(monkeypatch):
    import io
    import json
    monkeypatch.setattr(local_setup.shutil, "which", lambda name: "/usr/bin/uvx")
    monkeypatch.setattr(local_setup.importlib.metadata, "version", lambda name: "1.5.4")
    monkeypatch.delenv("ASOGENIC_AUTO_UPDATE", raising=False)
    monkeypatch.delenv(local_setup._UPDATE_GUARD, raising=False)
    def forbidden(*args, **kwargs):
        raise AssertionError("must not install")
    monkeypatch.setattr(local_setup.subprocess, "run", forbidden)
    for release in ({"tag_name": "v1.5.4"}, {"tag_name": "v1.5.3"},
                    {"tag_name": "v1.9.0;bad"}, {"tag_name": "v2.0.0", "prerelease": True},
                    {"tag_name": "v2.0.0", "draft": True}):
        monkeypatch.setattr(local_setup.urllib.request, "urlopen", lambda *args, **kwargs: io.BytesIO(json.dumps(release).encode()))
        local_setup.try_auto_update()


def test_auto_update_falls_back_when_offline_or_install_fails(monkeypatch):
    import io
    monkeypatch.setattr(local_setup.shutil, "which", lambda name: "/usr/bin/uvx")
    monkeypatch.setattr(local_setup.importlib.metadata, "version", lambda name: "1.5.4")
    monkeypatch.delenv("ASOGENIC_AUTO_UPDATE", raising=False)
    monkeypatch.delenv(local_setup._UPDATE_GUARD, raising=False)
    def offline(*args, **kwargs):
        raise OSError("offline")
    monkeypatch.setattr(local_setup.urllib.request, "urlopen", offline)
    local_setup.try_auto_update()
    monkeypatch.setattr(local_setup.urllib.request, "urlopen", lambda *args, **kwargs: io.BytesIO(b'{"tag_name":"v2.0.0"}'))
    monkeypatch.setattr(local_setup.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=1))
    monkeypatch.setattr(local_setup.os, "execve", lambda *args: (_ for _ in ()).throw(AssertionError("must not exec")))
    local_setup.try_auto_update()
    monkeypatch.setattr(local_setup.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout='["/tmp/uv-env/bin/python", "1.9.0"]'))
    local_setup.try_auto_update()  # The tag is v2.0.0; reject a mismatched package.
    monkeypatch.setenv("ASOGENIC_AUTO_UPDATE", "0")
    monkeypatch.setattr(local_setup.urllib.request, "urlopen", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("must not check")))
    local_setup.try_auto_update()


def test_direct_launch_preserves_environment_and_avoids_update_recursion(monkeypatch):
    import io
    import pytest
    monkeypatch.setattr(local_setup.shutil, "which", lambda name: "/usr/bin/uvx")
    monkeypatch.setattr(local_setup.importlib.metadata, "version", lambda name: "1.5.4")
    monkeypatch.setattr(local_setup.urllib.request, "urlopen", lambda *args, **kwargs: io.BytesIO(b'{"tag_name":"v2.0.0"}'))
    monkeypatch.setattr(local_setup.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout='["/tmp/uv-env/bin/python", "2.0.0"]'))
    monkeypatch.delenv("ASOGENIC_AUTO_UPDATE", raising=False)
    monkeypatch.delenv(local_setup._UPDATE_GUARD, raising=False)
    monkeypatch.setenv("ASC_P8_PATH", "/private/key.p8")
    def execute(path, args, env):
        assert args == ["/tmp/uv-env/bin/python", "-m", "asogenic.local_server"]
        assert env["ASC_P8_PATH"] == "/private/key.p8"
        raise RuntimeError("exec")
    monkeypatch.setattr(local_setup.os, "execve", execute)
    with pytest.raises(RuntimeError, match="exec"):
        local_setup.try_auto_update(direct=True)
    monkeypatch.setenv(local_setup._UPDATE_GUARD, "1")
    monkeypatch.setattr(local_setup.urllib.request, "urlopen", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("must not check")))
    local_setup.try_auto_update(direct=True)


def test_release_lookup_uses_verified_redirect_when_api_rate_limited(monkeypatch):
    import io
    import urllib.error

    class Response(io.BytesIO):
        def __init__(self, target):
            super().__init__()
            self.target = target
        def geturl(self):
            return self.target

    targets = [
        ("https://github.com/61403/ASOgenic/releases/tag/v1.5.5", "v1.5.5"),
        ("https://example.com/61403/ASOgenic/releases/tag/v1.5.5", None),
        ("https://github.com/other/repo/releases/tag/v1.5.5", None),
        ("https://github.com/61403/ASOgenic/releases/tag/v1.5.5/extra", None),
        ("https://github.com/61403/ASOgenic/releases/tag/v1.5.5?x=1", None),
    ]
    for target, expected in targets:
        calls = []
        def fetch(request, **kwargs):
            calls.append(request)
            if len(calls) == 1:
                raise urllib.error.HTTPError(request.full_url, 403, "rate limited", {}, None)
            return Response(target)
        monkeypatch.setattr(local_setup.urllib.request, "urlopen", fetch)
        assert local_setup._latest_release_tag() == expected
        assert calls[1].get_method() == "HEAD"


def test_release_lookup_does_not_bypass_other_api_errors(monkeypatch):
    import pytest
    import urllib.error
    calls = []
    def fetch(request, **kwargs):
        calls.append(request)
        raise urllib.error.HTTPError(request.full_url, 404, "not found", {}, None)
    monkeypatch.setattr(local_setup.urllib.request, "urlopen", fetch)
    with pytest.raises(urllib.error.HTTPError):
        local_setup._latest_release_tag()
    assert len(calls) == 1
