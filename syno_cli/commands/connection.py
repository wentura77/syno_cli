"""Параметры подключения на время одного вызова Typer."""

from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

import typer

from syno_cli.exceptions import ConfigurationError
from syno_cli.facade import SynoDSM
from syno_cli.models.profile import DEFAULT_PROFILE, profile_name
from syno_cli.profiles import ProfileStore


@dataclass(frozen=True)
class _Options:
    """Параметры подключения и TLS для текущей команды."""

    profile: str | None = None
    ca_cert: Path | None = None
    is_insecure: bool = False
    should_prompt_otp: bool = False

    def selected(self) -> str:
        """Возвращает выбранное имя или вызывает ConfigurationError при неверном формате."""
        if self.profile is None:
            return ProfileStore().active()
        return profile_name(self.profile)


_options = ContextVar("cli_connection", default=_Options())


def configure_connection(
    ctx: typer.Context,
    profile: str | None = typer.Option(
        None, "--profile", envvar="SYNO_PROFILE", help="Имя NAS или default для config.env."
    ),
    ca_cert: Path | None = typer.Option(None, "--ca-cert", help="Файл доверенных CA (PEM)."),
    is_insecure: bool = typer.Option(
        False, "--insecure", help="Отключить проверку сертификата только для этого запуска."
    ),
    should_prompt_otp: bool = typer.Option(
        False, "--otp", help="Запросить одноразовый код DSM скрытым вводом."
    ),
) -> None:
    """Сохраняет профиль, параметры TLS и запрос OTP до закрытия контекста команды."""
    token = _options.set(_Options(profile, ca_cert, is_insecure, should_prompt_otp))
    ctx.call_on_close(lambda: _options.reset(token))


def selected_profile() -> str:
    """Возвращает имя из CLI, окружения или файла выбора. Неверное имя вызывает ConfigurationError."""
    return _options.get().selected()


def selected_ca() -> Path | None:
    """Возвращает путь CA, явно переданный текущей команде."""
    return _options.get().ca_cert


def diagnostic_profile() -> str:
    """Возвращает профиль для проверки HTTPS или вызывает ConfigurationError при конфликте."""
    options = _options.get()
    if options.is_insecure:
        raise ConfigurationError("doctor проверяет сертификат NAS. Уберите --insecure.")
    if options.should_prompt_otp:
        raise ConfigurationError("doctor работает без входа в DSM. Уберите --otp.")
    return options.selected()


def create_client(ctx: typer.Context | None = None) -> SynoDSM:
    """Создаёт клиент команды или автодополнения. Ошибка выбора вызывает ConfigurationError."""
    options = _options.get()
    # При автодополнении Typer разбирает опции без запуска callback корневой команды.
    if ctx is not None:
        params = ctx.find_root().params
        profile = params.get("profile")
        ca_cert = params.get("ca_cert")
        options = _Options(
            profile if isinstance(profile, str) else None,
            ca_cert if isinstance(ca_cert, Path) else None,
        )
    name = options.selected()
    if name == DEFAULT_PROFILE and not options.should_prompt_otp:
        return SynoDSM(ca_cert=options.ca_cert, is_insecure=options.is_insecure)
    code = typer.prompt("Код DSM", hide_input=True, err=True) if options.should_prompt_otp else None
    return SynoDSM(
        profile=name, ca_cert=options.ca_cert, is_insecure=options.is_insecure, otp_code=code
    )
