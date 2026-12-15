"""Проверки параметров подключения и границ передачи секретов без внешней сети."""

import json
import os
import ssl
from pathlib import Path
from secrets import token_urlsafe
from unittest.mock import patch

import httpx
import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from syno_cli import ConfigurationError, DsmAuthError, NetworkPolicy, SynoDSM, SynoSettings
from syno_cli.client.auth import parse_login
from syno_cli.client.tls import create_ssl_context
from syno_cli.commands.main import app
from syno_cli.constants import ExitCode
from tests.dsm import mock_settings, request_params

runner = CliRunner()


@pytest.fixture(autouse=True)
def isolate_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Изолирует переменные, пользовательские файлы и рабочий каталог тестов."""
    for name in os.environ:
        if name.startswith("SYNO_"):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setitem(SynoSettings.model_config, "env_file", ())
    monkeypatch.setenv("SYNO_CREDENTIALS_FILE", str(tmp_path / "creds.enc"))
    monkeypatch.setenv("SYNO_SESSION_FILE", str(tmp_path / "session.enc"))


def test_defaults_and_redaction() -> None:
    """У настроек нет стандартных реквизитов, пароль и OTP скрыты при сериализации."""
    cfg = SynoSettings()
    assert not cfg.host and not cfg.user and not cfg.password
    assert cfg.secure and cfg.port == 5001
    secret = token_urlsafe()
    cfg = SynoSettings(password=secret, otp_code=secret)
    assert secret not in repr(cfg) + str(cfg) + cfg.model_dump_json()


@pytest.mark.parametrize("host", ["nas:5001", "https://nas", "user@nas", "nas/path", "nas\nx"])
def test_invalid_host(host: str) -> None:
    """Отклоняет URL, пароль, путь и переносы строк в поле адреса."""
    with pytest.raises(ValidationError):
        SynoSettings(host=host)


@pytest.mark.parametrize("host", ["", "nas.local"])
def test_missing_settings_prevent_connection(host: str) -> None:
    """Отсутствие адреса или реквизитов останавливает CLI до создания транспорта."""
    with patch("syno_cli.client.base.httpx.AsyncClient") as client:
        result = runner.invoke(app, ["status", "--json"], env={"SYNO_HOST": host})
        client.assert_not_called()
    assert result.exit_code == ExitCode.VALIDATION_ERROR
    assert json.loads(result.stderr)["error"] == "ConfigurationError"
    assert not result.stdout
    assert runner.invoke(app, ["auth", "status"]).exit_code == 0


def test_initialize_once(tmp_path: Path) -> None:
    """Мастер не перезаписывает существующий конфиг и не сохраняет пароль."""
    path = tmp_path / "user" / "config.env"
    with patch("syno_cli.commands.auth_cmd.USER_CONFIG_FILE", path):
        result = runner.invoke(app, ["init"], input="nas.home\n\n")
        assert result.exit_code == 0, result.output
        again = runner.invoke(app, ["init"], input="other.home\n5002\n")
    assert again.exit_code == ExitCode.VALIDATION_ERROR
    assert path.read_text().splitlines() == [
        "SYNO_HOST=nas.home",
        "SYNO_PORT=5001",
        "SYNO_SECURE=true",
    ]
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600


def test_tls_default_and_explicit_opt_out(caplog: pytest.LogCaptureFixture) -> None:
    """Только явный отказ отключает проверки и вызывает предупреждение."""
    verified = create_ssl_context(is_secure=True, ca_cert=None, is_insecure=False)
    assert verified.check_hostname and verified.verify_mode == ssl.CERT_REQUIRED
    unchecked = create_ssl_context(is_secure=True, ca_cert=None, is_insecure=True)
    assert not unchecked.check_hostname and unchecked.verify_mode == ssl.CERT_NONE
    assert "отключена" in caplog.text
    assert verified.check_hostname


@pytest.mark.parametrize("is_insecure", [False, True])
def test_tls_ignores_key_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, is_insecure: bool
) -> None:
    """Контекст DSM не создаёт журнал ключей и не меняет окружение других клиентов."""
    log = tmp_path / "tls.keys"
    monkeypatch.setenv("SSLKEYLOGFILE", str(log))
    context = create_ssl_context(is_secure=True, ca_cert=None, is_insecure=is_insecure)
    assert context.keylog_filename is None
    assert not log.exists()
    assert os.environ["SSLKEYLOGFILE"] == str(log)
    assert context.minimum_version >= ssl.TLSVersion.TLSv1_2


def test_tls_preserves_platform_verification(monkeypatch: pytest.MonkeyPatch) -> None:
    """Клиент сохраняет системные CA и флаги проверки цепочки из текущей версии Python."""
    monkeypatch.delenv("SSLKEYLOGFILE", raising=False)
    default = ssl.create_default_context()
    context = create_ssl_context(is_secure=True, ca_cert=None, is_insecure=False)
    assert context.verify_flags == default.verify_flags
    assert context.options & default.options == default.options
    assert set(context.get_ca_certs(binary_form=True)) == set(
        default.get_ca_certs(binary_form=True)
    )


def test_invalid_ca_and_tls_conflict(tmp_path: Path) -> None:
    """Некорректный PEM и противоречивые настройки не ослабляют защиту."""
    pem = tmp_path / "invalid.pem"
    pem.write_text("invalid")
    for is_secure, is_insecure in [(True, False), (True, True), (False, False)]:
        with pytest.raises(ConfigurationError):
            create_ssl_context(is_secure=is_secure, ca_cert=pem, is_insecure=is_insecure)


def test_cli_options_are_scoped(tmp_path: Path) -> None:
    """Проверяет передачу параметров TLS только в текущий вызов команды."""
    pem = tmp_path / "nas.pem"
    with patch("syno_cli.commands.connection.SynoDSM") as factory:
        factory.return_value.__aenter__.return_value.docker.list_containers.return_value = []
        for flags, ca, insecure in [
            (["--ca-cert", str(pem)], pem, False),
            (["--insecure"], None, True),
            ([], None, False),
        ]:
            result = runner.invoke(app, [*flags, "docker", "ps", "--json"])
            assert result.exit_code == 0, result.output
            factory.assert_called_with(ca_cert=ca, is_insecure=insecure, network=NetworkPolicy())


async def test_redirect_is_not_followed(tmp_path: Path) -> None:
    """Запрещает повторную пересылку POST с паролем при HTTP 307."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "mock-nas"
        if request.method == "GET":
            return httpx.Response(200, json={"success": True, "data": {}})
        assert not request.url.query
        return httpx.Response(307, headers={"Location": "https://other.invalid/auth"})

    cfg = mock_settings(tmp_path / "session")
    async with SynoDSM(settings=cfg, transport=httpx.MockTransport(handler)) as nas:
        with pytest.raises(httpx.HTTPStatusError):
            await nas.base.login()


async def test_session_scope_and_query(tmp_path: Path) -> None:
    """SID отсутствует в URL и не переходит между пользователями, NAS или режимами TLS."""
    sid = token_urlsafe()

    def handler(request: httpx.Request) -> httpx.Response:
        assert sid not in str(request.url)
        api = request_params(request).get("api")
        if api == "SYNO.API.Auth":
            return httpx.Response(200, json={"success": True, "data": {"sid": sid}})
        if api != "SYNO.API.Info":
            assert request.headers["cookie"] == f"id={sid}"
        return httpx.Response(200, json={"success": True, "data": {}})

    cfg = mock_settings(tmp_path / "session")
    async with SynoDSM(settings=cfg, transport=httpx.MockTransport(handler)) as nas:
        await nas.core.get_system_info()
        await nas.base.stream_download(
            "SYNO.FileStation.Download", "download", {}, tmp_path / "file"
        )
    async with SynoDSM(settings=cfg) as client:
        assert client.base.sid == sid
    for changes in ({"host": "other"}, {"user": "other"}):
        async with SynoDSM(settings=cfg.model_copy(update=changes)) as other:
            assert other.base.sid is None
    async with SynoDSM(settings=cfg, is_insecure=True) as unchecked:
        assert unchecked.base.sid is None


@pytest.mark.parametrize("flags", [[], ["--json"]])
def test_errors_never_echo_credentials(flags: list[str]) -> None:
    """Проверяет оба режима вывода ошибок сети, схемы и хранилища."""
    secret = token_urlsafe()
    with patch("syno_cli.commands.connection.SynoDSM") as client:
        client.side_effect = httpx.ConnectError(f"Sensitive URL ?_sid={secret}")
        result = runner.invoke(app, ["status", *flags])
    assert result.exit_code == ExitCode.NETWORK_ERROR
    assert secret not in result.output
    result = runner.invoke(app, ["status", *flags], env={"SYNO_PORT": secret})
    assert result.exit_code == ExitCode.VALIDATION_ERROR
    assert secret not in result.output
    with patch("syno_cli.profile_access.prepare_credential_write", side_effect=OSError(secret)):
        result = runner.invoke(
            app, ["auth", "store", "-u", "operator"], input=f"{secret}\n{secret}\n"
        )
    assert result.exit_code == ExitCode.NETWORK_ERROR
    assert secret not in result.output


def test_malformed_login_is_safe() -> None:
    """Повреждённый SID не попадает в куки или текст ошибки."""
    secret = token_urlsafe()
    data = json.dumps({"success": True, "data": {"sid": f"{secret}; extra=1"}})
    with pytest.raises(DsmAuthError) as error:
        parse_login(data.encode())
    assert secret not in str(error.value)


async def test_legacy_and_unsigned_cache_are_ignored(tmp_path: Path) -> None:
    """Старый кэш без профиля и неподписанный JSON не дают действующей сессии."""
    from syno_cli.session_storage import EncryptedFileStorage

    path = tmp_path / "session"
    cfg = mock_settings(path)
    sid = token_urlsafe()
    EncryptedFileStorage(path).save({"sid": sid})
    async with SynoDSM(settings=cfg) as client:
        assert client.base.sid is None

    path.write_text(json.dumps({"sid": sid, "scope": [cfg.base_url, cfg.user, False, ""]}))
    async with SynoDSM(settings=cfg) as client:
        assert client.base.sid is None
