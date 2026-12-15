"""Общий диалог подтверждения и локальный просмотр изменений NAS."""

import sys
from typing import Annotated

import typer

from syno_cli.commands.common import CommandResult
from syno_cli.commands.connection import SelectedConnection
from syno_cli.commands.output import is_non_interactive
from syno_cli.exceptions import ConfigurationError

ConfirmOption = Annotated[
    bool, typer.Option("--yes", "-y", help="Подтвердить операцию без вопроса")
]
DryRunOption = Annotated[
    bool, typer.Option("--dry-run", help="Показать план без подключения к NAS")
]
JsonOption = Annotated[bool, typer.Option("--json", "-j", help="Вывести результат в JSON")]


def _can_prompt() -> bool:
    return sys.stdin.isatty() and sys.stderr.isatty()


def confirm_action(
    message: str, is_confirmed: bool, is_json: bool, question: str = "Подтвердить операцию?"
) -> None:
    """Показывает цель. Без согласия вызывает typer.Abort или ConfigurationError для скриптов."""
    if not is_confirmed and (is_json or is_non_interactive() or not _can_prompt()):
        raise ConfigurationError(
            "Для выполнения укажите --yes. Для предварительного просмотра используйте --dry-run."
        )
    if not is_json:
        typer.echo(message, err=True)
    if not is_confirmed and not typer.confirm(question, default=False, err=True):
        raise typer.Abort()


def describe(connection: SelectedConnection, action: str) -> str:
    """Возвращает параметры NAS и описание операции без данных авторизации."""
    message = (
        f"Профиль: {connection.profile}\nСервер: {connection.settings.base_url}\nОперация: {action}"
    )
    if connection.is_insecure:
        message += "\nВнимание! Проверка сертификата отключена."
    return message


def preview(connection: SelectedConnection, message: str, **fields: str | bool) -> CommandResult:
    """Возвращает поля плана для JSON и текстовый отчёт без сетевого вызова."""
    payload = {
        "dry_run": True,
        "profile": connection.profile,
        "server": connection.settings.base_url,
        "insecure": connection.is_insecure,
        **fields,
    }
    return CommandResult(
        payload,
        lambda _: typer.echo(f"Предварительный просмотр\n{message}\nИзменения не выполнены."),
    )
