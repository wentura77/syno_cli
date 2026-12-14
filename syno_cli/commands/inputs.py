"""Разбор входных данных для инициализации NAS и сохранения пароля."""

import sys

import typer

from syno_cli.commands.output import is_non_interactive
from syno_cli.constants import DEFAULT_HTTPS_PORT
from syno_cli.exceptions import ConfigurationError

_MAX_PASSWORD_BYTES = 64 * 1024


def _stdin_password() -> str:
    if sys.stdin.isatty():
        raise ConfigurationError("Для --password-stdin перенаправьте файл или канал в stdin.")
    # Два байта оставлены для CRLF и ещё один для обнаружения превышения лимита.
    raw = sys.stdin.buffer.read(_MAX_PASSWORD_BYTES + 3)
    raw = raw.removesuffix(b"\r\n") if raw.endswith(b"\r\n") else raw.removesuffix(b"\n")
    if len(raw) > _MAX_PASSWORD_BYTES or b"\n" in raw or b"\r" in raw or b"\x00" in raw:
        raise ConfigurationError("Ожидается одна строка пароля до 64 КиБ без нулевых байтов.")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ConfigurationError("Для --password-stdin требуется UTF-8.") from None


def _username(username: str | None, can_prompt: bool) -> str:
    if username is None and can_prompt:
        username = typer.prompt("Логин пользователя DSM", err=True)
    if not username or not username.strip():
        raise ConfigurationError("Укажите логин DSM через --user.")
    return username


def credentials(
    username: str | None, password: str | None, should_read_stdin: bool, is_json: bool
) -> tuple[str, str]:
    """Возвращает логин и пароль. Конфликт источников или неполный ввод вызывает ConfigurationError."""
    if should_read_stdin and password is not None:
        raise ConfigurationError(
            "Укажите только один источник пароля, --password-stdin или --password."
        )
    can_prompt = not (should_read_stdin or is_json or is_non_interactive())
    username = _username(username, can_prompt)
    if should_read_stdin:
        password = _stdin_password()
    if password is None and can_prompt:
        password = typer.prompt(
            "Пароль от Synology DSM", hide_input=True, confirmation_prompt=True, err=True
        )
    if not password:
        raise ConfigurationError("Передайте непустой пароль через --password-stdin.")
    return username, password


def address(host: str | None, port: int | None, is_json: bool) -> tuple[str, int]:
    """Возвращает адрес NAS и порт HTTPS. Отсутствие адреса вызывает ConfigurationError."""
    can_prompt = not (is_json or is_non_interactive())
    if host is None and can_prompt:
        host = typer.prompt("DNS-имя или IP-адрес NAS", err=True)
    if not host:
        raise ConfigurationError("Укажите адрес NAS через --host.")
    if port is None and can_prompt:
        port = typer.prompt("Порт HTTPS", default=DEFAULT_HTTPS_PORT, type=int, err=True)
    return host, DEFAULT_HTTPS_PORT if port is None else port
