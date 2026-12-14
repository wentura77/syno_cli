"""Проверка HTTPS и публичной карты API DSM без входа и доступа к хранилищам секретов."""

import asyncio
from pathlib import Path

import httpx
from pydantic import BaseModel, ConfigDict

from syno_cli.client import discovery
from syno_cli.client.auth import AUTH_API
from syno_cli.client.transport import create_client
from syno_cli.config import SynoSettings
from syno_cli.exceptions import ConfigurationError
from syno_cli.models.network import NetworkPolicy
from syno_cli.models.profile import DEFAULT_PROFILE
from syno_cli.profiles import resolve_settings

_DIAGNOSTIC_TIMEOUT_SEC = 15.0
# В отчёт попадают только известные SDK имена, а не произвольные поля ответа DSM.
_KNOWN_APIS = (
    "SYNO.Core.System",
    "SYNO.Core.System.Utilization",
    "SYNO.Storage.CGI.Storage",
    "SYNO.Core.SyslogClient.Log",
    "SYNO.Core.SyslogClient.Setting.Log",
    "SYNO.FileStation.List",
    "SYNO.Docker.Container",
    "SYNO.Docker.Project",
    "SYNO.DownloadStation.Task",
    "SYNO.DownloadStation2.Task",
    "SYNO.Virtualization.Guest",
    "SYNO.Virtualization.API.Guest",
)


class ConnectionReport(BaseModel):
    """Результат успешной проверки TLS и карты API без проверки прав пользователя."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    profile: str
    api_count: int
    auth_max_version: int
    advertised_apis: tuple[str, ...]


def _settings(profile: str, ca_cert: Path | None) -> SynoSettings:
    config = resolve_settings(profile, None, {"ca_cert": ca_cert} if ca_cert else {})
    if not config.host:
        raise ConfigurationError("Укажите адрес NAS в SYNO_HOST или выполните syno_cli init.")
    if not config.secure:
        raise ConfigurationError("Для проверки сертификата включите HTTPS через SYNO_SECURE=true.")
    return config


async def diagnose_connection(
    *,
    profile: str = DEFAULT_PROFILE,
    ca_cert: Path | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    network: NetworkPolicy = NetworkPolicy(),
) -> ConnectionReport:
    """Проверяет доступность DSM одним запросом SYNO.API.Info и возвращает отчёт.

    Args:
        profile: Имя NAS или default для настроек окружения и config.env.
        ca_cert: Дополнительный PEM-файл вместо CA из настроек.
        transport: Подменяемый транспорт HTTPX для автономных тестов.
        network: Таймауты HTTPX. Диагностика всегда выполняется без повторов.

    Raises:
        ConfigurationError: Неверный профиль, адрес или параметры HTTPS.
        DsmApiError: DSM отклонил запрос или не объявил корректный SYNO.API.Auth.
        httpx.HTTPError: Ошибка сети, TLS, HTTP или истёк срок проверки.
    """
    config = _settings(profile, ca_cert)
    async with create_client(config, transport, is_insecure=False, network=network) as client:
        try:
            async with asyncio.timeout(_DIAGNOSTIC_TIMEOUT_SEC):
                api_map = await discovery.discover(client)
        except TimeoutError:
            raise httpx.TimeoutException("Истекло время проверки DSM.") from None
    return ConnectionReport(
        profile=profile,
        api_count=len(api_map),
        auth_max_version=discovery.advertised_version(api_map, AUTH_API),
        advertised_apis=tuple(api for api in _KNOWN_APIS if api in api_map),
    )
