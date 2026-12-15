"""Команды перемещения, копирования, переименования и поиска на NAS."""

import math
from typing import Annotated

import typer

from syno_cli.commands.common import CommandResult, cli_command
from syno_cli.commands.completion import complete_remote_path
from syno_cli.commands.confirmation import (
    ConfirmOption,
    DryRunOption,
    JsonOption,
    confirm_action,
    describe,
    preview,
)
from syno_cli.commands.connection import create_client, select_connection
from syno_cli.exceptions import ConfigurationError
from syno_cli.file_tree import search_files
from syno_cli.models.file_paths import file_name, remote_path, transfer_paths

operations_app = typer.Typer()
Remote = Annotated[str, typer.Argument(autocompletion=complete_remote_path)]
Wait = Annotated[bool, typer.Option("--wait/--no-wait", help="Дождаться завершения задачи DSM")]
Timeout = Annotated[float, typer.Option("--timeout", help="Время ожидания задачи в секундах")]
Overwrite = Annotated[
    bool, typer.Option("--overwrite", help="Разрешить замену существующих файлов")
]
_DEFAULT_WAIT = 60.0


@operations_app.command("cp", help="Скопировать файл или каталог в другую папку NAS.")
@operations_app.command("mv", help="Переместить объект в другую папку NAS с подтверждением.")
@cli_command()
async def transfer(
    ctx: typer.Context,
    source: Remote,
    destination: Remote,
    overwrite: Overwrite = False,
    should_wait: Wait = True,
    timeout: Timeout = _DEFAULT_WAIT,
    is_confirmed: ConfirmOption = False,
    is_dry_run: DryRunOption = False,
    json_output: JsonOption = False,
) -> CommandResult:
    """Возвращает план, ID или статус копирования или перемещения. Отказ DSM вызывает DsmApiError."""
    is_move = ctx.info_name == "mv"
    source, destination = transfer_paths(source, destination, is_move=is_move)
    if not math.isfinite(timeout) or timeout <= 0:
        raise ConfigurationError("Укажите положительный таймаут в секундах.")
    connection = select_connection()
    action = "Перемещение" if is_move else "Копирование"
    message = describe(connection, f"{action} {source} → {destination}/")
    if overwrite:
        message += "\nРазрешена перезапись файлов."
    if is_dry_run:
        return preview(
            connection,
            message,
            operation="files.mv" if is_move else "files.cp",
            source=source,
            destination=destination,
            overwrite=overwrite,
        )
    if is_move or overwrite:
        confirm_action(message, is_confirmed, json_output)
    async with connection.create_client() as nas:
        task = await nas.files.start_copy_move(
            source, destination, remove_src=is_move, overwrite=overwrite
        )
        if not should_wait:
            return CommandResult(
                {"taskid": task.taskid},
                lambda _: typer.echo(f"Задача запущена. Проверка: files task {task.taskid}"),
            )
        status = await nas.files.wait_copy_move(task.taskid, timeout=timeout)
    return CommandResult(
        {**status, "taskid": task.taskid}, lambda _: typer.echo(f"Задача {task.taskid} завершена.")
    )


@operations_app.command("task")
@cli_command()
async def task_status(task_id: str, json_output: JsonOption = False) -> CommandResult:
    """Показать состояние задачи копирования или перемещения по ID."""
    async with create_client() as nas:
        status = await nas.files.copy_status(task_id)
    state = "завершена" if status.finished else "выполняется"
    return CommandResult(
        {**status.as_data(), "taskid": task_id}, lambda _: typer.echo(f"Задача {task_id} {state}.")
    )


@operations_app.command("rename")
@cli_command()
async def rename(
    path: Remote,
    new_name: str,
    is_confirmed: ConfirmOption = False,
    is_dry_run: DryRunOption = False,
    json_output: JsonOption = False,
) -> CommandResult:
    """Переименовать файл или папку на месте. Укажите новое имя без пути."""
    source = remote_path(path, allow_root=False)
    name = file_name(new_name)
    connection = select_connection()
    message = describe(connection, f"Переименование {source} → {name}")
    if is_dry_run:
        return preview(connection, message, operation="files.rename", source=source, new_name=name)
    confirm_action(message, is_confirmed, json_output)
    async with connection.create_client() as nas:
        result = await nas.files.rename(source, name)
    return CommandResult(result, lambda _: typer.echo(f"Новое имя: {name}"))


@operations_app.command("search")
@cli_command()
async def search(
    folder: Remote,
    pattern: str,
    limit: int = typer.Option(100, "--limit", min=1, max=10000),
    json_output: JsonOption = False,
) -> CommandResult:
    """Найти файлы и каталоги по маске имени в папке и её подкаталогах."""
    async with create_client() as nas:
        matches = await search_files(nas.files, folder, pattern, limit)
    return CommandResult(matches, lambda _: typer.echo("\n".join(matches) or "Совпадений нет."))
