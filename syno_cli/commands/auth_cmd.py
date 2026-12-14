"""CLI-команды для безопасного управления логином, паролем и сессионным кэшем Synology NAS."""

from pathlib import Path

import typer

from syno_cli.commands.common import console, local_command
from syno_cli.commands.connection import selected_ca, selected_profile
from syno_cli.config import USER_CACHE_DIR, USER_CONFIG_DIR, USER_CONFIG_FILE, SynoSettings
from syno_cli.config_file import create_config_file
from syno_cli.constants import DEFAULT_HTTPS_PORT
from syno_cli.credential_storage import (
    clear_stored_credentials,
    get_credentials,
    save_credentials_to_file,
    save_credentials_to_keyring,
)
from syno_cli.exceptions import ConfigurationError
from syno_cli.models.profile import DEFAULT_PROFILE
from syno_cli.profile_access import clear_access, store_access
from syno_cli.profiles import ProfileStore
from syno_cli.session_storage import get_session_storage

auth_app = typer.Typer(
    help="Безопасное шифрование и хранение учетных данных и сессии DSM (file / keyring)."
)


@auth_app.command("store")
@local_command
def auth_store(
    username: str = typer.Option(
        ..., "--user", "-u", prompt="Логин пользователя DSM", help="Имя пользователя DSM"
    ),
    password: str = typer.Option(
        ...,
        "--password",
        "-p",
        prompt="Пароль от Synology DSM",
        hide_input=True,
        confirmation_prompt=True,
        help="Пароль пользователя DSM (скрытый ввод)",
    ),
    backend: str | None = typer.Option(
        None,
        "--backend",
        "-b",
        help="Бэкенд хранения: 'file' (шифрование с привязкой к ПК) или 'keyring' (связка ключей)",
    ),
) -> None:
    """Зашифровать и сохранить логин и пароль Synology DSM для текущего компьютера.

    Args:
        username: Имя пользователя для входа в DSM.
        password: Пароль пользователя (скрытый ввод).
        backend: Целевой бэкенд хранения (`'file'` или `'keyring'`).
    """
    target = backend.strip().lower() if backend is not None else None
    if not username.strip() or not password:
        raise ConfigurationError("Укажите имя пользователя и непустой пароль.")
    name = selected_profile()
    if name != DEFAULT_PROFILE:
        store_access(ProfileStore().settings(name), username, password, target)
        console.print(f"Учётные данные сохранены для профиля {name}.")
        return
    if target not in {None, "file", "keyring"}:
        raise ConfigurationError("Выберите хранилище file или keyring.")
    if target == "keyring":
        save_credentials_to_keyring(username, password)
        console.print(
            "[bold green]✓ Учетные данные успешно сохранены в системной связке ключей (keyring).[/bold green]"
        )
        return

    settings = SynoSettings()
    cred_path = Path(settings.credentials_file)
    save_credentials_to_file(username, password, cred_path)
    console.print(
        f"[bold green]✓ Учетные данные зашифрованы с привязкой к текущему ПК и сохранены в:[/bold green] {cred_path}"
    )


@auth_app.command("clear")
@local_command
def auth_clear() -> None:
    """Удалить сохранённый пароль и кэш сессии выбранного профиля."""
    name = selected_profile()
    if name != DEFAULT_PROFILE:
        clear_access(ProfileStore().settings(name))
        console.print(f"Пароль и кэш сессии профиля {name} удалены.")
        return
    settings = SynoSettings()
    cred_path = Path(settings.credentials_file)
    clear_stored_credentials(cred_path)

    storage = get_session_storage(settings.session_backend, Path(settings.session_file))
    storage.clear()
    Path(settings.session_file).unlink(missing_ok=True)

    console.print(
        "[bold green]✓ Зашифрованные учетные данные и кэш сессии полностью удалены.[/bold green]"
    )


@auth_app.command("status")
@local_command
def auth_status() -> None:
    """Отобразить настройки и наличие пароля выбранного профиля."""
    name = selected_profile()
    if name != DEFAULT_PROFILE:
        config = ProfileStore().settings(name)
        credentials = get_credentials(
            config.session_backend, config.credentials_file, profile_key=config.profile_key
        )
        console.print(f"Профиль: {name}\nАдрес NAS: {config.base_url}", markup=False)
        console.print(
            f"Хранилище: {config.session_backend}\nCA: {config.ca_cert or 'системные'}",
            markup=False,
        )
        console.print(f"Пароль в хранилище: {'да' if credentials else 'нет'}")
        return
    _default_status(SynoSettings())


def _default_status(settings: SynoSettings) -> None:
    cred_path = Path(settings.credentials_file)
    session_path = Path(settings.session_file)
    has_creds = get_credentials(settings.session_backend, cred_path) is not None

    console.print(f"[bold cyan]Адрес NAS:[/bold cyan]            {settings.base_url or 'не задан'}")
    console.print(f"[bold cyan]Бэкенд безопасности:[/bold cyan]  {settings.session_backend}")
    console.print(f"[bold cyan]Папка конфигурации:[/bold cyan]   {USER_CONFIG_DIR}")
    console.print(
        f"[bold cyan]Конфиг-файл:[/bold cyan]          {USER_CONFIG_FILE} ({'существует' if USER_CONFIG_FILE.exists() else 'нет'})"
    )
    console.print(
        f"[bold cyan]Файл учетных данных:[/bold cyan]  {cred_path} ({'существует' if cred_path.exists() else 'нет'})"
    )
    console.print(f"[bold cyan]Папка кэша:[/bold cyan]           {USER_CACHE_DIR}")
    console.print(
        f"[bold cyan]Файл кэша сессии:[/bold cyan]     {session_path} ({'существует' if session_path.exists() else 'нет'})"
    )
    console.print(
        f"[bold cyan]Пароль в хранилище:[/bold cyan]   "
        f"{'🟢 Загружен из защищенного хранилища' if has_creds else '⚪ Нет сохранённых данных'}"
    )


@local_command
def initialize(
    host: str = typer.Option(..., "--host", prompt="DNS-имя или IP-адрес NAS"),
    port: int = typer.Option(DEFAULT_HTTPS_PORT, "--port", prompt="Порт HTTPS", min=1, max=65535),
) -> None:
    """Создать настройки подключения HTTPS без пароля.

    Args:
        host: Имя сервера или IP-адрес.
        port: Порт DSM для подключения по HTTPS.
    """
    name = selected_profile()
    if name != DEFAULT_PROFILE:
        ProfileStore().create(name, host, port, "file", selected_ca())
        console.print(f"Профиль {name} создан. Выполните syno_cli --profile {name} auth store.")
        return
    create_config_file(USER_CONFIG_FILE, host, port)
    console.print("Создан config.env. Для сохранения учётных данных выполните syno_cli auth store.")
