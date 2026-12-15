"""Создание, просмотр и отзыв публичных ссылок File Station."""

from datetime import date

import typer

from syno_cli.commands.common import CommandResult, cli_command
from syno_cli.commands.confirmation import (
    ConfirmOption,
    DryRunOption,
    JsonOption,
    confirm_action,
    describe,
    preview,
)
from syno_cli.commands.connection import create_client, select_connection
from syno_cli.commands.output import require_prompt
from syno_cli.exceptions import ConfigurationError
from syno_cli.models.file_paths import remote_path, sharing_id
from syno_cli.models.files import SharingResult

share_app = typer.Typer(help="Публичные ссылки File Station.")


def _expiry(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        expires = date.fromisoformat(value)
    except ValueError:
        raise ConfigurationError("Укажите дату в формате YYYY-MM-DD.") from None
    if expires.isoformat() != value or expires <= date.today():
        raise ConfigurationError("Укажите будущую дату в формате YYYY-MM-DD.")
    return value


def _password() -> str:
    require_prompt("Для скрытого ввода пароля ссылки уберите --non-interactive.")
    value = typer.prompt("Пароль ссылки", hide_input=True, confirmation_prompt=True, err=True)
    if not isinstance(value, str) or not value.strip():
        raise ConfigurationError("Пароль ссылки не может быть пустым.")
    return value


@share_app.command("create")
@cli_command()
async def create_link(
    path: str,
    expires: str | None = typer.Option(None, "--expires", help="Дата окончания YYYY-MM-DD"),
    has_password: bool = typer.Option(False, "--password", help="Запросить пароль скрытым вводом"),
    is_confirmed: ConfirmOption = False,
    is_dry_run: DryRunOption = False,
    json_output: JsonOption = False,
) -> CommandResult:
    """Создать публичную ссылку и показать её URL. Храните его как секрет."""
    source = remote_path(path, allow_root=False)
    expiry = _expiry(expires)
    connection = select_connection()
    protection = "с паролем" if has_password else "БЕЗ пароля"
    message = describe(
        connection,
        f"Публичная ссылка {protection} на {source}, срок: {expiry or 'без ограничения'}",
    )
    if is_dry_run:
        return preview(
            connection,
            message,
            operation="files.share.create",
            source=source,
            expires=expiry or "",
            has_password=has_password,
        )
    confirm_action(message, is_confirmed, json_output)
    password = _password() if has_password else None
    async with connection.create_client() as nas:
        data = await nas.files.create_sharing_link(source, password, expiry)
    result = SharingResult.read(data)
    links = [
        link.model_dump(include={"id", "url", "has_password", "date_expired"}, exclude_unset=True)
        for link in result.links
    ]
    return CommandResult(
        {"links": links}, lambda _: typer.echo("\n".join(link.url for link in result.links))
    )


@share_app.command("list")
@cli_command()
async def list_links(
    offset: int = typer.Option(0, min=0),
    limit: int = typer.Option(100, min=1, max=1000),
    json_output: JsonOption = False,
) -> CommandResult:
    """Показать страницу ссылок с ID и путями без публикации URL и паролей."""
    async with create_client() as nas:
        links = await nas.files.sharing_links(offset, limit)
    rows = [link.as_data() for link in links]
    lines = [f"{link.id}  {link.path}  {link.date_expired or ''}" for link in links]
    return CommandResult(rows, lambda _: typer.echo("\n".join(lines) or "Ссылок нет."))


@share_app.command("revoke")
@cli_command()
async def revoke(
    link_id: str,
    is_confirmed: ConfirmOption = False,
    is_dry_run: DryRunOption = False,
    json_output: JsonOption = False,
) -> CommandResult:
    """Отозвать одну публичную ссылку по ID из files share list."""
    target = sharing_id(link_id)
    connection = select_connection()
    message = describe(connection, f"Отзыв публичной ссылки {target}")
    if is_dry_run:
        return preview(connection, message, operation="files.share.revoke", target=target)
    confirm_action(message, is_confirmed, json_output)
    async with connection.create_client() as nas:
        await nas.files.revoke_link(target)
    return CommandResult({"revoked": target}, lambda _: typer.echo(f"Ссылка {target} отозвана."))
