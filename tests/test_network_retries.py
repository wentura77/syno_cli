"""Границы безопасного повтора GET, таймауты SDK и изоляция настроек CLI."""

import asyncio
import json
import socket
import ssl
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path
from secrets import token_urlsafe
from unittest.mock import patch

import httpx
import pytest
from pydantic import JsonValue, ValidationError
from typer.testing import CliRunner

from syno_cli import DsmApiError, NetworkPolicy, SynoDSM
from syno_cli.client import retry
from syno_cli.commands.main import app
from syno_cli.constants import UPLOAD_WRITE_TIMEOUT_SEC
from tests.dsm import mock_settings, request_params

runner = CliRunner()
_SYSTEM = "SYNO.Core.System"
Response = httpx.Response | httpx.HTTPError | OSError


class Scenario:
    """Очередь ответов для одного клиента, включая отказы транспорта."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.responses: list[Response] = []
        self.requests: list[httpx.Request] = []
        self.delays: list[float] = []

    async def pause(self, seconds: float) -> None:
        """Фиксирует задержку без ожидания по часам."""
        self.delays.append(seconds)

    def send(self, request: httpx.Request) -> httpx.Response:
        """Возвращает очередной результат или прерывает тест при лишнем запросе."""
        self.requests.append(request)
        result = self.responses.pop(0)
        if isinstance(result, httpx.Response):
            return result
        raise result

    def open(self, *responses: Response, policy: NetworkPolicy = NetworkPolicy()) -> SynoDSM:
        """Открывает SDK с готовой сессией без обращения к сети."""
        self.responses.extend(responses)
        nas = SynoDSM(
            settings=mock_settings(self.path),
            transport=httpx.MockTransport(self.send),
            network=policy,
        )
        nas.base.sid = "active"
        nas.base.api_map = {_SYSTEM: {}}
        return nas


@pytest.fixture
def scenario(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Scenario:
    """Изолирует кэш и заменяет только паузу между сетевыми попытками."""
    script = Scenario(tmp_path / "sid")
    monkeypatch.setattr(retry, "sleep", script.pause)
    return script


def _success() -> httpx.Response:
    return httpx.Response(200, json={"success": True, "data": {"model": "NAS"}})


def _error(code: int) -> httpx.Response:
    return httpx.Response(200, json={"success": False, "error": {"code": code}})


@pytest.mark.parametrize("status", [408, 429, 502, 503, 504])
async def test_transient_http_error(scenario: Scenario, status: int) -> None:
    """Повтор сохраняет запрос, маршрут, сессию и индивидуальный таймаут."""
    async with scenario.open(httpx.Response(status), _success()) as nas:
        data = await nas.base.request(
            _SYSTEM, "info", params={"flag": True}, timeout=httpx.Timeout(7)
        )
        assert data == {"model": "NAS"}
        assert nas.base.sid == "active"
    first, second = scenario.requests
    assert first.url == second.url and first.headers["cookie"] == second.headers["cookie"]
    assert second.extensions["timeout"]["read"] == 7
    assert len(scenario.delays) == 1


@pytest.mark.parametrize(
    "failure",
    [
        httpx.ConnectError("refused"),
        httpx.ConnectTimeout("connect"),
        httpx.ReadTimeout("read"),
        httpx.ReadError("closed"),
        httpx.RemoteProtocolError("unexpected eof"),
        ConnectionResetError("reset"),
        TimeoutError(),
        socket.gaierror(socket.EAI_AGAIN, "later"),
    ],
)
async def test_transient_io(scenario: Scenario, failure: httpx.HTTPError | OSError) -> None:
    """Временные ошибки чтения допускают ограниченные повторы без входа."""
    async with scenario.open(failure, httpx.Response(502), _success()) as nas:
        assert (await nas.core.system_info()).model == "NAS"
    first, second = scenario.delays
    assert 0.125 <= first <= 0.25 <= second <= 0.5
    assert all(r.method == "GET" for r in scenario.requests)


@pytest.mark.parametrize(
    "failure",
    [
        httpx.ConnectError("CERTIFICATE_VERIFY_FAILED"),
        httpx.PoolTimeout("pool"),
        httpx.WriteError("write"),
        httpx.DecodingError("encoding"),
        socket.gaierror(socket.EAI_NONAME, "permanent"),
        PermissionError("denied"),
    ],
)
async def test_permanent_error(scenario: Scenario, failure: httpx.HTTPError | OSError) -> None:
    """Ошибки конфигурации, очереди, декодирования и постоянные сбои DNS не повторяются."""
    async with scenario.open(failure) as nas:
        with pytest.raises(type(failure)):
            await nas.core.system_info()
        assert nas.base.sid == "active"
    assert not scenario.delays


@pytest.mark.parametrize(
    "cause", [ssl.SSLError("handshake"), socket.gaierror(socket.EAI_NONAME, "missing")]
)
async def test_wrapped_error(scenario: Scenario, cause: OSError) -> None:
    """Вложенные ошибки TLS и DNS учитываются и при общей ошибке HTTPX."""
    error = httpx.ConnectError("transport")
    error.__cause__ = cause
    async with scenario.open(error) as nas:
        with pytest.raises(httpx.ConnectError):
            await nas.core.system_info()
    assert not scenario.delays


@pytest.mark.parametrize("status", [301, 400, 401, 403, 404, 409, 500, 501])
async def test_http_without_retry(scenario: Scenario, status: int) -> None:
    """Перенаправления, ошибки доступа и другие ответы вне списка возвращаются сразу."""
    async with scenario.open(httpx.Response(status)) as nas:
        with pytest.raises(httpx.HTTPStatusError):
            await nas.core.system_info()
    assert not scenario.delays


@pytest.mark.parametrize("code", [105, 400, 408, 503])
async def test_dsm_is_not_http(scenario: Scenario, code: int) -> None:
    """Коды JSON-ответа DSM не интерпретируются как статусы HTTP."""
    async with scenario.open(_error(code)) as nas:
        with pytest.raises(DsmApiError) as error:
            await nas.core.system_info()
        assert error.value.code == code and nas.base.sid == "active"
    assert not scenario.delays


@pytest.mark.parametrize("limit", [0, 1, 2, 5])
async def test_exhaustion(scenario: Scenario, limit: int) -> None:
    """Число повторов не включает первую попытку. Наружу выходит последняя ошибка."""
    failures = [httpx.ReadError(str(i)) for i in range(limit + 1)]
    async with scenario.open(*failures, policy=NetworkPolicy(retries=limit)) as nas:
        with pytest.raises(httpx.ReadError) as exc:
            await nas.core.system_info()
        assert exc.value is failures[-1] and nas.base.sid == "active"
    assert len(scenario.requests) == limit + 1 and len(scenario.delays) == limit


async def test_reauth_does_not_reset_limit(scenario: Scenario) -> None:
    """Лимит сетевых повторов не умножается после явного истечения SID."""
    login = httpx.Response(200, json={"success": True, "data": {"sid": "next"}})
    async with scenario.open(
        httpx.Response(503),
        _error(119),
        login,
        httpx.Response(502),
        policy=NetworkPolicy(retries=1),
    ) as nas:
        with pytest.raises(httpx.HTTPStatusError) as exc:
            await nas.core.system_info()
        assert exc.value.response.status_code == 502 and nas.base.sid == "next"
    assert [request_params(req)["method"] for req in scenario.requests] == [
        "info",
        "info",
        "login",
        "info",
    ]
    assert len(scenario.delays) == 1


@pytest.mark.parametrize(
    ("verb", "api", "method"),
    [
        ("POST", _SYSTEM, "info"),
        ("POST", "SYNO.Docker.Container", "restart"),
        ("GET", _SYSTEM, "shutdown"),
        ("GET", "custom", "list"),
        ("GET", "SYNO.FileStation.Delete", "delete"),
    ],
)
async def test_unapproved_replay(scenario: Scenario, verb: str, api: str, method: str) -> None:
    """Метод HTTP или знакомое имя само по себе не разрешает повтор."""
    async with scenario.open(httpx.Response(503)) as nas:
        with pytest.raises(httpx.HTTPStatusError):
            await nas.base.request(api, method, http_method=verb)
    assert len(scenario.requests) == 1 and not scenario.delays


async def test_no_upload_download_or_batch_replay(scenario: Scenario, tmp_path: Path) -> None:
    """Файлы и пакетная операция отправляются один раз даже при таймауте."""
    policy = NetworkPolicy(connect_timeout=2, read_timeout=9)
    async with scenario.open(*(httpx.ReadTimeout("error") for _ in range(3)), policy=policy) as nas:
        with pytest.raises(httpx.ReadTimeout):
            await nas.files.upload_file(tmp_path / "local", "/share", content_stream=b"data")
        with pytest.raises(httpx.ReadTimeout):
            await nas.files.download_file("/share/file", tmp_path / "local")
        with pytest.raises(httpx.ReadTimeout):
            await nas.base.request_batch("SYNO.DownloadStation.Task", "delete", {})
    assert not scenario.delays and len(scenario.requests) == 3
    for request in scenario.requests:
        assert request.extensions["timeout"]["read"] == 9
        assert request.extensions["timeout"]["connect"] == 2
    assert scenario.requests[0].extensions["timeout"]["write"] == UPLOAD_WRITE_TIMEOUT_SEC


@pytest.mark.parametrize(
    "header", ["2", "0", "invalid", "Wed, 21 Oct 2015 07:28:00 GMT", "Sun Nov  6 08:49:37 1994"]
)
async def test_retry_after(scenario: Scenario, header: str) -> None:
    """Retry-After задаёт минимальную паузу, некорректная или прошедшая дата не мешает чтению."""
    async with scenario.open(
        httpx.Response(429, headers={"Retry-After": header}), _success()
    ) as nas:
        await nas.core.system_info()
    (delay,) = scenario.delays
    assert delay == 2 if header == "2" else 0 < delay <= 0.25


@pytest.mark.parametrize("header", ["6", "999999999999999999999999999", "date"])
async def test_retry_after_too_long(scenario: Scenario, header: str) -> None:
    """Слишком долгую задержку нельзя округлять вниз и обращаться раньше времени."""
    if header == "date":
        header = format_datetime(datetime.now(UTC) + timedelta(days=1), usegmt=True)
    async with scenario.open(httpx.Response(503, headers={"Retry-After": header})) as nas:
        with pytest.raises(httpx.HTTPStatusError):
            await nas.core.system_info()
    assert not scenario.delays


async def test_discovery_retry_and_login_once(scenario: Scenario) -> None:
    """Восстановление карты API разрешено. Неопределённый результат входа не повторяется."""
    mapping = httpx.Response(200, json={"success": True, "data": {}})
    async with scenario.open(httpx.Response(503), mapping, httpx.ConnectTimeout("timeout")) as nas:
        nas.base.api_map = {}
        nas.base.sid = None
        with pytest.raises(httpx.ConnectTimeout):
            await nas.core.system_info()
    assert [request_params(r)["method"] for r in scenario.requests] == ["query", "query", "login"]


@pytest.mark.parametrize("status", [401, 429, 503])
async def test_discovery_refusal(scenario: Scenario, status: int) -> None:
    """Отказ прокси не превращается в запрос с паролем."""
    async with scenario.open(httpx.Response(status), policy=NetworkPolicy(retries=0)) as nas:
        nas.base.api_map = {}
        nas.base.sid = None
        with pytest.raises(httpx.HTTPStatusError):
            await nas.core.system_info()
    assert [req.method for req in scenario.requests] == ["GET"]


async def test_cancel_backoff(scenario: Scenario, monkeypatch: pytest.MonkeyPatch) -> None:
    """Отмена во время задержки прерывает опрос и освобождает клиент."""
    started = asyncio.Event()

    async def wait(seconds: float) -> None:
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(retry, "sleep", wait)
    async with scenario.open(httpx.Response(429)) as nas:
        async with asyncio.timeout(2):
            task = asyncio.create_task(nas.core.system_info())
            await started.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
    assert len(scenario.requests) == 1 and nas.base.client.is_closed


@pytest.mark.parametrize(
    ("option", "value"),
    [
        ("--retries", "-1"),
        ("--retries", "6"),
        ("--connect-timeout", "0"),
        ("--read-timeout", "nan"),
        ("--read-timeout", "inf"),
    ],
)
def test_bad_flags(option: str, value: str) -> None:
    """Ошибки ввода завершаются до подключения к NAS."""
    with patch("syno_cli.commands.connection.SynoDSM") as factory:
        result = runner.invoke(app, [option, value, "status"])
        factory.assert_not_called()
    assert result.exit_code == 2, result.output


def test_bad_policy() -> None:
    """Отрицательные лимиты и бесконечные таймауты недопустимы в SDK."""
    with pytest.raises(ValidationError):
        NetworkPolicy(retries=-1)
    with pytest.raises(ValidationError):
        NetworkPolicy(connect_timeout=float("inf"))


def test_cli_scoped_timeouts() -> None:
    """Опции относятся к конкретному вызову CLI, включая опрос именованных NAS."""
    secret = token_urlsafe()
    flags = ["--connect-timeout", "3", "--read-timeout", "12.5", "--retries", "0"]
    with patch(
        "syno_cli.commands.connection.SynoDSM", side_effect=httpx.ConnectError(secret)
    ) as factory:
        result = runner.invoke(app, [*flags, "health", "--target", "office", "-j"])
        assert result.exit_code == 3 and secret not in result.output
        assert factory.call_args.kwargs["network"] == NetworkPolicy(
            retries=0, connect_timeout=3, read_timeout=12.5
        )
        result = runner.invoke(app, ["status", "-j"])
        assert result.exit_code == 4 and secret not in result.output
        assert json.loads(result.stderr)["error"] == "NetworkError"
        assert factory.call_args.kwargs["network"] == NetworkPolicy()


async def test_discovery_dsm_denial(scenario: Scenario) -> None:
    """Прямой запрет DSM на получение карты не заменяется попыткой входа."""
    async with scenario.open(_error(105)) as nas:
        nas.base.sid = None
        nas.base.api_map = {}
        with pytest.raises(DsmApiError) as error:
            await nas.core.system_info()
        assert error.value.code == 105
    assert len(scenario.requests) == 1 and not scenario.delays


async def test_stable_query_and_concurrent_read(
    scenario: Scenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Пауза не удерживает блокировку сессии, изменение списка не влияет на повтор."""
    waiting = asyncio.Event()
    release = asyncio.Event()
    additional: list[JsonValue] = ["size"]
    params = {"additional": additional}

    async def pause(seconds: float) -> None:
        waiting.set()
        await release.wait()

    monkeypatch.setattr(retry, "sleep", pause)
    async with scenario.open(httpx.Response(502), _success(), _success()) as nas:
        async with asyncio.timeout(2):
            first = asyncio.create_task(
                nas.base.request("SYNO.FileStation.List", "list", params=params)
            )
            await waiting.wait()
            additional.append("time")
            assert (await nas.core.system_info()).model == "NAS"
            release.set()
            await first
    original, other, repeated = scenario.requests
    assert original.url == repeated.url and other.url != repeated.url


async def test_independent_limits(scenario: Scenario) -> None:
    """Каждая операция получает собственный лимит и сохраняет действующий SID."""
    async with scenario.open(
        httpx.Response(503),
        _success(),
        httpx.Response(429),
        _success(),
        policy=NetworkPolicy(retries=1),
    ) as nas:
        await nas.core.system_info()
        await nas.core.system_info()
    assert len(scenario.delays) == 2
