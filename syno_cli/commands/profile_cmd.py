"""Локальные команды управления профилями Synology NAS."""

from pathlib import Path

import typer

from syno_cli.commands.common import console, emit_output, local_command
from syno_cli.commands.connection import selected_ca, selected_profile
from syno_cli.constants import DEFAULT_HTTPS_PORT
from syno_cli.models.profile import DEFAULT_PROFILE, profile_name
from syno_cli.profiles import ProfileStore

profile_app = typer.Typer(help="Профили подключения к NAS. default использует обычные настройки.")


@profile_app.command("add")
@local_command
def profile_add(
    name: str = typer.Argument(..., help="Имя профиля"),
    host: str = typer.Option(..., "--host", help="DNS-имя или IP-адрес NAS"),
    port: int = typer.Option(DEFAULT_HTTPS_PORT, "--port", min=1, max=65535),
    backend: str = typer.Option(
        "file", "--backend", help="Хранилище пароля и SID, file или keyring"
    ),
    ca_cert: Path | None = typer.Option(None, "--ca-cert", help="Файл сертификатов CA (PEM)"),
) -> None:
    """Создать профиль HTTPS без пароля и без переключения текущего NAS."""
    ProfileStore().create(name, host, port, backend, ca_cert or selected_ca())
    console.print(f"Профиль {name} создан. Выполните syno_cli --profile {name} auth store.")


@profile_app.command("list")
@local_command
def profile_list(
    json_output: bool = typer.Option(False, "--json", "-j", help="Вывести имена в JSON"),
) -> None:
    """Перечислить профили без чтения паролей. Звёздочка показывает текущий выбор."""
    selected = selected_profile()
    names = [DEFAULT_PROFILE, *ProfileStore().names()]
    if json_output:
        emit_output({"selected": selected, "profiles": names}, True)
        return
    for name in names:
        console.print(f"{'*' if selected == name else ' '} {name}", markup=False)


@profile_app.command("current")
@local_command
def profile_current() -> None:
    """Вывести имя профиля с учётом --profile и SYNO_PROFILE."""
    name = selected_profile()
    if name != DEFAULT_PROFILE:
        ProfileStore().load(name)
    typer.echo(name)


@profile_app.command("use")
@local_command
def profile_use(name: str = typer.Argument(..., help="Имя профиля или default")) -> None:
    """Сохранить выбор для последующих команд без --profile и SYNO_PROFILE."""
    ProfileStore().select(name)
    console.print(f"Выбор сохранён для CLI — {name}.")


@profile_app.command("remove")
@local_command
def profile_remove(
    name: str = typer.Argument(..., help="Имя удаляемого профиля"),
    is_confirmed: bool = typer.Option(False, "--yes", "-y", help="Пропустить подтверждение"),
) -> None:
    """Удалить профиль, его пароль и SID. Если он выбран, вернуть настройку default."""
    name = profile_name(name)
    if not is_confirmed and not typer.confirm(f"Удалить профиль {name}, пароль и сессию?"):
        return
    ProfileStore().remove(name)
    console.print(f"Профиль {name} удалён.")
