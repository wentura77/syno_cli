"""Ограниченный по времени параллельный опрос профилей NAS с независимыми результатами."""

import asyncio
import math
from collections.abc import Callable, Sequence
from typing import TypeAlias

import httpx
from keyring.errors import KeyringError
from pydantic import ValidationError

from syno_cli.client.auth import AUTH_API
from syno_cli.exceptions import ConfigurationError, DsmApiError, DsmAuthError
from syno_cli.facade import SynoDSM
from syno_cli.health import storage_checks, system_checks
from syno_cli.models.health import (
    FailureReason,
    HealthCheck,
    HealthLevel,
    HealthReport,
    HealthThresholds,
    Metric,
    NasHealth,
)
from syno_cli.models.profile import DEFAULT_PROFILE, profile_name

ClientFactory: TypeAlias = Callable[[str], SynoDSM]
DEFAULT_HEALTH_TIMEOUT = 30.0
_MAX_PARALLEL = 4
_PERMISSION_DENIED = 105
_PROBE_ERRORS = (
    DsmApiError,
    ConfigurationError,
    ValidationError,
    KeyringError,
    httpx.HTTPError,
    OSError,
)


def _client(profile: str) -> SynoDSM:
    return SynoDSM(profile=profile)


def _failure(metric: Metric, error: Exception) -> HealthCheck:
    reason: FailureReason
    code: int | None = None
    if isinstance(error, DsmApiError):
        code = error.code
        reason = "auth" if isinstance(error, DsmAuthError) else "api"
    elif isinstance(error, (httpx.TimeoutException, TimeoutError)):
        reason = "timeout"
    elif isinstance(error, (ConfigurationError, ValidationError, KeyringError)):
        reason = "configuration"
    elif isinstance(error, httpx.HTTPStatusError):
        reason, code = "http", error.response.status_code
    else:
        reason = "network"
    return HealthCheck(metric=metric, status=HealthLevel.UNKNOWN, error=reason, code=code)


async def _system(nas: SynoDSM, thresholds: HealthThresholds) -> tuple[HealthCheck, ...]:
    try:
        info = await nas.core.system_info()
    except DsmApiError as exc:
        # Не повторяем вход после отклонения учётных данных. Права на два API могут различаться.
        if isinstance(exc, DsmAuthError) and (
            exc.api_name == AUTH_API or exc.code != _PERMISSION_DENIED
        ):
            raise
        return (_failure(Metric.SYSTEM, exc),)
    return system_checks(info, thresholds)


async def _probe(
    name: str,
    factory: ClientFactory,
    thresholds: HealthThresholds,
    timeout: float,
    slots: asyncio.Semaphore,
) -> NasHealth:
    checks: list[HealthCheck] = []
    metric = Metric.CONNECTION
    async with slots:
        try:
            async with asyncio.timeout(timeout), factory(name) as nas:
                metric = Metric.SYSTEM
                checks.extend(await _system(nas, thresholds))
                metric = Metric.STORAGE
                storage = await nas.core.storage_info()
                checks.extend(storage_checks(storage, thresholds))
        except _PROBE_ERRORS as exc:
            checks.append(_failure(metric, exc))
    return NasHealth.summarize(name, checks)


async def check_health(
    profiles: str | Sequence[str] = DEFAULT_PROFILE,
    *,
    thresholds: HealthThresholds = HealthThresholds(),
    timeout: float = DEFAULT_HEALTH_TIMEOUT,
    client_factory: ClientFactory = _client,
) -> HealthReport:
    """Возвращает отчёт по одному или нескольким NAS, сохраняя частичные результаты.

    Args:
        profiles: Имя или последовательность имён. Дубликаты опрашиваются один раз.
        thresholds: Включительные пороги температур и заполнения.
        timeout: Лимит опроса одного NAS в секундах после выхода из очереди.
        client_factory: Фабрика нового клиента по имени профиля. Опрос закрывает клиент.

    Raises:
        ConfigurationError: Пустой список, некорректное имя или таймаут.
    """
    names = (profiles,) if isinstance(profiles, str) else profiles
    if not names or not math.isfinite(timeout) or timeout <= 0:
        raise ConfigurationError("Укажите профиль NAS и положительный таймаут в секундах.")
    targets = dict.fromkeys(profile_name(name) for name in names)
    slots = asyncio.Semaphore(_MAX_PARALLEL)
    async with asyncio.TaskGroup() as group:
        tasks = [
            group.create_task(_probe(name, client_factory, thresholds, timeout, slots))
            for name in targets
        ]
    return HealthReport.summarize(thresholds, (task.result() for task in tasks))
