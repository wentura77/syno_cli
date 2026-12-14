"""Настройка HTTPX и передача параметров DSM через GET, POST и multipart."""

import json

import httpx

from syno_cli.client.protocol import ApiCall, Files, Parameters, parse_payload
from syno_cli.client.tls import create_ssl_context
from syno_cli.config import SynoSettings
from syno_cli.constants import (
    DEFAULT_TIMEOUT_SEC,
    KEEPALIVE_EXPIRY_SEC,
    MAX_KEEPALIVE_CONNECTIONS,
)
from syno_cli.models.base import ApiResult
from syno_cli.models.network import NetworkPolicy


def create_client(
    config: SynoSettings,
    transport: httpx.AsyncBaseTransport | None,
    is_insecure: bool,
    network: NetworkPolicy = NetworkPolicy(),
) -> httpx.AsyncClient:
    """Создаёт HTTP-клиент DSM с ограничениями соединений и таймаутами.

    Args:
        config: Проверенные настройки NAS.
        transport: Подменяемый транспорт HTTPX.
        is_insecure: Разрешено ли отключить проверку сертификата.
        network: Таймауты подключения и ожидания данных в секундах.

    Returns:
        Клиент, который вызывающая сторона обязана закрыть через aclose.

    Raises:
        ConfigurationError: Несовместимые настройки TLS.
    """
    context = create_ssl_context(
        is_secure=config.secure, ca_cert=config.ca_cert, is_insecure=is_insecure
    )
    return httpx.AsyncClient(
        base_url=config.base_url,
        verify=context,
        timeout=httpx.Timeout(
            DEFAULT_TIMEOUT_SEC, connect=network.connect_timeout, read=network.read_timeout
        ),
        limits=httpx.Limits(
            max_keepalive_connections=MAX_KEEPALIVE_CONNECTIONS,
            keepalive_expiry=KEEPALIVE_EXPIRY_SEC,
        ),
        headers={"Connection": "close"},
        transport=transport,
        follow_redirects=False,
    )


def serialize(params: Parameters) -> dict[str, str]:
    """Преобразует параметры DSM в строки, исключая None и служебные поля."""
    return {
        key: json.dumps(value) if isinstance(value, (dict, list, bool)) else str(value)
        for key, value in params.items()
        if value is not None and key not in {"api", "version", "method", "_sid"}
    }


def can_replay(files: Files | None) -> bool:
    """Разрешает повтор multipart только для байтов, строк и перематываемых потоков."""
    for part in (files or {}).values():
        content = part[1] if isinstance(part, tuple) else part
        if not isinstance(content, (bytes, str)) and not content.seekable():
            return False
    return True


async def send(
    client: httpx.AsyncClient,
    call: ApiCall,
    fields: dict[str, str],
    http_method: str,
    files: Files | None,
    timeout: httpx.Timeout | None,
) -> ApiResult:
    """Передаёт один запрос и возвращает проверенные данные DSM.

    Args:
        client: Общий клиент HTTPX.
        call: Маршрут и текущая сессия.
        fields: Сериализованные параметры без служебных полей DSM.
        http_method: GET или POST.
        files: Части multipart для загрузки.
        timeout: Индивидуальные таймауты запроса.

    Raises:
        DsmApiError: Отказ DSM или некорректный ответ.
        httpx.HTTPError: Ошибка HTTP или транспорта.
        OSError: Системная ошибка ввода-вывода. Исход POST может быть неизвестен.
    """
    limit = timeout or client.timeout
    if http_method == "POST":
        form = fields if files else {**call.routing, **fields}
        response = await client.post(
            call.path,
            params=call.routing if files else None,
            data={**form, "_sid": call.sid},
            files=files,
            headers=call.headers,
            timeout=limit,
        )
    else:
        response = await client.get(
            call.path, params={**call.routing, **fields}, headers=call.headers, timeout=limit
        )
    response.raise_for_status()
    return parse_payload(response.content, call.api)
