"""CLI-команды для безопасного управления логином, паролем и сессионным кэшем Synology NAS."""

from pathlib import Path

import typer

from syno_cli.commands.common import console, local_command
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
    backend: str = typer.Option(
        "file",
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
    target = backend.strip().lower()
    if not username.strip() or not password:
        raise ConfigurationError("Укажите имя пользователя и непустой пароль.")
    if target not in {"file", "keyring"}:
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
    """Удалить все сохраненные пароли и очистить зашифрованный кэш сессии."""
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
    """Отобразить пользовательские пути platformdirs и статус зашифрованных данных."""
    settings = SynoSettings()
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
    create_config_file(USER_CONFIG_FILE, host, port)
    console.print("Создан config.env. Для сохранения учётных данных выполните syno_cli auth store.")
