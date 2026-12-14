"""Автономные проверки публичной диагностики подключения DSM в SDK и CLI."""

import asyncio
import json
import os
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from secrets import token_urlsafe
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from typer.testing import CliRunner

from syno_cli import (
    ConnectionProfile,
    ConnectionReport,
    DsmApiError,
    ExitCode,
    ProfileStore,
    SynoSettings,
    diagnose_connection,
)
from syno_cli.commands.main import app

runner = CliRunner()
_AUTH = {"path": "auth.cgi", "maxVersion": 7}


@pytest.fixture(autouse=True)
def network(monkeypatch: pytest.MonkeyPatch) -> Iterator[AsyncMock]:
    """Изолирует настройки и перехватывает все запросы стандартного транспорта."""
    for name in os.environ:
        if name.startswith("SYNO_"):
            monkeypatch.delenv(name)
    monkeypatch.setitem(SynoSettings.model_config, "env_file", ())
    monkeypatch.setenv("SYNO_HOST", "default.invalid")
    with patch("httpx.AsyncHTTPTransport.handle_async_request") as send:
        yield send


async def test_public_request_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """Реквизиты и поля непроверенного ответа не попадают в запрос или отчёт."""
    secret = token_urlsafe()
    for name in ("USER", "PASSWORD", "OTP_CODE"):
        monkeypatch.setenv(f"SYNO_{name}", secret)
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        data = {"SYNO.API.Auth": _AUTH, "SYNO.FileStation.List": {}, secret: {"sid": secret}}
        return httpx.Response(200, json={"success": True, "data": data})

    with (
        patch.object(SynoSettings, "load_secured_credentials") as credentials,
        patch("syno_cli.client.session.select_storage") as storage,
    ):
        report = await diagnose_connection(transport=httpx.MockTransport(respond))
    credentials.assert_not_called()
    storage.assert_not_called()
    assert report == ConnectionReport(
        profile="default",
        api_count=3,
        auth_max_version=7,
        advertised_apis=("SYNO.FileStation.List",),
    )
    (request,) = requests
    assert request.method == "GET" and not request.content
    assert request.url.path == "/webapi/query.cgi"
    assert dict(request.url.params) == {
        "api": "SYNO.API.Info",
        "version": "1",
        "method": "query",
        "query": "all",
    }
    assert "cookie" not in request.headers and "authorization" not in request.headers
    assert secret not in str(request.headers) + str(request.url) + report.model_dump_json()


def test_doctor_selected_profile_and_json(network: AsyncMock) -> None:
    """Использует текущий профиль без keyring и показывает объявленные интерфейсы."""
    store = ProfileStore()
    store.add(ConnectionProfile(name="office", host="office.invalid", port=8443, backend="keyring"))
    store.select("office")
    data = {
        "SYNO.API.Auth": _AUTH,
        "SYNO.Virtualization.API.Guest": {},
        "SYNO.DownloadStation2.Task": {},
    }
    network.return_value = httpx.Response(200, json={"success": True, "data": data})
    with patch("syno_cli.credential_storage.get_credentials") as credentials:
        result = runner.invoke(app, ["doctor", "--json"])
    assert result.exit_code == ExitCode.SUCCESS and not result.stderr, result.output
    credentials.assert_not_called()
    network.assert_awaited_once()
    request = network.call_args.args[0]
    assert str(request.url).startswith("https://office.invalid:8443/webapi/query.cgi?")
    assert json.loads(result.stdout) == {
        "profile": "office",
        "api_count": 3,
        "auth_max_version": 7,
        "advertised_apis": ["SYNO.DownloadStation2.Task", "SYNO.Virtualization.API.Guest"],
    }


@pytest.mark.parametrize("has_optional", [False, True])
def test_doctor_human_output(network: AsyncMock, has_optional: bool) -> None:
    """Отсутствие дополнительных пакетов не мешает проверке подключения."""
    data = {"SYNO.API.Auth": _AUTH}
    if has_optional:
        data["SYNO.Core.System"] = {}
    network.return_value = httpx.Response(200, json={"success": True, "data": data})
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 0, result.output
    assert "сертификат HTTPS проверен" in result.stdout
    assert ("SYNO.Core.System" in result.stdout) == has_optional
    assert "не проверялись" in result.stdout


@pytest.mark.parametrize(
    ("flags", "env"),
    [
        (["--otp"], {}),
        (["--insecure"], {}),
        (["--profile", "missing"], {}),
        ([], {"SYNO_HOST": ""}),
        ([], {"SYNO_SECURE": "false"}),
    ],
)
def test_invalid_options_stop_before_network(
    network: AsyncMock, flags: list[str], env: dict[str, str]
) -> None:
    """Отклоняет неверную конфигурацию до открытия соединения или запроса OTP."""
    result = runner.invoke(app, [*flags, "doctor", "-j"], env=env)
    network.assert_not_called()
    assert result.exit_code == ExitCode.VALIDATION_ERROR and not result.stdout
    assert json.loads(result.stderr)["error"] == "ConfigurationError"


def test_ca_override_and_profile_precedence(tmp_path: Path) -> None:
    """Разовый выбор профиля и CA имеет приоритет и не меняет сохранённые настройки."""
    store = ProfileStore()
    store.add(ConnectionProfile(name="home", host="home.invalid"))
    invalid = tmp_path / "ca.pem"
    invalid.write_text(token_urlsafe())
    args = ["--profile", "home", "--ca-cert", str(invalid), "doctor", "-j"]
    result = runner.invoke(app, args, env={"SYNO_PROFILE": "missing"})
    assert result.exit_code == ExitCode.VALIDATION_ERROR
    assert "PEM" in json.loads(result.stderr)["detail"]
    assert store.load("home").ca_cert is None and store.active() == "default"


@pytest.mark.parametrize(
    "entry",
    [
        {},
        {"path": "auth.cgi"},
        {"maxVersion": 7},
        {"path": "../auth.cgi", "maxVersion": 7},
        {"path": "auth.cgi", "maxVersion": True},
        {"path": "auth.cgi", "maxVersion": 0},
    ],
)
def test_requires_auth_endpoint(network: AsyncMock, entry: dict[str, str | int]) -> None:
    """Некорректный маршрут входа нельзя подменять значениями SDK по умолчанию."""
    network.return_value = httpx.Response(
        200, json={"success": True, "data": {"SYNO.API.Auth": entry}}
    )
    result = runner.invoke(app, ["doctor", "-j"])
    assert result.exit_code == ExitCode.API_ERROR and not result.stdout
    assert "SYNO.API.Auth" in json.loads(result.stderr)["detail"]


@pytest.mark.parametrize(
    ("status", "body", "code", "detail"),
    [
        (200, '{"success":true,"data":{}}', ExitCode.API_ERROR, "SYNO.API.Auth"),
        (200, "<html>private-value</html>", ExitCode.API_ERROR, "query.cgi"),
        (200, '{"success":false,"error":{"code":105}}', ExitCode.AUTH_ERROR, "прав"),
        (302, "private-value", ExitCode.NETWORK_ERROR, "302"),
        (503, "private-value", ExitCode.NETWORK_ERROR, "503"),
    ],
)
def test_doctor_errors(
    network: AsyncMock, status: int, body: str, code: ExitCode, detail: str
) -> None:
    """Возвращает безопасную ошибку, не следует редиректам и не пытается войти."""
    response = httpx.Response(status, content=body, headers={"Location": "https://other.invalid"})
    network.return_value = response
    result = runner.invoke(app, ["doctor", "-j"])
    network.assert_awaited_once()
    assert result.exit_code == code and not result.stdout, result.output
    assert detail in json.loads(result.stderr)["detail"]
    assert "private-value" not in result.stderr and response.is_closed


async def test_size_limit_closes_stream() -> None:
    """Слишком большой ответ отклоняется до разбора и освобождает соединение."""

    async def content() -> AsyncIterator[bytes]:
        yield b"12345678"
        yield b"12345678"
        raise AssertionError("Чтение должно прерваться после превышения лимита")

    response = httpx.Response(200, content=content())
    with (
        patch("syno_cli.client.discovery._MAX_MAP_BYTES", 12),
        patch("syno_cli.client.discovery.DOWNLOAD_CHUNK_SIZE", 8),
        pytest.raises(DsmApiError, match="размер"),
    ):
        await diagnose_connection(transport=httpx.MockTransport(lambda request: response))
    assert response.is_closed


def test_total_timeout(network: AsyncMock) -> None:
    """Общий таймаут ограничивает длительность запроса и останавливает транспорт."""

    async def stalled(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(1)
        raise AssertionError("Ожидалась отмена запроса")

    network.side_effect = stalled
    with patch("syno_cli.diagnostics._DIAGNOSTIC_TIMEOUT_SEC", 0.01):
        result = runner.invoke(app, ["doctor", "--json"])
    network.assert_awaited_once()
    assert result.exit_code == ExitCode.NETWORK_ERROR
    assert "время" in json.loads(result.stderr)["detail"]
