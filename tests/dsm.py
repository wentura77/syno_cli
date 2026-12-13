"""Настройки тестового NAS и чтение параметров запросов MockTransport."""

from pathlib import Path
from secrets import token_urlsafe

import httpx

from syno_cli.config import SynoSettings


def mock_settings(session_file: Path) -> SynoSettings:
    """Создаёт настройки с одноразовым паролем и отдельным файлом сессии."""
    return SynoSettings(
        host="mock-nas", user="test", password=token_urlsafe(), session_file=session_file
    )


def request_params(request: httpx.Request) -> httpx.QueryParams:
    """Возвращает параметры DSM из формы POST или строки запроса."""
    if request.headers.get("content-type") == "application/x-www-form-urlencoded":
        return httpx.QueryParams(request.content)
    return request.url.params
