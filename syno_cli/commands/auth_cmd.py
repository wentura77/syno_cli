"""CLI-команды для безопасного управления логином, паролем и сессионным кэшем Synology NAS."""

from pathlib import Path

import typer

from syno_cli.commands.common import console, emit_output, local_command
from syno_cli.commands.confirmation import JsonOption
from syno_cli.commands.connection import selected_ca, selected_profile
from syno_cli.commands.inputs import address, credentials
from syno_cli.config import USER_CACHE_DIR, USER_CONFIG_DIR, USER_CONFIG_FILE, SynoSettings
from syno_cli.config_file import create_config_file
from syno_cli.credential_storage import has_stored_credentials
from syno_cli.models.profile import DEFAULT_PROFILE
from syno_cli.profile_access import clear_access, store_access
from syno_cli.profiles import ProfileStore

auth_app = typer.Typer(
    help="Безопасное шифрование и хранение учетных данных и сессии DSM (file / keyring)."
)


def _settings(name: str) -> SynoSettings:
    return SynoSettings() if name == DEFAULT_PROFILE else ProfileStore().settings(name)


def _stored_message(name: str, backend: str, path: Path) -> str:
    if name != DEFAULT_PROFILE:
        return f"Учётные данные сохранены для профиля {name}."
    if backend == "keyring":
        return "✓ Учетные данные успешно сохранены в системной связке ключей (keyring)."
    return f"✓ Учетные данные зашифрованы с привязкой к текущему ПК и сохранены в: {path}"


@auth_app.command("store")
@local_command
def auth_store(
    username: str | None = typer.Option(None, "--user", "-u", help="Имя пользователя DSM"),
    password: str | None = typer.Option(
        None,
        "--password",
        "-p",
        help="Пароль в аргументе виден другим процессам. Предпочтите скрытый ввод.",
    ),
    should_read_stdin: bool = typer.Option(
        False, "--password-stdin", help="Прочитать пароль из stdin. Укажите --user."
    ),
    backend: str | None = typer.Option(None, "--backend", "-b", help="Хранилище file или keyring"),
    json_output: JsonOption = False,
) -> None:
    """Сохранить логин и пароль выбранного NAS. Без параметров запрашивает их в терминале."""
    name = selected_profile()
    username, password = credentials(username, password, should_read_stdin, json_output)
    target = backend.strip().lower() if backend is not None else None
    config = _settings(name)
    stored_in = store_access(config, username, password, target)
    message = _stored_message(name, stored_in, config.credentials_file)
    emit_output(
        {"profile": name, "stored": True},
        json_output,
        lambda _: console.print(message, style="bold green", markup=False),
    )


@auth_app.command("clear")
@local_command
def auth_clear(json_output: JsonOption = False) -> None:
    """Удалить сохранённый пароль и кэш сессии выбранного профиля."""
    name = selected_profile()
    clear_access(_settings(name))
    message = (
        "✓ Зашифрованные учетные данные и кэш сессии полностью удалены."
        if name == DEFAULT_PROFILE
        else f"Пароль и кэш сессии профиля {name} удалены."
    )
    emit_output(
        {"profile": name, "cleared": True},
        json_output,
        lambda _: console.print(message, style="bold green", markup=False),
    )


@auth_app.command("status")
@local_command
def auth_status(json_output: JsonOption = False) -> None:
    """Показать настройки и наличие пароля без вывода логина, пароля и сессии."""
    name = selected_profile()
    config = _settings(name)
    has_creds = has_stored_credentials(
        config.session_backend, config.credentials_file, config.profile_key
    )
    if json_output:
        emit_output(
            {
                "profile": name,
                "server": config.base_url,
                "backend": config.session_backend,
                "has_credentials": has_creds,
            },
            True,
        )
        return
    _render_status(name, config, has_creds)


def _render_status(name: str, config: SynoSettings, has_creds: bool) -> None:
    if name == DEFAULT_PROFILE:
        _default_status(config, has_creds)
        return
    console.print(f"Профиль: {name}\nАдрес NAS: {config.base_url}", markup=False)
    console.print(
        f"Хранилище: {config.session_backend}\nCA: {config.ca_cert or 'системные'}",
        markup=False,
    )
    console.print(f"Пароль в хранилище: {'да' if has_creds else 'нет'}")


def _default_status(settings: SynoSettings, has_creds: bool) -> None:
    cred_path = Path(settings.credentials_file)
    session_path = Path(settings.session_file)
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
    host: str | None = typer.Option(None, "--host", help="DNS-имя или IP-адрес NAS"),
    port: int | None = typer.Option(None, "--port", min=1, max=65535, help="Порт HTTPS"),
    json_output: JsonOption = False,
) -> None:
    """Создать настройки подключения HTTPS без пароля."""
    name = selected_profile()
    host, port = address(host, port, json_output)
    if name != DEFAULT_PROFILE:
        ProfileStore().create(name, host, port, "file", selected_ca())
        message = f"Профиль {name} создан. Выполните syno_cli --profile {name} auth store."
    else:
        create_config_file(USER_CONFIG_FILE, host, port)
        message = "Создан config.env. Для сохранения учётных данных выполните syno_cli auth store."
    emit_output({"created": name}, json_output, lambda _: console.print(message))
