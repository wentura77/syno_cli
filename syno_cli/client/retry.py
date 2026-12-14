"""Ограниченные повторы чтения DSM без изменения состояния сессии."""

import errno
import socket
import ssl
from asyncio import sleep
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from secrets import randbelow
from typing import TypeVar

import httpx

_Result = TypeVar("_Result")
_RETRY_STATUSES = frozenset({408, 429, 502, 503, 504})
_TRANSIENT_ERRNOS = frozenset(
    {
        errno.ECONNABORTED,
        errno.ECONNREFUSED,
        errno.ECONNRESET,
        errno.EPIPE,
        errno.ETIMEDOUT,
        errno.EHOSTUNREACH,
        errno.ENETUNREACH,
    }
)
_BASE_DELAY_SEC = 0.25
_MAX_DELAY_SEC = 5.0
_JITTER_STEPS = 1000

# У DSM даже GET может менять состояние. Новые методы требуют явной проверки семантики.
_READS = frozenset(
    {
        ("SYNO.API.Info", "query"),
        ("SYNO.Core.System", "info"),
        ("SYNO.Core.System.Utilization", "get"),
        ("SYNO.Storage.CGI.Storage", "load_info"),
        ("SYNO.Core.SyslogClient.Log", "list"),
        ("SYNO.Core.SyslogClient.Setting.Log", "list"),
        ("SYNO.Docker.Container", "list"),
        ("SYNO.Docker.Container.Resource", "get"),
        ("SYNO.Docker.Image", "list"),
        ("SYNO.Docker.Project", "list"),
        ("SYNO.Docker.Project", "get_log"),
        ("SYNO.DownloadStation.Task", "list"),
        ("SYNO.DownloadStation2.Task", "list"),
        ("SYNO.DownloadStation.Statistic", "getinfo"),
        ("SYNO.FileStation.List", "list_share"),
        ("SYNO.FileStation.List", "list"),
        ("SYNO.FileStation.Sharing", "list"),
        ("SYNO.FileStation.CopyMove", "status"),
        ("SYNO.Virtualization.Guest", "list"),
        ("SYNO.Virtualization.API.Guest", "list"),
        ("SYNO.Virtualization.Guest.Image", "list"),
        ("SYNO.Virtualization.API.Guest.Image", "list"),
    }
)


def can_retry_read(verb: str, api: str, method: str) -> bool:
    """Разрешает повтор только для известных пар API и метода чтения через GET."""
    return verb == "GET" and (api, method) in _READS


def _permanent_connection_error(error: BaseException) -> bool:
    # HTTPX оборачивает ошибки TLS и DNS в исключения транспорта.
    cause: BaseException | None = error
    seen: set[int] = set()
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        if isinstance(cause, ssl.SSLError) or "CERTIFICATE_VERIFY_FAILED" in str(cause):
            return True
        if isinstance(cause, socket.gaierror):
            return cause.errno != socket.EAI_AGAIN
        cause = cause.__cause__ or cause.__context__
    return False


def _is_transient(error: httpx.HTTPError | OSError) -> bool:
    if isinstance(error, httpx.HTTPStatusError):
        return error.response.status_code in _RETRY_STATUSES
    if _permanent_connection_error(error):
        return False
    if isinstance(error, socket.gaierror):
        return error.errno == socket.EAI_AGAIN
    if isinstance(error, OSError):
        return (
            isinstance(error, (ConnectionError, TimeoutError)) or error.errno in _TRANSIENT_ERRNOS
        )
    return isinstance(
        error,
        (
            httpx.ConnectError,
            httpx.ConnectTimeout,
            httpx.ReadTimeout,
            httpx.ReadError,
            httpx.RemoteProtocolError,
        ),
    )


def _retry_after(response: httpx.Response) -> float:
    raw = response.headers.get("Retry-After", "").strip()
    if not raw:
        return 0.0
    if raw.isascii() and raw.isdecimal():
        return float(raw)
    try:
        until = parsedate_to_datetime(raw)
        if until.tzinfo is None:
            until = until.replace(tzinfo=UTC)
        return max(0.0, (until - datetime.now(UTC)).total_seconds())
    except (ValueError, TypeError, OverflowError):
        # При недопустимом заголовке действует только локальная задержка.
        return 0.0


def _delay(error: httpx.HTTPError | OSError, attempt: int) -> float:
    minimum = _retry_after(error.response) if isinstance(error, httpx.HTTPStatusError) else 0.0
    ceiling = min(_MAX_DELAY_SEC, _BASE_DELAY_SEC * (1 << attempt))
    jitter = randbelow(_JITTER_STEPS) / _JITTER_STEPS
    return max(minimum, ceiling * (1 + jitter) / 2)


class ReadRetries:
    """Счётчик одного чтения. Повторный вход в DSM не обнуляет его."""

    def __init__(self, retries: int) -> None:
        self._limit = retries
        self._used = 0

    async def run(self, operation: Callable[[], Awaitable[_Result]]) -> _Result:
        """Возвращает результат чтения или передаёт последнюю ошибку вызывающему.

        При слишком большом Retry-After запрос не отправляется раньше срока.
        Отмена задачи прерывает как чтение, так и ожидание.
        """
        while True:
            try:
                return await operation()
            except (httpx.HTTPError, OSError) as exc:
                if self._used >= self._limit or not _is_transient(exc):
                    raise
                delay = _delay(exc, self._used)
                if delay > _MAX_DELAY_SEC:
                    raise
                self._used += 1
            await sleep(delay)
