"""Генераторы консольных таблиц Rich для всех подсистем Synology NAS."""

from datetime import datetime
from pathlib import PurePosixPath
from typing import Final

from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from syno_cli.models.base import ApiData
from syno_cli.models.core import StorageInfo, SystemInfo, Utilization
from syno_cli.models.docker import (
    ComposeProject,
    Container,
    ContainerInspection,
    ContainerStats,
    DockerImage,
)
from syno_cli.models.downloads import DownloadStats, DownloadTask
from syno_cli.models.files import FileEntry
from syno_cli.models.logs import LogEntry
from syno_cli.models.vmm import Guest, VirtualImage
from syno_cli.views.formatters import (
    colorize_status,
    format_bytes,
    format_speed,
    format_uptime,
)
from syno_cli.views.inspection import inspection_panel

console = Console()

FILE_TYPE_ICONS: Final[dict[str, str]] = {
    ".mkv": "🎬 MKV",
    ".mp4": "🎬 MP4",
    ".avi": "🎬 AVI",
    ".mov": "🎬 MOV",
    ".webm": "🎬 WEBM",
    ".wmv": "🎬 WMV",
    ".m4v": "🎬 M4V",
    ".mp3": "🎵 MP3",
    ".flac": "🎵 FLAC",
    ".wav": "🎵 WAV",
    ".aac": "🎵 AAC",
    ".ogg": "🎵 OGG",
    ".jpg": "🖼️ JPG",
    ".jpeg": "🖼️ JPEG",
    ".png": "🖼️ PNG",
    ".gif": "🖼️ GIF",
    ".webp": "🖼️ WEBP",
    ".svg": "🖼️ SVG",
    ".zip": "📦 ZIP",
    ".rar": "📦 RAR",
    ".7z": "📦 7Z",
    ".tar": "📦 TAR",
    ".gz": "📦 GZ",
    ".iso": "💿 ISO",
    ".pdf": "📕 PDF",
    ".txt": "📄 TXT",
    ".doc": "📘 DOC",
    ".docx": "📘 DOCX",
    ".xls": "📊 XLS",
    ".xlsx": "📊 XLSX",
    ".torrent": "🧲 TORR",
    ".json": "⚙️ JSON",
    ".yaml": "⚙️ YAML",
    ".yml": "⚙️ YML",
    ".sh": "⚡ SH",
    ".py": "🐍 PY",
}


def format_timestamp(ts: int | float | str | None) -> str:
    """Преобразует Unix-timestamp в читаемый формат даты и времени.

    Args:
        ts: Время в секундах (Unix epoch) или None.

    Returns:
        str: Отформатированная строка вида 'YYYY-MM-DD HH:MM' или '—'.
    """
    if not ts or ts == "—":
        return "—"
    try:
        val = int(ts)
        if val <= 0:
            return "—"
        return datetime.fromtimestamp(val).strftime("%Y-%m-%d %H:%M")
    except (ValueError, TypeError, OSError, OverflowError):
        return str(ts)


def detect_file_type(name: str, is_dir: bool) -> str:
    """Определяет категорию и тип объекта по его имени и расширению.

    Args:
        name: Имя файла или директории.
        is_dir: Флаг, является ли объект директорией.

    Returns:
        str: Строка с иконкой и категорией/расширением.
    """
    if is_dir:
        return "📁 DIR"

    ext = PurePosixPath(name).suffix.lower()
    if not ext:
        return "📄 FILE"
    return FILE_TYPE_ICONS.get(ext, f"📄 {ext[1:].upper()[:4]}")


def _cell(value: str | int | None, fallback: str = "—") -> Text:
    """Сохраняет нулевые значения и выводит данные NAS без разметки Rich."""
    return Text(fallback if value is None else str(value))


def _status(value: str | int | None, fallback: str = "unknown") -> str:
    return colorize_status(escape(fallback if value is None else str(value)))


def _file_sort_key(item: FileEntry, sort_by: str) -> tuple[int, str | int]:
    """Возвращает приоритет каталога и ключ с единым типом для выбранного поля."""
    priority = 0 if item.is_dir else 1
    match sort_by.lower():
        case "size":
            return priority, int(item.additional.size)
        case "mtime" | "time" | "date":
            return priority, item.additional.time.mtime or 0
        case "crtime" | "created":
            return priority, item.additional.time.crtime or 0
        case _:
            return priority, item.name.lower()


def render_system_status(sys_info: ApiData, util: ApiData) -> None:
    """Выводит сводную панель состояния Synology NAS.

    Args:
        sys_info: Данные `SYNO.Core.System`.
        util: Данные `SYNO.Core.System.Utilization`.
    """
    info = SystemInfo.read(sys_info)
    usage = Utilization.read(util)
    model = escape(info.model or "Synology NAS")
    dsm_ver = escape(info.firmware_ver or info.version_string or "DSM")
    temp = f"{info.sys_temp} °C" if info.sys_temp is not None else "—"
    uptime = format_uptime(info.up_time)

    table = Table(show_header=False, box=None, padding=(0, 2))
    table.add_column("Параметр", style="bold cyan")
    table.add_column("Значение")

    table.add_row("Модель устройства:", f"[bold white]{model}[/bold white]")
    table.add_row("Версия ОС:", str(dsm_ver))
    table.add_row("Время работы (Uptime):", uptime)
    table.add_row("Температура системы:", escape(temp))
    table.add_row("Загрузка CPU:", f"{usage.cpu.load_percent}%")
    table.add_row("Использование RAM:", f"{usage.memory.real_usage}%")

    console.print(
        Panel(table, title="[bold blue]Сводка состояния Synology NAS[/bold blue]", expand=False)
    )


def render_storage_disks(storage_data: ApiData) -> None:
    """
    Рендерит таблицу физических накопителей и их SMART/температурных показателей.

    Args:
        storage_data (ApiData): Ответ метода `load_info` из `SYNO.Storage.CGI.Storage`.
    """
    table = Table(title="Физические диски и накопители")
    table.add_column("Диск", style="bold cyan")
    table.add_column("Модель")
    table.add_column("Объем", justify="right")
    table.add_column("Темп.", justify="right")
    table.add_column("SMART / Статус")

    for disk in StorageInfo.read(storage_data).disks:
        name = disk.name or (str(disk.id) if disk.id is not None else "—")
        statuses = dict.fromkeys(status for status in (disk.smart_status, disk.status) if status)
        table.add_row(
            escape(name),
            escape((disk.model or "—").strip()),
            format_bytes(int(disk.size_total)),
            escape(f"{disk.temp} °C") if disk.temp is not None else "—",
            " / ".join(colorize_status(escape(status)) for status in statuses) or "—",
        )
    console.print(table)


def render_docker_containers(containers: list[ApiData]) -> None:
    """Выводит контейнеры Docker по данным DSM. Ошибки схемы вызывают DsmApiError."""
    table = Table(title="Контейнеры Docker (Container Manager)")
    table.add_column("Имя контейнера", style="bold cyan")
    table.add_column("Образ")
    table.add_column("Статус")
    table.add_column("CPU %", justify="right")
    table.add_column("Память", justify="right")

    for row in containers:
        item = Container.read(row)
        table.add_row(
            _cell(item.name),
            _cell(item.image),
            _status(item.status),
            Text(f"{item.cpu_priority or 0}%"),
            format_bytes(int(item.memory)),
        )

    console.print(table)


def render_docker_images(images: list[ApiData]) -> None:
    """Выводит локальные образы Docker по данным DSM. Ошибки схемы вызывают DsmApiError."""
    table = Table(title="Локальные образы Docker")
    table.add_column("Репозиторий", style="bold cyan")
    table.add_column("Теги")
    table.add_column("Размер", justify="right")

    for row in images:
        image = DockerImage.read(row)
        tags = ", ".join(image.tags) if "tags" in image.model_fields_set else "latest"
        table.add_row(_cell(image.repository), Text(tags), format_bytes(int(image.size)))

    console.print(table)


def render_vmm_guests(guests: list[ApiData]) -> None:
    """Выводит виртуальные машины VMM по данным DSM. Ошибки схемы вызывают DsmApiError."""
    table = Table(title="Виртуальные машины (Synology VMM)")
    table.add_column("Имя ВМ", style="bold cyan")
    table.add_column("ID")
    table.add_column("Статус")
    table.add_column("vCPU", justify="right")
    table.add_column("RAM", justify="right")

    for row in guests:
        guest = Guest.read(row)
        table.add_row(
            _cell(guest.guest_name),
            _cell(guest.guest_id),
            _status(guest.status),
            _cell(guest.vcpu_num if "vcpu_num" in guest.model_fields_set else None),
            f"{int(guest.vram_size)} MB",
        )

    console.print(table)


render_vms = render_vmm_guests


def _file_table(title: str) -> Table:
    table = Table(title=Text(title))
    table.add_column("Тип", width=9)
    table.add_column("Имя", style="bold white")
    table.add_column("Размер", justify="right")
    table.add_column("Изменен", style="cyan", no_wrap=True)
    table.add_column("Создан", style="dim", no_wrap=True)
    table.add_column("Путь", style="dim")
    return table


def render_files(
    items: list[ApiData],
    current_path: str,
    sort_by: str = "mtime",
    reverse: bool = True,
) -> None:
    """Выводит каталог current_path, сортируя записи items по полю sort_by.

    При reverse=True порядок обратный. Ошибки схемы DSM вызывают DsmApiError.
    """
    sorted_items = sorted(
        (FileEntry.read(row) for row in items),
        key=lambda item: _file_sort_key(item, sort_by),
        reverse=reverse,
    )
    if not sorted_items:
        console.print(Text(f"📁 Каталог '{current_path}' пуст.", style="dim"))
        return

    sort_title = f" (сортировка: {sort_by}{', убыв.' if reverse else ''})"
    table = _file_table(f"Содержимое каталога: {current_path}{sort_title}")
    for item in sorted_items:
        times = item.additional.time
        table.add_row(
            Text(detect_file_type(item.name, item.is_dir)),
            Text(item.name),
            "—" if item.is_dir else format_bytes(int(item.additional.size)),
            format_timestamp(times.mtime),
            format_timestamp(times.crtime),
            _cell(item.path),
        )

    console.print(table)


def _download_summary(stats: DownloadStats, count: int) -> Panel:
    return Panel(
        f"⬇ Скачивание: [bold green]{format_speed(int(stats.speed_download))}[/bold green]   |   "
        f"⬆ Отдача: [bold cyan]{format_speed(int(stats.speed_upload))}[/bold cyan]   |   "
        f"Всего задач: [bold white]{count}[/bold white]",
        title="[bold blue]Статус Download Station[/bold blue]",
        expand=False,
    )


def _add_task(table: Table, task: DownloadTask) -> None:
    transfer = task.additional.transfer
    size = int(task.size)
    percent = int(transfer.size_downloaded) / size * 100 if size else 0
    table.add_row(
        _cell(task.id),
        _cell(task.title),
        _cell(task.additional.detail.destination),
        _status(task.status),
        format_bytes(size),
        f"{percent:.1f}%",
        format_speed(int(transfer.speed_download)),
    )


def render_downloads(tasks: list[ApiData], stats: ApiData | None = None) -> None:
    """Выводит задачи и скорости Download Station. Ошибки схемы вызывают DsmApiError."""
    table = Table(title="Задачи Download Station")
    table.add_column("ID", style="bold cyan")
    table.add_column("Имя файла / Задачи")
    table.add_column("Директория", style="dim")
    table.add_column("Статус")
    table.add_column("Размер", justify="right")
    table.add_column("Прогресс", justify="right")
    table.add_column("Скорость ⬇", justify="right")

    for row in tasks:
        _add_task(table, DownloadTask.read(row))
    if stats:
        console.print(_download_summary(DownloadStats.read(stats), len(tasks)))

    console.print(table)


def _add_container_stats(table: Table, item: ContainerStats) -> None:
    # Явный ноль приоритетнее резервного поля старой версии DSM.
    fields = item.model_fields_set
    cpu = item.cpu if "cpu" in fields else item.cpu_percent
    memory = item.memory if "memory" in fields else item.memory_usage
    rx = item.network_rx_bytes if "network_rx_bytes" in fields else item.net_rx
    tx = item.network_tx_bytes if "network_tx_bytes" in fields else item.net_tx
    read = item.io_read_bytes if "io_read_bytes" in fields else item.io_read
    written = item.io_write_bytes if "io_write_bytes" in fields else item.io_write
    table.add_row(
        _cell(item.name or item.container_name),
        Text(cpu) if isinstance(cpu, str) else f"{cpu:.2f}%",
        Text(memory) if isinstance(memory, str) else format_bytes(memory),
        f"{format_bytes(int(rx))} / {format_bytes(int(tx))}",
        f"{format_bytes(int(read))} / {format_bytes(int(written))}",
    )


def render_docker_stats(stats: list[ApiData]) -> None:
    """Выводит метрики контейнеров. Ошибки схемы вызывают DsmApiError."""
    if not stats:
        console.print("[dim]Нет активных метрик контейнеров Docker.[/dim]")
        return

    table = Table(title="Docker: Мониторинг утилизации ресурсов", header_style="bold magenta")
    table.add_column("Контейнер", style="bold white")
    table.add_column("CPU %", justify="right")
    table.add_column("RAM Память", justify="right")
    table.add_column("Сеть (RX / TX)", justify="right")
    table.add_column("Диск I/O (R / W)", justify="right")

    for row in stats:
        _add_container_stats(table, ContainerStats.read(row))

    console.print(table)


def render_docker_logs(logs: list[str]) -> None:
    """
    Отображает строки журнала событий Docker-контейнера.

    Args:
        logs: Список отформатированных строк журнала.
    """
    if not logs:
        console.print("[dim]Логи контейнера пусты.[/dim]")
        return
    for line in logs:
        console.print(line, markup=False)


def _project_status(value: str | None) -> str:
    status = (value or "—").lower()
    if status in ("running", "active", "up"):
        return "[bold green]Запущен[/bold green]"
    if status in ("stopped", "inactive", "down"):
        return "[bold red]Остановлен[/bold red]"
    return f"[yellow]{escape(status)}[/yellow]"


def render_docker_projects(projects: list[ApiData]) -> None:
    """Выводит проекты Compose по данным DSM. Ошибки схемы вызывают DsmApiError."""
    if not projects:
        console.print("[dim]Нет созданных проектов Docker Compose.[/dim]")
        return

    table = Table(title="Docker Compose: Проекты", header_style="bold magenta")
    table.add_column("Имя проекта", style="bold white")
    table.add_column("Статус", justify="center")
    table.add_column("Сервисы (контейнеры)", justify="center")
    table.add_column("Путь / Папка", style="cyan")

    for row in projects:
        project = ComposeProject.read(row)
        services = (
            project.services if "services" in project.model_fields_set else project.containers
        )
        table.add_row(
            _cell(project.name),
            _project_status(project.status),
            str(len(services)),
            _cell(project.path or project.share_path),
        )

    console.print(table)


def _log_level(value: str | int | None) -> str:
    level = str(value).lower()
    if level in ("err", "error", "critical"):
        return "[bold red]ERROR[/bold red]"
    if level in ("warn", "warning"):
        return "[bold yellow]WARN[/bold yellow]"
    return "[green]INFO[/green]"


def render_system_logs(logs: list[ApiData]) -> None:
    """Выводит записи системного журнала по данным DSM. Ошибки схемы вызывают DsmApiError."""
    if not logs:
        console.print("[dim]Записей в системном журнале не найдено.[/dim]")
        return

    table = Table(title="Системный журнал событий DSM", header_style="bold magenta")
    table.add_column("Время", style="cyan", no_wrap=True)
    table.add_column("Уровень", justify="center")
    table.add_column("Пользователь", style="bold white")
    table.add_column("Событие / Описание", style="white")

    for row in logs:
        entry = LogEntry.read(row)
        timestamp = entry.time if entry.time is not None else entry.date
        description = entry.descr or entry.msg or entry.text or "—"
        table.add_row(
            _cell(timestamp),
            _log_level(entry.level),
            _cell(entry.user or entry.who, "SYSTEM"),
            Text(description.strip()),
        )

    console.print(table)


def render_vmm_images(images: list[ApiData]) -> None:
    """Выводит образы VMM по данным DSM. Ошибки схемы вызывают DsmApiError."""
    if not images:
        console.print("[dim]В репозитории VMM нет зарегистрированных образов.[/dim]")
        return

    table = Table(title="Образы и шаблоны Virtual Machine Manager", header_style="bold magenta")
    table.add_column("Имя образа", style="bold cyan")
    table.add_column("ID", style="dim")
    table.add_column("Тип", justify="center")
    table.add_column("Статус", justify="center")
    table.add_column("Размер", justify="right")

    for row in images:
        image = VirtualImage.read(row)
        identifier = image.image_id if image.image_id is not None else image.id
        table.add_row(
            _cell(image.image_name or image.name),
            _cell(identifier),
            Text(str(image.type).upper() if image.type is not None else "ISO"),
            _status(image.status, "ready"),
            format_bytes(int(image.size)),
        )

    console.print(table)


def render_docker_inspect(info: ApiData) -> None:
    """Выводит параметры контейнера. Некорректный ответ DSM вызывает DsmApiError."""
    if not info:
        console.print("[yellow]Данные о контейнере отсутствуют.[/yellow]")
        return
    console.print(inspection_panel(ContainerInspection.read(info)))
