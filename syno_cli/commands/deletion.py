"""Предварительный просмотр и подтверждение удаления через CLI."""

import typer

from syno_cli.commands.common import CommandResult
from syno_cli.commands.confirmation import confirm_action, describe, preview
from syno_cli.commands.connection import select_connection
from syno_cli.deletion import execute_deletion
from syno_cli.models.deletion import DeleteOperation, Deletion
from syno_cli.views.downloads import download_result

_ACTIONS = {
    DeleteOperation.FILE: "Удаление файла или папки",
    DeleteOperation.CONTAINER: "Удаление контейнера Docker",
    DeleteOperation.TASK: "Удаление задач Download Station",
}


async def run_deletion(
    deletion: Deletion, *, is_confirmed: bool, is_dry_run: bool, is_json: bool
) -> CommandResult:
    """Возвращает план или результат подтверждённой операции и функцию вывода.

    Args:
        deletion: Проверенная цель команды.
        is_confirmed: Передан флаг --yes.
        is_dry_run: Показать план без подключения к NAS.
        is_json: Отключить диалог и сохранить машинный вывод.

    Raises:
        ConfigurationError: Нет адреса или явного подтверждения в сценарии автоматизации.
        typer.Abort: Пользователь отменил операцию.
        DsmApiError: DSM отклонил запрос.
    """
    connection = select_connection()
    action = f"{_ACTIONS[deletion.operation]}\nОбъект: {deletion.target}"
    if deletion.is_forced:
        action += "\nПринудительный режим (--force)"
    message = describe(connection, action)
    if is_dry_run:
        return preview(
            connection,
            message,
            operation=deletion.operation.value,
            target=deletion.target,
            force=deletion.is_forced,
        )
    confirm_action(message, is_confirmed, is_json, "Подтвердить удаление?")
    async with connection.create_client() as nas:
        result = await execute_deletion(nas, deletion)
    if deletion.operation == DeleteOperation.TASK:
        result = download_result(result)
    return CommandResult(result, lambda _: typer.echo(f"Удалено: {deletion.target}"))
