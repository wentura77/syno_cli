"""Терминальный отчёт о состоянии NAS с отдельным статусом каждой проверки."""

from rich.console import Console
from rich.table import Table
from rich.text import Text

from syno_cli.models.health import HealthCheck, HealthLevel, HealthReport, Metric

_LABELS = {
    Metric.SYSTEM_TEMP: "Температура NAS",
    Metric.CPU_TEMP: "Температура CPU",
    Metric.DISK_TEMP: "Температура диска",
    Metric.DISK: "Диск",
    Metric.SMART: "SMART",
    Metric.RAID: "Пул RAID",
    Metric.VOLUME: "Том",
    Metric.VOLUME_USAGE: "Заполнение",
    Metric.CONNECTION: "Подключение",
    Metric.SYSTEM: "Система",
    Metric.STORAGE: "Хранилище",
}
_ERRORS = {
    "auth": "Ошибка входа или прав",
    "api": "Ошибка API",
    "network": "Ошибка сети или TLS",
    "http": "Ошибка HTTP",
    "configuration": "Проверьте настройки",
    "timeout": "Истекло время ожидания",
}
_STYLES = {
    HealthLevel.OK: "green",
    HealthLevel.WARNING: "bold yellow",
    HealthLevel.CRITICAL: "bold red",
    HealthLevel.UNKNOWN: "cyan",
}


def _status(level: HealthLevel) -> Text:
    return Text(level.value.upper(), style=_STYLES[level])


def _value(check: HealthCheck) -> str:
    if check.error:
        suffix = f" ({check.code})" if check.code is not None else ""
        return _ERRORS.get(check.error, "Ошибка проверки") + suffix
    if isinstance(check.value, float):
        unit = "%" if check.metric == Metric.VOLUME_USAGE else " °C"
        return f"{check.value:.2f}".rstrip("0").rstrip(".") + unit
    return check.value or "Нет данных"


def render_health(report: HealthReport, console: Console) -> None:
    """Выводит в переданную консоль сводку и таблицу измерений каждого профиля."""
    console.print("Итог", _status(report.status))
    for profile in report.profiles:
        title = Text.assemble(profile.profile, " · ", _status(profile.status))
        table = Table("Объект", "Проверка", "Значение", "Статус", title=title, title_justify="left")
        for item in profile.checks:
            device = item.device or "NAS"
            if item.raid_type:
                device += f" ({item.raid_type})"
            table.add_row(
                Text(device), _LABELS[item.metric], Text(_value(item)), _status(item.status)
            )
        console.print(table)
