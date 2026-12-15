"""Модульные тесты слоя форматирования (formatters.py) и генераторов таблиц (tables.py)."""

from collections.abc import Callable
from io import StringIO
from typing import ParamSpec
from unittest.mock import patch

import pytest
from rich.console import Console

from syno_cli.exceptions import DsmApiError
from syno_cli.models.base import ApiData
from syno_cli.models.files import FileEntry
from syno_cli.views.formatters import (
    _parse_colon_uptime,
    colorize_status,
    format_bytes,
    format_speed,
    format_uptime,
)
from syno_cli.views.tables import (
    _file_sort_key,
    detect_file_type,
    format_timestamp,
    render_docker_containers,
    render_docker_images,
    render_docker_inspect,
    render_docker_logs,
    render_docker_projects,
    render_docker_stats,
    render_downloads,
    render_files,
    render_storage_disks,
    render_system_logs,
    render_system_status,
    render_vmm_guests,
    render_vmm_images,
)

_Params = ParamSpec("_Params")


def _capture_render(
    render_fn: Callable[_Params, None], *args: _Params.args, **kwargs: _Params.kwargs
) -> str:
    """Перехватывает вывод функций рендеринга Rich в строковый буфер."""
    buf = StringIO()
    test_console = Console(file=buf, force_terminal=False, width=120)
    with patch("syno_cli.views.tables.console", test_console):
        render_fn(*args, **kwargs)
    return buf.getvalue()


@pytest.mark.parametrize(
    ("size_bytes", "expected"),
    [
        (-500, "0 B"),
        (0, "0 B"),
        (512, "512 B"),
        (1024, "1.00 KB"),
        (1536, "1.50 KB"),
        (1024**2, "1.00 MB"),
        (1024**3, "1.00 GB"),
        (1024**4, "1.00 TB"),
        (1024**5, "1.00 PB"),
        (1024**6, "1024.00 PB"),
    ],
)
def test_format_bytes_edge_cases(size_bytes: int | float, expected: str) -> None:
    """Проверяет конвертацию байтов во все единицы измерения вплоть до петабайт."""
    assert format_bytes(size_bytes) == expected


def test_format_speed() -> None:
    """Проверяет форматирование скорости передачи данных."""
    assert format_speed(0) == "0 B/s"
    assert format_speed(1024 * 1024 * 12.5) == "12.50 MB/s"


def test_parse_colon_uptime_valid_and_invalid() -> None:
    """Проверяет разбор строкового аптайма с двоеточиями и выброс ValueError."""
    assert _parse_colon_uptime("01:02:03") == 3723
    assert _parse_colon_uptime("02:30") == 9000

    with pytest.raises(ValueError, match="Unsupported time format"):
        _parse_colon_uptime("10:20:30:40")


@pytest.mark.parametrize(
    ("uptime_val", "expected"),
    [
        (0, "00ч 00м"),
        (-100, "00ч 00м"),
        (3661, "01ч 01м"),
        (90061, "1д 01ч 01м"),
        ("3661", "01ч 01м"),
        ("571:13:45", "23д 19ч 13м"),
        ("05:30", "05ч 30м"),
        ("", "—"),
        ("   ", "—"),
        ("not_a_time", "not_a_time"),
        ("aa:bb:cc", "aa:bb:cc"),
    ],
)
def test_format_uptime_variants(uptime_val: int | str, expected: str) -> None:
    """Проверяет форматирование аптайма из чисел, строк с двоеточиями и невалидных строк."""
    assert format_uptime(uptime_val) == expected


@pytest.mark.parametrize(
    ("status", "expected_marker"),
    [
        ("running", "[bold green]● running[/bold green]"),
        ("HEALTHY", "[bold green]● HEALTHY[/bold green]"),
        ("downloading", "[bold yellow]◐ downloading[/bold yellow]"),
        ("Paused", "[bold yellow]◐ Paused[/bold yellow]"),
        ("stopped", "[bold red]○ stopped[/bold red]"),
        ("degraded", "[bold red]○ degraded[/bold red]"),
        ("custom_unknown", "custom_unknown"),
    ],
)
def test_colorize_status(status: str, expected_marker: str) -> None:
    """Проверяет цветовую разметку Rich для зеленых, желтых, красных и неизвестных статусов."""
    assert colorize_status(status) == expected_marker


@pytest.mark.parametrize(
    ("ts", "expected"),
    [
        (None, "—"),
        ("", "—"),
        ("—", "—"),
        (0, "—"),
        (-50, "—"),
        ("invalid_ts", "invalid_ts"),
    ],
)
def test_format_timestamp_edge_cases(ts: int | float | str | None, expected: str) -> None:
    """Проверяет граничные случаи форматирования временных меток Unix."""
    assert format_timestamp(ts) == expected


def test_format_timestamp_valid() -> None:
    """Проверяет корректное преобразование положительного Unix-timestamp."""
    rendered = format_timestamp(1700000000)
    assert len(rendered) == 16
    assert rendered.startswith("2023-11-")


@pytest.mark.parametrize(
    ("name", "is_dir", "expected"),
    [
        ("docker", True, "📁 DIR"),
        ("movie.mkv", False, "🎬 MKV"),
        ("archive.tar.gz", False, "📦 GZ"),
        ("script.py", False, "🐍 PY"),
        ("ubuntu.iso", False, "💿 ISO"),
        ("README", False, "📄 FILE"),
        ("data.unknownext", False, "📄 UNKN"),
    ],
)
def test_detect_file_type(name: str, is_dir: bool, expected: str) -> None:
    """Проверяет определение иконки и типа файла по флагу папки и расширению."""
    assert detect_file_type(name, is_dir) == expected


def test_file_sort_key_modes() -> None:
    """Проверяет ключи сортировки элементов File Station по имени, размеру и датам."""
    folder_item = FileEntry.read(
        {
            "name": "B_Folder",
            "isdir": True,
            "additional": {"size": 0, "time": {"mtime": 100, "crtime": 50}},
        }
    )
    file_item = FileEntry.read(
        {
            "name": "A_File.txt",
            "isdir": False,
            "additional": {"size": 2048, "time": {"mtime": 500, "crtime": 400}},
        }
    )

    assert _file_sort_key(folder_item, "name") == (0, "b_folder")
    assert _file_sort_key(file_item, "name") == (1, "a_file.txt")
    assert _file_sort_key(file_item, "size") == (1, 2048)
    assert _file_sort_key(file_item, "mtime") == (1, 500)
    assert _file_sort_key(file_item, "crtime") == (1, 400)


def test_render_system_status_and_storage() -> None:
    """Проверяет отрисовку сводной панели статуса NAS и таблицы дисков."""
    sys_info: ApiData = {
        "model": "DS923+",
        "firmware_ver": "DSM 7.2.2",
        "sys_temp": 38,
        "up_time": 7200,
    }
    util: ApiData = {"cpu": {"user_load": 12, "system_load": 8}, "memory": {"real_usage": 45}}

    out_status = _capture_render(render_system_status, sys_info, util)
    assert "DS923+" in out_status
    assert "DSM 7.2.2" in out_status
    assert "20%" in out_status
    assert "45%" in out_status

    storage_data: ApiData = {
        "disks": [
            {
                "name": "Drive 1",
                "model": "WD40EFZX",
                "size_total": 1024**4,
                "temp": 34,
                "status": "normal",
            }
        ]
    }
    out_storage = _capture_render(render_storage_disks, storage_data)
    assert "Drive 1" in out_storage
    assert "WD40EFZX" in out_storage
    assert "1.00 TB" in out_storage


def test_render_files_empty_and_populated() -> None:
    """Проверяет рендеринг пустого и заполненного каталога File Station."""
    out_empty = _capture_render(render_files, [], "/volume1/empty")
    assert "пуст" in out_empty

    items: list[ApiData] = [
        {
            "name": "compose.yaml",
            "path": "/docker/compose.yaml",
            "isdir": False,
            "additional": {"size": 1024, "time": {"mtime": 1700000000, "crtime": 1700000000}},
        },
        {
            "name": "appdata",
            "path": "/docker/appdata",
            "isdir": True,
            "additional": {"size": 0, "time": {}},
        },
    ]
    out_files = _capture_render(render_files, items, "/docker", sort_by="name", reverse=False)
    assert "compose.yaml" in out_files
    assert "appdata" in out_files
    assert "1.00 KB" in out_files


def test_render_docker_tables_empty_and_populated() -> None:
    """Проверяет отрисовку таблиц контейнеров, образов, статистики, логов и проектов Docker."""
    out_containers = _capture_render(
        render_docker_containers,
        [
            {
                "name": "redis",
                "image": "redis:alpine",
                "status": "running",
                "cpu_priority": 5,
                "memory": 1048576,
            }
        ],
    )
    assert "redis:alpine" in out_containers

    out_images = _capture_render(
        render_docker_images,
        [{"repository": "nginx", "tags": ["latest", "1.27"], "size": 52428800}],
    )
    assert "nginx" in out_images
    assert "50.00 MB" in out_images

    assert "Нет активных метрик" in _capture_render(render_docker_stats, [])
    out_stats = _capture_render(
        render_docker_stats,
        [{"name": "redis", "cpu": 1.25, "memory": 2097152, "net_rx": 1024, "net_tx": 2048}],
    )
    assert "1.25%" in out_stats
    assert "2.00 MB" in out_stats

    assert "пусты" in _capture_render(render_docker_logs, [])
    assert "[stdout] Ready" in _capture_render(render_docker_logs, ["[stdout] Ready"])

    assert "Нет созданных проектов" in _capture_render(render_docker_projects, [])
    out_projects = _capture_render(
        render_docker_projects,
        [
            {"name": "stack_up", "status": "running", "services": [1, 2], "path": "/docker/s1"},
            {"name": "stack_down", "status": "stopped", "services": [], "path": "/docker/s2"},
            {"name": "stack_other", "status": "building", "services": [1], "path": "/docker/s3"},
        ],
    )
    assert "stack_up" in out_projects
    assert "Запущен" in out_projects
    assert "Остановлен" in out_projects


def test_render_downloads_and_logs_and_vmm() -> None:
    """Проверяет рендеринг Download Station, системных журналов DSM и таблиц VMM."""
    tasks: list[ApiData] = [
        {
            "id": "dbid_1",
            "title": "ubuntu.iso",
            "status": "downloading",
            "size": 1000,
            "additional": {
                "detail": {"destination": "downloads/iso"},
                "transfer": {"size_downloaded": 500, "speed_download": 1024},
            },
        }
    ]
    out_dl = _capture_render(render_downloads, tasks, {"speed_download": 1024, "speed_upload": 512})
    assert "ubuntu.iso" in out_dl
    assert "50.0%" in out_dl

    assert "не найдено" in _capture_render(render_system_logs, [])
    out_logs = _capture_render(
        render_system_logs,
        [
            {"time": "2026-11-10", "level": "err", "user": "admin", "descr": "Disk error"},
            {"time": "2026-11-10", "level": "warn", "user": "SYSTEM", "descr": "High load"},
            {"time": "2026-11-10", "level": "info", "user": "admin", "descr": "Login ok"},
        ],
    )
    assert "ERROR" in out_logs
    assert "WARN" in out_logs
    assert "INFO" in out_logs

    out_guests = _capture_render(
        render_vmm_guests,
        [
            {
                "guest_name": "win11",
                "guest_id": "vm-1",
                "status": "running",
                "vcpu_num": 4,
                "vram_size": 4096,
            }
        ],
    )
    assert "win11" in out_guests
    assert "4096 MB" in out_guests

    assert "нет зарегистрированных образов" in _capture_render(render_vmm_images, [])
    out_vmm_imgs = _capture_render(
        render_vmm_images,
        [
            {
                "image_name": "debian12",
                "image_id": "img-1",
                "type": "iso",
                "status": "ready",
                "size": 1048576,
            }
        ],
    )
    assert "debian12" in out_vmm_imgs
    assert "ISO" in out_vmm_imgs


def test_render_docker_inspect_empty() -> None:
    """Проверяет обработку пустого словаря при инспекции контейнера."""
    out_empty = _capture_render(render_docker_inspect, {})
    assert "отсутствуют" in out_empty


def test_render_docker_inspect_nested_dsm_structure() -> None:
    """Проверяет парсинг реальной двухуровневой структуры DSM 7.2 (profile + details)."""
    raw_inspect: ApiData = {
        "profile": {
            "name": "ubuntu-squid-2",
            "image": "ubuntu/squid:6.13-25.04_edge",
            "cmd": "-f /etc/squid/squid.conf -NYC",
            "cpu_priority": 10,
            "memory_limit": 134217728,
            "enabled": True,
            "network_mode": "bridge",
            "port_bindings": [{"container_port": 3128, "host_port": 3128, "type": "tcp"}],
            "volume_bindings": [
                {
                    "host_volume_file": "/Backup/Squid/home.conf",
                    "mount_point": "/etc/squid/conf.d/home.conf",
                }
            ],
            "env_variables": [
                {"key": "TZ", "value": "UTC"},
                {"key": "APP_ENV", "value": "prod"},
            ],
        },
        "details": {
            "Name": "/ubuntu-squid-2",
            "State": {
                "Status": "running",
                "Running": True,
            },
            "NetworkSettings": {
                "Networks": {
                    "bridge": {
                        "IPAddress": "172.17.0.2",
                        "MacAddress": "02:42:ac:11:00:02",
                    }
                }
            },
            "Mounts": [],
            "Config": {},
        },
    }

    out = _capture_render(render_docker_inspect, raw_inspect)

    assert "ubuntu-squid-2" in out
    assert "ubuntu/squid:6.13-25.04_edge" in out
    assert "-f /etc/squid/squid.conf -NYC" in out
    assert "128.00 MB" in out
    assert "running" in out
    assert "172.17.0.2" in out
    assert "02:42:ac:11:00:02" in out
    assert "3128:3128/tcp" in out
    assert "/Backup/Squid/home.conf -> /etc/squid/conf.d/home.conf" in out
    assert "TZ=***" in out
    assert "APP_ENV=***" in out


def test_render_docker_inspect_fallback_details_only() -> None:
    """Проверяет фолбэк-парсинг при отсутствии блока profile (чистый Docker Engine)."""
    raw_details_only: ApiData = {
        "details": {
            "Name": "/standalone-redis",
            "State": {"Status": "stopped"},
            "Config": {
                "Image": "redis:alpine",
                "Cmd": ["redis-server", "--appendonly", "yes"],
                "Env": ["REDIS_PORT=6379"],
            },
            "HostConfig": {
                "Memory": 0,
                "CpuShares": 50,
            },
            "NetworkSettings": {
                "IPAddress": "192.168.100.5",
                "MacAddress": "02:11:22:33:44:55",
                "Ports": {"6379/tcp": [{"HostIp": "0.0.0.0", "HostPort": "6379"}]},
            },
            "Mounts": [
                {
                    "Source": "/volume1/docker/redis/data",
                    "Destination": "/data",
                }
            ],
        }
    }

    out = _capture_render(render_docker_inspect, raw_details_only)

    assert "standalone-redis" in out
    assert "redis:alpine" in out
    assert "stopped" in out
    assert "redis-server --appendonly yes" in out
    assert "Без ограничений" in out
    assert "192.168.100.5" in out
    assert "02:11:22:33:44:55" in out
    assert "6379:6379/tcp" in out
    assert "/volume1/docker/redis/data -> /data" in out
    assert "REDIS_PORT=***" in out


def test_inspect_literal_markup_and_flat_memory() -> None:
    """Выводит теги Rich буквально и учитывает лимит памяти плоского ответа."""
    out = _capture_render(
        render_docker_inspect,
        {
            "name": "[red]web[/red]",
            "memory_limit": "1048576",
            "details": {
                "State": {"Status": "[/red]"},
                "NetworkSettings": {"Networks": {"unused": None}},
            },
        },
    )
    assert "[red]web[/red]" in out and "1.00 MB" in out
    assert "unused" not in out


@pytest.mark.parametrize("field", ["mtime", "crtime", "date", "created"])
def test_sort_missing_time_and_literal_names(field: str) -> None:
    """Отсутствующие даты имеют одинаковый приоритет, порядок равных элементов устойчив."""
    items: list[ApiData] = [
        {"name": "new", "additional": {"time": {"mtime": 100, "crtime": 100}}},
        {"name": "[red]a[/red]", "additional": {"time": {"mtime": None, "crtime": None}}},
        {"name": "second"},
    ]
    text = _capture_render(render_files, items, "/[red]dir[/red]", sort_by=field, reverse=False)
    assert "/[red]dir[/red]" in text
    assert text.index("[red]a[/red]") < text.index("second") < text.index("new")
    assert items[0]["name"] == "new"


def test_download_table_checks_all_records_before_printing() -> None:
    """При неверной схеме задачи не печатается частичная сводка или содержимое записи."""
    with (
        patch("syno_cli.views.tables.console.print") as output,
        pytest.raises(DsmApiError) as error,
    ):
        render_downloads([{"size": "123"}, {"size": "private-value"}], {"speed_upload": 12})
    output.assert_not_called()
    assert "private-value" not in str(error.value)


def test_download_empty_fields_and_zero_size() -> None:
    """Нулевой размер задачи, пустой каталог назначения и строковые скорости допустимы."""
    text = _capture_render(
        render_downloads,
        [
            {
                "id": 0,
                "title": "[b]iso[/b]",
                "size": "0",
                "additional": {
                    "detail": {"destination": None},
                    "transfer": {"speed_download": "1024"},
                },
            }
        ],
    )
    assert "[b]iso[/b]" in text and "0.0%" in text and "None" not in text


def test_container_stats_prefer_present_zero() -> None:
    """Нулевые счётчики основного API приоритетнее непустых резервных полей."""
    text = _capture_render(
        render_docker_stats,
        [
            {
                "container_name": "[b]web[/b]",
                "cpu": 0,
                "cpu_percent": 90,
                "memory": 0,
                "memory_usage": 2048,
                "network_rx_bytes": 0,
                "net_rx": 4096,
                "net_tx": 1024,
                "io_read": "8192",
            }
        ],
    )
    assert "[b]web[/b]" in text and "0.00%" in text
    assert "1.00 KB" in text and "8.00 KB" in text
    assert "2.00 KB" not in text and "4.00 KB" not in text


def test_log_fallback_and_literal_message() -> None:
    """Поля резервного API сохраняют исходную разметку и пустой основной текст."""
    text = _capture_render(
        render_system_logs,
        [
            {
                "time": None,
                "date": "2026-12-15",
                "user": None,
                "who": "[b]ops[/b]",
                "descr": None,
                "msg": "[/red]",
            }
        ],
    )
    assert "2026-12-15" in text and "[b]ops[/b]" in text and "[/red]" in text
