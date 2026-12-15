"""CLI-команды работы с файлами и папками хранилища (File Station)."""

from contextlib import nullcontext
from pathlib import Path
from typing import Annotated

import typer
from rich.progress import (
    BarColumn,
    DownloadColumn,
    Progress,
    TextColumn,
    TimeRemainingColumn,
    TransferSpeedColumn,
)

from syno_cli.commands.common import CommandResult, cli_command, console
from syno_cli.commands.completion import complete_remote_path
from syno_cli.commands.confirmation import ConfirmOption, DryRunOption
from syno_cli.commands.connection import create_client
from syno_cli.commands.deletion import run_deletion
from syno_cli.commands.file_ops import operations_app
from syno_cli.commands.sharing import share_app
from syno_cli.exceptions import ConfigurationError
from syno_cli.file_tree import download_directory, upload_directory
from syno_cli.file_verification import verify_upload
from syno_cli.models.deletion import Deletion
from syno_cli.models.file_paths import file_name
from syno_cli.models.file_paths import remote_path as checked_path
from syno_cli.models.files import TransferSummary
from syno_cli.models.integrity import FileIntegrity
from syno_cli.views.tables import render_files

files_app = typer.Typer(help="Управление файлами и папками на хранилище (File Station).")


files_app.add_typer(operations_app)
files_app.add_typer(share_app, name="share")
Recursive = Annotated[
    bool, typer.Option("--recursive", "-r", help="Передать дерево каталогов в новую подпапку")
]


def _summary(summary: TransferSummary) -> CommandResult:
    return CommandResult(
        summary,
        lambda _: typer.echo(
            f"Передано файлов: {summary.files}, каталогов: {summary.directories}. Путь: {summary.destination}"
        ),
    )


def _create_transfer_progress(prefix_icon: str) -> Progress:
    """Создает сконфигурированный индикатор прогресса передачи файлов Rich.

    Args:
        prefix_icon: Текстовый префикс колонки имени файла.

    Returns:
        Progress: Экземпляр прогресс-бара.
    """
    return Progress(
        TextColumn(f"{prefix_icon} {{task.fields[filename]}}", markup=False),
        BarColumn(),
        DownloadColumn(),
        TransferSpeedColumn(),
        TimeRemainingColumn(),
        console=console,
    )


@files_app.command("ls")
@cli_command(spinner_message="Чтение каталога File Station...")
async def files_ls(
    path: str = typer.Argument(
        "/",
        autocompletion=complete_remote_path,
        help="Путь в File Station (например / или /docker)",
    ),
    sort: str = typer.Option(
        "mtime",
        "--sort",
        "-s",
        help="Поле сортировки: mtime, name, size, crtime",
    ),
    reverse: bool = typer.Option(
        True,
        "--reverse",
        "-r",
        help="Инвертировать порядок сортировки",
    ),
    json_output: bool = typer.Option(False, "--json", "-j", help="Вывод в формате JSON"),
) -> CommandResult:
    """Отобразить список файлов и директорий с поддержкой сортировки.

    Args:
        path: Путь в File Station.
        sort: Поле сортировки.
        reverse: Обратный порядок сортировки.
        json_output: Флаг вывода в формате JSON.

    Returns:
        CommandResult: Список элементов и функция отрисовки.
    """
    _ = json_output
    async with create_client() as nas:
        items = await nas.files.list_dir(path)
        return CommandResult(items, lambda d: render_files(d, path, sort_by=sort, reverse=reverse))


@files_app.command("mkdir")
@cli_command(spinner_message="Создание директории на NAS...")
async def files_mkdir(
    parent_path: str = typer.Argument(
        ...,
        autocompletion=complete_remote_path,
        help="Родительский каталог на NAS",
    ),
    name: str = typer.Argument(..., help="Имя новой папки"),
    json_output: bool = typer.Option(False, "--json", "-j", help="Вывод в формате JSON"),
) -> CommandResult:
    """Создать новую директорию в хранилище File Station.

    Args:
        parent_path: Родительский путь в File Station.
        name: Имя создаваемой папки.
        json_output: Флаг вывода в формате JSON.

    Returns:
        CommandResult: Ответ DSM и колбэк подтверждения.
    """
    _ = json_output
    async with create_client() as nas:
        res = await nas.files.mkdir(parent_path, name)
        return CommandResult(
            res,
            lambda _: console.print(
                f"[bold green]✓ Папка '{parent_path.rstrip('/')}/{name}' создана[/bold green]"
            ),
        )


@files_app.command("upload")
@cli_command()
async def files_upload(
    local_file: Path = typer.Argument(..., help="Локальный файл или каталог"),
    remote_dir: str = typer.Argument(..., autocompletion=complete_remote_path, help="Папка на NAS"),
    overwrite: bool | None = typer.Option(
        None, "--overwrite/--no-overwrite", help="Перезапись для одиночного файла"
    ),
    is_recursive: Recursive = False,
    should_verify: bool = typer.Option(
        False, "--verify", help="Скачать одиночный файл обратно и сверить SHA-256"
    ),
    json_output: bool = typer.Option(False, "--json", "-j"),
) -> CommandResult:
    """Загрузить файл или каталог на NAS. Для каталогов используйте -r."""
    source = local_file.expanduser()
    if is_recursive:
        if overwrite or should_verify:
            raise ConfigurationError("Для каталога недоступны --overwrite и --verify.")
        async with create_client() as nas:
            return _summary(await upload_directory(nas.files, source, remote_dir))
    if not source.is_file():
        raise FileNotFoundError
    return await _upload_one(source, remote_dir, overwrite is not False, should_verify, json_output)


async def _upload_one(
    source: Path, folder: str, overwrite: bool, should_verify: bool, is_json: bool
) -> CommandResult:
    if should_verify:
        file_name(source.name)
        folder = checked_path(folder)
    progress = None if is_json else _create_transfer_progress("⬆")
    async with create_client() as nas:
        with progress or nullcontext():
            if progress:
                task = progress.add_task(
                    "upload", filename=source.name, total=source.stat().st_size
                )

            def advance(size: int) -> None:
                """Учитывает размер очередного отправленного блока в байтах."""
                if progress:
                    progress.update(task, advance=size)

            data = await nas.files.upload_file(
                local_path=source,
                dest_folder_path=folder,
                overwrite=overwrite,
                progress_callback=advance if progress else None,
            )
        if should_verify:
            data["sha256"] = await verify_upload(nas.files, source, folder)
    suffix = " SHA-256 проверен." if should_verify else ""
    return CommandResult(
        data, lambda _: typer.echo(f"Файл '{source.name}' загружен в '{folder}'.{suffix}")
    )


@files_app.command("download")
@cli_command()
async def files_download(
    remote_path: str = typer.Argument(
        ..., autocompletion=complete_remote_path, help="Объект на NAS"
    ),
    dest: Path = typer.Option(Path("."), "--dest", "-d", help="Локальный путь назначения"),
    is_recursive: Recursive = False,
    sha256: str | None = typer.Option(
        None, "--sha256", help="Ожидаемая сумма одиночного файла в hex"
    ),
    json_output: bool = typer.Option(False, "--json", "-j"),
) -> CommandResult:
    """Скачать файл или каталог с NAS. Для каталогов используйте -r."""
    if is_recursive:
        if sha256 is not None:
            raise ConfigurationError("Укажите SHA-256 только для одного файла.")
        async with create_client() as nas:
            return _summary(await download_directory(nas.files, remote_path, dest))
    integrity = FileIntegrity(sha256=sha256)
    progress = None if json_output else _create_transfer_progress("⬇")
    with progress or nullcontext():
        if progress:
            task = progress.add_task("download", filename=Path(remote_path).name, total=None)

        def advance(downloaded: int, total: int) -> None:
            """Показывает полученные байты и размер файла, если он известен."""
            if progress:
                progress.update(task, completed=downloaded, total=total or None)

        async with create_client() as nas:
            saved = await nas.files.download_file(
                remote_path=remote_path,
                local_dest_path=dest,
                progress_callback=advance if progress else None,
                integrity=integrity,
            )
    return CommandResult(
        {"saved_path": str(saved.resolve())},
        lambda _: typer.echo(f"Файл успешно сохранен: {saved.resolve()}"),
    )


@files_app.command(
    "rm", help="Удалить файл или папку внутри общей папки. Для скриптов укажите --yes."
)
@cli_command()
async def files_rm(
    remote_path: str = typer.Argument(
        ...,
        autocompletion=complete_remote_path,
        help="Путь к удаляемому файлу или папке на NAS",
    ),
    is_confirmed: ConfirmOption = False,
    is_dry_run: DryRunOption = False,
    json_output: bool = typer.Option(False, "--json", "-j", help="Вывод в формате JSON"),
) -> CommandResult:
    """Удалить файл или папку на хранилище Synology NAS.

    Args:
        remote_path: Путь к удаляемому объекту в File Station.
        is_confirmed: Подтверждение удаления через --yes.
        is_dry_run: Предварительный просмотр без обращения к NAS.
        json_output: Флаг вывода в формате JSON.

    Returns:
        CommandResult: План или ответ DSM и функция вывода.
    """
    return await run_deletion(
        Deletion.file(remote_path),
        is_confirmed=is_confirmed,
        is_dry_run=is_dry_run,
        is_json=json_output,
    )
