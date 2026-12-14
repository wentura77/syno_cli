"""Предварительный просмотр и подтверждение удаления через CLI."""

import sys
from typing import Annotated

import typer

from syno_cli.commands.common import CommandResult
from syno_cli.commands.connection import SelectedConnection, select_connection
from syno_cli.deletion import execute_deletion
from syno_cli.exceptions import ConfigurationError
from syno_cli.models.deletion import DeleteOperation, Deletion

ConfirmOption = Annotated[
    bool, typer.Option("--yes", "-y", help="Подтвердить удаление без вопроса")
]
DryRunOption = Annotated[
    bool, typer.Option("--dry-run", help="Показать план без подключения к NAS")
]

_ACTIONS = {
    DeleteOperation.FILE: "Удаление файла или папки",
    DeleteOperation.CONTAINER: "Удаление контейнера Docker",
    DeleteOperation.TASK: "Удаление задач Download Station",
}


def _describe(connection: SelectedConnection, deletion: Deletion) -> str:
    lines = [
        f"Профиль: {connection.profile}",
        f"Сервер: {connection.settings.base_url}",
        f"Операция: {_ACTIONS[deletion.operation]}",
        f"Объект: {deletion.target}",
    ]
    if deletion.is_forced:
        lines.append("Принудительный режим (--force)")
    if connection.is_insecure:
        lines.append("Внимание! Проверка сертификата отключена.")
    return "\n".join(lines)


def _preview(connection: SelectedConnection, deletion: Deletion) -> CommandResult:
    payload = {
        "dry_run": True,
        "profile": connection.profile,
        "server": connection.settings.base_url,
        "insecure": connection.is_insecure,
        "operation": deletion.operation.value,
        "target": deletion.target,
        "force": deletion.is_forced,
    }
    message = _describe(connection, deletion)
    return payload, lambda _: typer.echo(
        f"Предварительный просмотр\n{message}\nИзменения не выполнены."
    )


def _can_prompt() -> bool:
    return sys.stdin.isatty() and sys.stderr.isatty()


def _confirm(message: str, is_confirmed: bool, is_json: bool) -> None:
    if not is_confirmed and (is_json or not _can_prompt()):
        raise ConfigurationError(
            "Для удаления укажите --yes. Для предварительного просмотра используйте --dry-run."
        )
    if not is_json:
        typer.echo(message, err=True)
    if not is_confirmed and not typer.confirm("Подтвердить удаление?", default=False, err=True):
        raise typer.Abort()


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
    if is_dry_run:
        return _preview(connection, deletion)
    _confirm(_describe(connection, deletion), is_confirmed, is_json)
    async with connection.create_client() as nas:
        result = await execute_deletion(nas, deletion)
    return result, lambda _: typer.echo(f"Удалено: {deletion.target}")
