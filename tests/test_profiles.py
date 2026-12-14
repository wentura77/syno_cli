"""Выбор NAS, изоляция настроек и жизненный цикл локальных профилей."""

import json
import os
from pathlib import Path
from secrets import token_urlsafe
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import typer
from typer.testing import CliRunner

from syno_cli import (
    BaseSynoClient,
    ConfigurationError,
    ConnectionProfile,
    ExitCode,
    ProfileStore,
    SynoDSM,
)
from syno_cli.commands.completion import complete_remote_path
from syno_cli.commands.main import app
from tests.dsm import mock_settings

runner = CliRunner()


def test_selection_precedence_and_reset() -> None:
    """Проверяет разовый выбор CLI, окружение, сохранённый профиль и возврат к default."""
    for name in ("work", "home"):
        result = runner.invoke(app, ["profile", "add", name, "--host", f"{name}.invalid"])
        assert result.exit_code == ExitCode.SUCCESS, result.output
    assert runner.invoke(app, ["profile", "current"]).stdout.strip() == "default"
    assert runner.invoke(app, ["profile", "use", "home"]).exit_code == 0
    env = {"SYNO_PROFILE": "work"}
    result = runner.invoke(app, ["profile", "list", "--json"], env=env)
    assert json.loads(result.stdout) == {
        "selected": "work",
        "profiles": ["default", "home", "work"],
    }
    override = runner.invoke(app, ["--profile", "default", "profile", "current"], env=env)
    assert override.stdout.strip() == "default"
    assert runner.invoke(app, ["profile", "current"]).stdout.strip() == "home"
    assert "* home" in runner.invoke(app, ["profile", "list"]).stdout
    assert runner.invoke(app, ["profile", "use", "default"]).exit_code == 0
    assert ProfileStore().active() == "default"


@pytest.mark.parametrize("name", ["../secret", "a/b", "a\\b", "Upper", "x" * 64, ".", "default"])
def test_profile_name_safety(name: str) -> None:
    """Нельзя выйти за пределы каталога или перекрыть настройки default."""
    result = runner.invoke(app, ["profile", "add", name, "--host", "home.invalid"])
    assert result.exit_code == ExitCode.VALIDATION_ERROR
    assert ProfileStore().names() == []


@pytest.mark.parametrize(
    "host", ["", "http://nas", "nas:123", "test\nSYNO_PASSWORD=x", "fe80::1%eth0"]
)
def test_unsafe_host_is_rejected(host: str) -> None:
    """Настройки подключения отклоняют схемы, порты в имени и переносы строк."""
    with pytest.raises(ConfigurationError):
        ProfileStore().create("home", host, 5001, "file", None)


def test_select_missing_profile_never_falls_back() -> None:
    """Опечатка в имени блокирует подключение до чтения чужого пароля."""
    store = ProfileStore()
    store.add(ConnectionProfile(name="home", host="home.invalid"))
    store.select("home")
    assert runner.invoke(app, ["profile", "use", "other"]).exit_code == ExitCode.VALIDATION_ERROR
    with patch("syno_cli.credential_storage.get_credentials") as load:
        reply = runner.invoke(app, ["--profile", "other", "status", "--json"])
    assert reply.exit_code == ExitCode.VALIDATION_ERROR
    assert json.loads(reply.stderr)["error"] == "ConfigurationError"
    assert store.active() == "home"
    load.assert_not_called()


def test_config_has_no_credentials_or_overwrite(tmp_path: Path) -> None:
    """Инициализация HTTPS сохраняет только публичные настройки и не затирает их."""
    ca = tmp_path / "ca.pem"
    ca.touch()
    args = ["--profile", "lab", "--ca-cert", str(ca), "init", "--host", "::1", "--port", "8443"]
    assert runner.invoke(app, args).exit_code == 0
    store = ProfileStore()
    path = store.directory / "nas-lab.json"
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "name": "lab",
        "host": "[::1]",
        "port": 8443,
        "backend": "file",
        "ca_cert": str(ca.resolve()),
    }
    assert store.settings("lab").base_url == "https://[::1]:8443"
    assert runner.invoke(app, ["profile", "add", "lab", "--host", "other"]).exit_code == 3
    assert store.load("lab").host == "[::1]"
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600
    with pytest.raises(ConfigurationError):
        store.create("missing", "server", 5001, "file", tmp_path / "absent.pem")


@pytest.mark.parametrize(
    "payload",
    [
        b"{}",
        b"\xff",
        b"x" * 17000,
        b'{"name":"other","host":"a"}',
        b'{"name":"home","host":"a","password":"private-value"}',
        b'{"name":"home","host":"a","ca_cert":"local.pem"}',
    ],
)
def test_bad_profile_is_sanitized(payload: bytes) -> None:
    """Повреждённую или подменённую конфигурацию нельзя использовать для подключения."""
    store = ProfileStore()
    store.directory.mkdir(parents=True)
    (store.directory / "nas-home.json").write_bytes(payload)
    reply = runner.invoke(app, ["--profile", "home", "auth", "status"])
    assert reply.exit_code == ExitCode.VALIDATION_ERROR
    assert "private-value" not in reply.output


@pytest.mark.skipif(os.name == "nt", reason="Символические ссылки могут требовать прав Windows")
def test_symlinks_are_rejected(tmp_path: Path) -> None:
    """Ссылки на сторонний профиль и выбор не перенаправляют запросы."""
    store = ProfileStore()
    store.directory.mkdir(parents=True)
    for name in ["nas-home.json", "active"]:
        (store.directory / name).symlink_to(tmp_path / "other")
    with pytest.raises(ConfigurationError):
        store.load("home")
    with pytest.raises(ConfigurationError):
        store.active()
    assert store.names() == []


def test_removal_requires_confirmation() -> None:
    """Отмена сохраняет выбор, подтверждение удаляет только указанный профиль."""
    store = ProfileStore()
    store.add(ConnectionProfile(name="home", host="demo.invalid"))
    store.select("home")
    args = ["profile", "remove", "home"]
    assert runner.invoke(app, args, input="n\n").exit_code == 0
    assert store.active() == "home"
    assert runner.invoke(app, args, input="y\n").exit_code == 0
    assert store.active() == "default" and not store.names()
    assert runner.invoke(app, ["profile", "remove", "default", "--yes"]).exit_code == 3


async def test_profile_ignores_environment_and_dotenv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Профиль не наследует адрес, пароль, TLS, OTP и пути кэша из чужой конфигурации."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("SYNO_SECURE=false\nSYNO_USER=wrong\n")
    for option in (
        "HOST",
        "USER",
        "PASSWORD",
        "OTP_CODE",
        "CA_CERT",
        "SESSION_FILE",
        "CREDENTIALS_FILE",
    ):
        monkeypatch.setenv(f"SYNO_{option}", "foreign")
    monkeypatch.setenv("SYNO_PORT", "invalid")
    store = ProfileStore()
    store.add(ConnectionProfile(name="home", host="demo.invalid"))
    settings = store.settings("home")
    assert settings.base_url == "https://demo.invalid:5001"
    assert (
        not settings.password
        and not settings.user
        and not settings.ca_cert
        and not settings.otp_code
    )
    assert settings.session_file.parent == store.cache
    assert settings.credentials_file.parent == store.directory
    with pytest.raises(ConfigurationError):
        SynoDSM(profile="home")
    async with SynoDSM(profile="home", user="local", password=token_urlsafe()) as nas:
        assert nas.base.config.user == "local"


async def test_sdk_explicit_choice(tmp_path: Path) -> None:
    """SDK использует явный выбор и отклоняет неоднозначный источник настроек."""
    store = ProfileStore()
    store.add(ConnectionProfile(name="office", host="office.invalid"))
    store.select("office")
    config = mock_settings(tmp_path / "session")
    async with SynoDSM(settings=config) as nas:
        assert nas.base.config.host == config.host
    with pytest.raises(ConfigurationError):
        SynoDSM(profile="office", host="other")
    with pytest.raises(ConfigurationError):
        SynoDSM(profile="office", settings=config)
    with pytest.raises(ConfigurationError):
        BaseSynoClient(profile="office", session_backend="keyring")


def test_hidden_otp_and_profile_in_cli() -> None:
    """Одноразовый код читается скрыто и не попадает в JSON."""
    code = token_urlsafe()
    with patch("syno_cli.commands.connection.SynoDSM") as factory:
        factory.return_value.__aenter__.return_value.docker.list_containers.return_value = []
        args = ["--profile", "home", "--otp", "docker", "ps", "--json"]
        result = runner.invoke(app, args, input=code + "\n")
        assert result.exit_code == 0, result.output
        assert factory.call_args.kwargs["otp_code"] == code
        assert factory.call_args.kwargs["profile"] == "home"
        assert code not in result.output
        assert json.loads(result.stdout) == []


def test_completion_uses_explicit_profile() -> None:
    """До вызова callback автодополнение читает профиль из корневого контекста."""
    ctx = MagicMock(spec=typer.Context)
    ctx.find_root.return_value.params = {"profile": "office"}
    with patch("syno_cli.commands.connection.SynoDSM") as factory:
        factory.return_value.__aenter__.return_value.files.list_dir = AsyncMock(return_value=[])
        assert complete_remote_path(ctx, [], "/") == []
        assert factory.call_args.kwargs["profile"] == "office"


def test_invalid_profile_json_output() -> None:
    """Ошибка параметра профиля форматируется согласно флагу JSON."""
    reply = runner.invoke(app, ["--profile", "../bad", "profile", "list", "--json"])
    assert reply.exit_code == ExitCode.VALIDATION_ERROR
    assert json.loads(reply.stderr)["error"] == "ConfigurationError"


async def test_profile_explicit_otp_only_for_one_client() -> None:
    """Код SDK применяется к одному подключению и не сохраняется в профиле."""
    store = ProfileStore()
    store.add(ConnectionProfile(name="test", host="demo.invalid"))
    secret = token_urlsafe()
    async with SynoDSM(
        profile="test", user="operator", password=token_urlsafe(), otp_code=secret
    ) as nas:
        assert nas.base.config.otp_code == secret
    assert store.settings("test").otp_code is None
    assert secret not in (store.directory / "nas-test.json").read_text()
