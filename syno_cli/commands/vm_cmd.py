"""CLI-команды управления Virtual Machine Manager (VMM) в Synology DSM."""

from typing import Optional

import typer
from pydantic import ValidationError

from syno_cli.commands.common import CommandResult, cli_command, console
from syno_cli.commands.confirmation import DryRunOption, JsonOption
from syno_cli.commands.connection import create_client
from syno_cli.constants import (
    DEFAULT_VMM_CPU_WEIGHT,
    DEFAULT_VMM_DISK_GB,
    DEFAULT_VMM_RAM_MB,
)
from syno_cli.exceptions import ConfigurationError
from syno_cli.models.vmm import GuestSpec
from syno_cli.views.tables import render_vmm_guests, render_vmm_images
from syno_cli.views.vmm import render_guest, render_resources

vm_app = typer.Typer(help="Управление виртуальными машинами, ISO-образами и снимками VMM.")


@vm_app.command("list")
@cli_command(spinner_message="Запрос списка виртуальных машин...")
async def vm_list(
    json_output: bool = typer.Option(False, "--json", "-j", help="Вывод в формате JSON"),
) -> CommandResult:
    """Вывести список всех виртуальных машин в кластере VMM и их статусы.

    Args:
        json_output: Флаг сериализации результата в формат JSON.

    Returns:
        CommandResult: Кортеж из списка виртуальных машин и функции рендеринга таблицы.
    """
    _ = json_output
    async with create_client() as nas:
        guests = await nas.vmm.list_guests()
        return CommandResult(guests, render_vmm_guests)


@vm_app.command("images")
@cli_command(spinner_message="Запрос образов VMM...")
async def vm_images(
    json_output: bool = typer.Option(False, "--json", "-j", help="Вывод в формате JSON"),
) -> CommandResult:
    """Вывести список зарегистрированных ISO-образов и шаблонов дисков в VMM.

    Args:
        json_output: Флаг сериализации результата в формат JSON.

    Returns:
        CommandResult: Кортеж из списка образов и функции рендеринга таблицы.
    """
    _ = json_output
    async with create_client() as nas:
        images = await nas.vmm.list_images()
        return CommandResult(images, render_vmm_images)


@vm_app.command("image-import")
@cli_command(spinner_message="Импорт образа в хранилище VMM...")
async def vm_image_import(
    name: str = typer.Argument(..., help="Имя регистрируемого образа в VMM"),
    path: str = typer.Argument(
        ..., help="Путь к файлу на томе NAS, например /volume1/iso/ubuntu.iso"
    ),
    image_type: str = typer.Option("iso", "--type", "-t", help="Тип образа (iso, vdisk, ova)"),
    storage: Optional[list[str]] = typer.Option(None, "--storage", "-s", help="Имя хранилища VMM"),
    json_output: bool = typer.Option(False, "--json", "-j", help="Вывод в формате JSON"),
) -> CommandResult:
    """Импортировать установочный ISO-образ или файл диска в репозиторий VMM.

    Args:
        name: Название регистрируемого образа.
        path: Путь к исходному файлу на томе Synology NAS.
        image_type: Формат файла образа (iso, vdisk, ova).
        storage: Список хранилищ VMM для размещения образа.
        json_output: Флаг сериализации результата в формат JSON.

    Returns:
        CommandResult: Кортеж из ответа DSM и колбэка подтверждения создания.
    """
    _ = json_output
    async with create_client() as nas:
        result = await nas.vmm.import_image(
            image_name=name,
            ds_file_path=path,
            image_type=image_type,
            storage_names=storage,
        )
        return CommandResult(
            result,
            lambda _: console.print(
                f"[bold green]✓ Образ '{name}' успешно зарегистрирован в VMM[/bold green]"
            ),
        )


@vm_app.command("resources")
@cli_command(spinner_message="Запрос ресурсов кластера VMM...")
async def vm_resources(json_output: JsonOption = False) -> CommandResult:
    """Показать хосты, хранилища и сети VMM с идентификаторами для vm create."""
    async with create_client() as nas:
        resources = await nas.vmm.resources()
    return CommandResult(resources, lambda _: render_resources(resources, console))


def _invalid_guest(error: ValidationError) -> ConfigurationError:
    field = error.errors(include_input=False, include_context=False)[0]["loc"][0]
    options = {
        "vcpu_num": "cpu",
        "vram_size_mb": "memory",
        "disk_size_gb": "disk",
        "iso_image_name": "iso",
        "storage_name": "storage",
    }
    option = options.get(str(field), str(field).replace("_", "-"))
    return ConfigurationError(f"Недопустимое значение --{option}. Проверьте vm create --help.")


@vm_app.command("create")
@cli_command()
async def vm_create(
    name: str = typer.Option(..., "--name", "-n", help="Имя виртуальной машины"),
    host: str | None = typer.Option(None, "--host", help="Имя или ID хоста VMM"),
    cpu: int = typer.Option(1, "--cpu", "-c", help="Количество vCPU, не менее одного"),
    memory: int = typer.Option(
        DEFAULT_VMM_RAM_MB, "--memory", "-m", help="Объём RAM в МиБ, больше нуля"
    ),
    storage: Optional[str] = typer.Option(None, "--storage", "-s", help="Имя или ID хранилища VMM"),
    disk: int = typer.Option(
        DEFAULT_VMM_DISK_GB, "--disk", "-d", help="Размер диска в ГиБ, больше нуля"
    ),
    iso: Optional[str] = typer.Option(None, "--iso", help="Путь или имя ISO-образа"),
    start: bool = typer.Option(False, "--start", help="Запустить ВМ сразу после создания"),
    autorun: bool = typer.Option(False, "--autorun", help="Автозапуск ВМ при включении NAS"),
    sync_time: bool = typer.Option(
        True, "--sync-time/--no-sync-time", help="Синхронизация времени с хостом"
    ),
    windows: bool = typer.Option(False, "--windows/--linux", help="Тип профиля гостевой ОС"),
    desc: str = typer.Option("", "--desc", help="Описание или примечание к ВМ"),
    network: Optional[str] = typer.Option(None, "--network", help="Имя или ID виртуальной сети"),
    mac: Optional[str] = typer.Option(
        None, "--mac", help="Статический MAC-адрес (например 02:11:32:xx:xx:xx)"
    ),
    cpu_passthrough: bool = typer.Option(
        True,
        "--cpu-passthrough/--no-cpu-passthrough",
        help="Проброс инструкций хост-процессора",
    ),
    hyperv: bool = typer.Option(True, "--hyperv/--no-hyperv", help="Включение оптимизаций Hyper-V"),
    cpu_weight: int = typer.Option(
        DEFAULT_VMM_CPU_WEIGHT, "--cpu-weight", help="Приоритет процессорного времени"
    ),
    cpu_pin: int = typer.Option(
        0, "--cpu-pin", help="Привязка к физическим ядрам CPU (0 — выключено)"
    ),
    is_dry_run: DryRunOption = False,
    is_check: bool = typer.Option(False, "--check", help="Сверить ресурсы с NAS без создания ВМ"),
    json_output: JsonOption = False,
) -> CommandResult:
    """Создать ВМ, проверить параметры локально (--dry-run) или размещение на NAS (--check)."""
    if is_dry_run and is_check:
        raise ConfigurationError("Выберите один режим проверки — --dry-run или --check.")
    try:
        spec = GuestSpec(
            name=name,
            host=host,
            vcpu_num=cpu,
            vram_size_mb=memory,
            storage_name=storage,
            disk_size_gb=disk,
            iso_image_name=iso,
            auto_start=start,
            autorun=autorun,
            sync_time=sync_time,
            is_windows=windows,
            desc=desc,
            network=network,
            mac=mac,
            cpu_passthrough=cpu_passthrough,
            hyperv=hyperv,
            cpu_weight=cpu_weight,
            cpu_pin=cpu_pin,
        )
    except ValidationError as error:
        raise _invalid_guest(error) from None
    return await _run_guest(spec, is_dry_run=is_dry_run, is_check=is_check)


async def _run_guest(spec: GuestSpec, *, is_dry_run: bool, is_check: bool) -> CommandResult:
    """Выбирает локальный предпросмотр, проверку размещения или создание по одной спецификации."""
    if is_dry_run:
        return CommandResult(
            {"dry_run": True, "spec": spec.model_dump()}, lambda _: render_guest(spec, console)
        )
    async with create_client() as nas:
        if is_check:
            plan = await nas.vmm.plan_guest(spec)
            return CommandResult(plan, lambda _: render_guest(spec, console, plan))
        result = await nas.vmm.provision_guest(spec)
    return CommandResult(
        result, lambda _: console.print(f"Запрошено создание ВМ {spec.name}", markup=False)
    )


@vm_app.command("start")
@cli_command(spinner_message="Запуск виртуальной машины...")
async def vm_start(
    name: str = typer.Argument(..., help="Имя виртуальной машины"),
    json_output: bool = typer.Option(False, "--json", "-j", help="Вывод в формате JSON"),
) -> CommandResult:
    """Запустить виртуальную машину (poweron).

    Args:
        name: Название запускаемой ВМ.
        json_output: Флаг вывода в JSON.

    Returns:
        CommandResult: Результат операции и функция вывода сообщения.
    """
    _ = json_output
    async with create_client() as nas:
        result = await nas.vmm.guest_power_action(name, "poweron")
        return CommandResult(
            result,
            lambda _: console.print(
                f"[bold green]✓ Виртуальная машина '{name}' запущена[/bold green]"
            ),
        )


@vm_app.command("stop")
@cli_command(spinner_message="Остановка виртуальной машины...")
async def vm_stop(
    name: str = typer.Argument(..., help="Имя виртуальной машины"),
    force: bool = typer.Option(
        False, "--force", "-f", help="Принудительное выключение по питанию (poweroff)"
    ),
    json_output: bool = typer.Option(False, "--json", "-j", help="Вывод в формате JSON"),
) -> CommandResult:
    """Остановить виртуальную машину штатно (shutdown) или принудительно (poweroff).

    Args:
        name: Название останавливаемой ВМ.
        force: Флаг принудительного отключения питания.
        json_output: Флаг вывода в JSON.

    Returns:
        CommandResult: Результат операции и функция вывода сообщения.
    """
    _ = json_output
    action = "poweroff" if force else "shutdown"
    async with create_client() as nas:
        result = await nas.vmm.guest_power_action(name, action)
        return CommandResult(
            result,
            lambda _: console.print(
                f"[bold yellow]✓ Виртуальная машина '{name}' остановлена ({action})[/bold yellow]"
            ),
        )


@vm_app.command("restart")
@cli_command(spinner_message="Перезагрузка виртуальной машины...")
async def vm_restart(
    name: str = typer.Argument(..., help="Имя виртуальной машины"),
    json_output: bool = typer.Option(False, "--json", "-j", help="Вывод в формате JSON"),
) -> CommandResult:
    """Перезапустить виртуальную машину (restart).

    Args:
        name: Название перезагружаемой ВМ.
        json_output: Флаг вывода в JSON.

    Returns:
        CommandResult: Результат операции и функция вывода сообщения.
    """
    _ = json_output
    async with create_client() as nas:
        result = await nas.vmm.guest_power_action(name, "restart")
        return CommandResult(
            result,
            lambda _: console.print(
                f"[bold green]✓ Виртуальная машина '{name}' перезапущена[/bold green]"
            ),
        )


@vm_app.command("snapshot")
@cli_command(spinner_message="Создание снимка состояния ВМ...")
async def vm_snapshot(
    name: str = typer.Argument(..., help="Имя виртуальной машины"),
    desc: str = typer.Option("", "--desc", "-d", help="Описание или примечание к снимку"),
    json_output: bool = typer.Option(False, "--json", "-j", help="Вывод в формате JSON"),
) -> CommandResult:
    """Создать моментальный снимок (snapshot) состояния виртуальной машины.

    Args:
        name: Название виртуальной машины.
        desc: Текстовое описание снимка.
        json_output: Флаг вывода в JSON.

    Returns:
        CommandResult: Результат операции и функция вывода сообщения.
    """
    _ = json_output
    async with create_client() as nas:
        result = await nas.vmm.create_snapshot(name, description=desc)
        return CommandResult(
            result,
            lambda _: console.print(
                f"[bold green]✓ Снимок для '{name}' успешно создан[/bold green]"
            ),
        )
