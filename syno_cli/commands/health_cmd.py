"""Однократная проверка здоровья NAS с кодами завершения для мониторинга."""

import asyncio
import sys
from typing import Annotated

import typer
from pydantic import ValidationError

from syno_cli.commands.common import console, emit_output, local_command
from syno_cli.commands.connection import health_factory, health_targets
from syno_cli.exceptions import ConfigurationError
from syno_cli.models.health import HealthLevel, HealthThresholds, Limits
from syno_cli.monitoring import DEFAULT_HEALTH_TIMEOUT, check_health
from syno_cli.views.health import render_health

_DEFAULTS = HealthThresholds()
_MONITOR_EXIT = {
    HealthLevel.OK: 0,
    HealthLevel.WARNING: 1,
    HealthLevel.CRITICAL: 2,
    HealthLevel.UNKNOWN: 3,
}


@local_command
def health(
    target: Annotated[
        list[str] | None, typer.Option("--target", help="Имя профиля. Можно повторять.")
    ] = None,
    is_all: bool = typer.Option(False, "--all", help="Все именованные профили, без default"),
    system_warn: int = typer.Option(
        _DEFAULTS.system.warning, "--system-warn", help="Температура NAS, °C"
    ),
    system_crit: int = typer.Option(
        _DEFAULTS.system.critical, "--system-crit", help="Критическая температура NAS, °C"
    ),
    cpu_warn: int = typer.Option(_DEFAULTS.cpu.warning, "--cpu-warn", help="Температура CPU, °C"),
    cpu_crit: int = typer.Option(
        _DEFAULTS.cpu.critical, "--cpu-crit", help="Критическая температура CPU, °C"
    ),
    disk_warn: int = typer.Option(
        _DEFAULTS.disk.warning, "--disk-warn", help="Температура диска, °C"
    ),
    disk_crit: int = typer.Option(
        _DEFAULTS.disk.critical, "--disk-crit", help="Критическая температура диска, °C"
    ),
    volume_warn: int = typer.Option(
        _DEFAULTS.volume.warning, "--volume-warn", help="Заполнение тома, %"
    ),
    volume_crit: int = typer.Option(
        _DEFAULTS.volume.critical, "--volume-crit", help="Критическое заполнение тома, %"
    ),
    timeout: float = typer.Option(
        DEFAULT_HEALTH_TIMEOUT, "--timeout", help="Лимит на один NAS в секундах"
    ),
    json_output: bool = typer.Option(
        False, "--json", "-j", help="Вывести сводку и проверки в JSON"
    ),
) -> None:
    """Проверяет выбранные NAS и возвращает код 0, 1, 2 или 3 по итоговому состоянию."""
    names = health_targets(target or [], is_all)
    try:
        thresholds = HealthThresholds(
            system=Limits(warning=system_warn, critical=system_crit),
            cpu=Limits(warning=cpu_warn, critical=cpu_crit),
            disk=Limits(warning=disk_warn, critical=disk_crit),
            volume=Limits(warning=volume_warn, critical=volume_crit),
        )
    except ValidationError:
        raise ConfigurationError(
            "Требуется 0 < warn < crit. Для заполнения тома crit не выше 100%."
        ) from None
    report = asyncio.run(
        check_health(names, thresholds=thresholds, timeout=timeout, client_factory=health_factory())
    )
    emit_output(report, json_output, lambda _: render_health(report, console))
    sys.exit(_MONITOR_EXIT[report.status])
