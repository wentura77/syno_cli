"""Представление параметров DSM Container Manager и Docker Engine для CLI."""

from typing import Final

from pydantic import JsonValue
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from syno_cli.models.base import ApiData
from syno_cli.models.docker import ContainerInspection, NetworkSettings
from syno_cli.views.formatters import colorize_status, format_bytes

_EMPTY: Final = "—"
_ENV_LIMIT: Final = 10
_MASK: Final = "***"


def _masked_entry(entry: str) -> str:
    name, separator, _ = entry.partition("=")
    return f"{name}={_MASK}" if separator and name else _MASK


def _masked_variables(value: JsonValue) -> JsonValue:
    if value is None:
        return None
    if not isinstance(value, list):
        return _MASK
    entries: list[JsonValue] = []
    for item in value:
        if isinstance(item, dict):
            name = item.get("key")
            entries.append({"key": name if isinstance(name, str) else _MASK, "value": _MASK})
        else:
            entries.append(_masked_entry(item) if isinstance(item, str) else _MASK)
    return entries


def _hide_environment(value: JsonValue) -> None:
    # Дополнительные поля DSM могут дублировать ENV за пределами profile и details.
    if isinstance(value, list):
        for item in value:
            _hide_environment(item)
    if not isinstance(value, dict):
        return
    for key, entry in value.items():
        if key in {"Env", "env_variables"}:
            value[key] = _masked_variables(entry)
        else:
            _hide_environment(entry)


def inspection_output(info: ContainerInspection) -> ApiData:
    """Возвращает копию ответа для CLI без значений Env и env_variables."""
    result = info.as_data()
    _hide_environment(result)
    return result


def _environment(info: ContainerInspection) -> str:
    variables = [f"{item.get('key')}={_MASK}" for item in info.profile.env_variables]
    if not variables:
        variables = [_masked_entry(entry) for entry in info.details.config.env or []]
    suffix = "\n..." if len(variables) > _ENV_LIMIT else ""
    return "\n".join(variables[:_ENV_LIMIT]) + suffix or _EMPTY


def _addresses(settings: NetworkSettings, field: str, fallback: str | None) -> str:
    addresses = [
        f"{network[field]} [{name}]"
        for name, network in settings.networks.items()
        if network and network.get(field)
    ]
    return ", ".join(addresses) or fallback or ""


def _ports(info: ContainerInspection) -> str:
    ports = []
    for binding in info.profile.port_bindings:
        protocol = binding.get("type") or binding.get("protocol") or "tcp"
        ports.append(f"{binding.get('host_port')}:{binding.get('container_port')}/{protocol}")
    if ports:
        return ", ".join(ports)
    return (
        ", ".join(
            f"{binding['HostPort']}:{target}"
            for target, bindings in info.details.networks.ports.items()
            for binding in bindings or []
            if binding.get("HostPort")
        )
        or _EMPTY
    )


def _mounts(info: ContainerInspection) -> str:
    mounts = [
        f"{item.get('host_volume_file')} -> {item.get('mount_point')}"
        for item in info.profile.volume_bindings
    ]
    if not mounts:
        mounts = [
            f"{item.get('Source')} -> {item.get('Destination')}" for item in info.details.mounts
        ]
    return "\n".join(mounts) or _EMPTY


def _add_network(table: Table, info: ContainerInspection) -> None:
    settings = info.details.networks
    networks = ", ".join(name for name, data in settings.networks.items() if data is not None)
    addresses = _addresses(settings, "IPAddress", settings.ip_address)
    mac = _addresses(settings, "MacAddress", settings.mac_address)
    table.add_row("Сеть (Network):", Text(networks or info.profile.network_mode or "bridge"))
    table.add_row(
        "IP-адрес:", Text(addresses, style="bold green") if addresses else "— (host / без IP)"
    )
    table.add_row("MAC-адрес:", Text(mac or _EMPTY, style="dim"))
    table.add_row("Проброс портов:", Text(_ports(info)))


def _add_configuration(table: Table, info: ContainerInspection) -> None:
    profile, details = info.profile, info.details
    command = profile.cmd or details.exe_cmd or details.config.cmd
    image = profile.image or details.config.image or info.image or _EMPTY
    memory = int(profile.memory_limit or details.host_config.memory or info.memory_limit or 0)
    priority = profile.cpu_priority or details.host_config.cpu_shares or "По умолчанию"
    table.add_row("Образ (Image):", Text(image))
    table.add_row(
        "Команда (CMD):",
        Text(" ".join(command) if isinstance(command, list) else command or _EMPTY),
    )
    table.add_row("Автозапуск:", "Да" if profile.is_auto_start or profile.enabled else "Нет")
    table.add_row("Лимит памяти RAM:", format_bytes(memory) if memory else "Без ограничений")
    table.add_row("Приоритет CPU:", Text(str(priority)))


def inspection_panel(info: ContainerInspection) -> Panel:
    """Создаёт панель Rich из проверенной модели без интерпретации разметки DSM."""
    name = (info.profile.name or info.details.name or info.name or _EMPTY).lstrip("/")
    status = str(info.details.state.get("Status") or info.details.status or "unknown")
    table = Table(show_header=False, box=None, padding=(0, 2))
    table.add_column("Параметр", style="bold cyan", width=22)
    table.add_column("Значение", style="white")
    table.add_row("Имя контейнера:", Text(name, style="bold white"))
    table.add_row("Статус:", colorize_status(escape(status)))
    _add_configuration(table, info)
    _add_network(table, info)
    table.add_row("Монтирование томов:", Text(_mounts(info)))
    table.add_row("Переменные ENV:", Text(_environment(info)))
    return Panel(
        table,
        title=Text(f"Параметры контейнера: {name}", style="bold blue"),
        expand=False,
        border_style="cyan",
    )
