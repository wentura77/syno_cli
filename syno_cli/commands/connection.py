"""Параметры подключения на время одного вызова Typer."""

import math
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

import typer

from syno_cli._version import __version__
from syno_cli.commands.output import OutputFormat, configure_output, require_prompt
from syno_cli.config import SynoSettings
from syno_cli.exceptions import ConfigurationError
from syno_cli.facade import SynoDSM
from syno_cli.models.network import MAX_READ_RETRIES, NetworkPolicy
from syno_cli.models.profile import DEFAULT_PROFILE, profile_name
from syno_cli.profiles import ProfileStore, resolve_settings

_DEFAULT_NETWORK = NetworkPolicy()


def _show_version(value: bool) -> None:
    if value:
        typer.echo(f"syno_cli {__version__}")
        raise typer.Exit()


def _seconds(value: float) -> float:
    if not math.isfinite(value) or value <= 0:
        raise typer.BadParameter("Укажите положительное конечное число секунд.")
    return value


@dataclass(frozen=True)
class _Options:
    """Параметры подключения и TLS для текущей команды."""

    profile: str | None = None
    ca_cert: Path | None = None
    is_insecure: bool = False
    should_prompt_otp: bool = False
    network: NetworkPolicy = _DEFAULT_NETWORK

    def selected(self) -> str:
        """Возвращает выбранное имя или вызывает ConfigurationError при неверном формате."""
        if self.profile is None:
            return ProfileStore().active()
        return profile_name(self.profile)


_options = ContextVar("cli_connection", default=_Options())


def _prompt_otp() -> str:
    require_prompt("Для ввода кода DSM уберите --non-interactive или отключите --otp.")
    code = typer.prompt("Код DSM", hide_input=True, err=True)
    if not isinstance(code, str) or not code.strip():
        raise ConfigurationError("Укажите непустой код DSM.")
    return code


@dataclass(frozen=True)
class SelectedConnection:
    """Снимок адреса и настроек NAS на момент предварительного просмотра."""

    profile: str
    settings: SynoSettings = field(repr=False)
    is_insecure: bool
    should_prompt_otp: bool
    network: NetworkPolicy = _DEFAULT_NETWORK

    def create_client(self) -> SynoDSM:
        """Создаёт клиент для показанного адреса. Неполные настройки вызывают ConfigurationError."""
        settings = self.settings.model_copy()
        if self.should_prompt_otp:
            settings.otp_code = _prompt_otp()
        return SynoDSM(settings=settings, is_insecure=self.is_insecure, network=self.network)


def select_connection() -> SelectedConnection:
    """Фиксирует параметры без доступа к хранилищам. Отсутствие адреса вызывает ConfigurationError."""
    options = _options.get()
    profile = options.selected()
    settings = resolve_settings(
        profile, None, {"ca_cert": options.ca_cert} if options.ca_cert else {}
    )
    if not settings.host:
        raise ConfigurationError("Укажите адрес NAS в SYNO_HOST или выполните syno_cli init.")
    return SelectedConnection(
        profile, settings, options.is_insecure, options.should_prompt_otp, options.network
    )


def configure_connection(
    ctx: typer.Context,
    should_show_version: bool = typer.Option(
        False,
        "--version",
        callback=_show_version,
        is_eager=True,
        help="Показать версию CLI и SDK и выйти без подключения к NAS.",
    ),
    output: OutputFormat = typer.Option(
        OutputFormat.TEXT, "--output", help="Формат результата. JSONL разделяет элементы списка."
    ),
    is_non_interactive: bool = typer.Option(
        False, "--non-interactive", help="Запретить диалоги CLI. Для подтверждения укажите --yes."
    ),
    profile: str | None = typer.Option(
        None, "--profile", envvar="SYNO_PROFILE", help="Имя NAS или default для config.env."
    ),
    ca_cert: Path | None = typer.Option(None, "--ca-cert", help="Файл доверенных CA (PEM)."),
    is_insecure: bool = typer.Option(
        False, "--insecure", help="Отключить проверку сертификата только для этого запуска."
    ),
    retries: int = typer.Option(
        _DEFAULT_NETWORK.retries,
        "--retries",
        min=0,
        max=MAX_READ_RETRIES,
        help="Повторы чтения при временных сбоях. 0 отключает их.",
    ),
    connect_timeout: float = typer.Option(
        _DEFAULT_NETWORK.connect_timeout,
        "--connect-timeout",
        callback=_seconds,
        help="Таймаут подключения в секундах.",
    ),
    read_timeout: float = typer.Option(
        _DEFAULT_NETWORK.read_timeout,
        "--read-timeout",
        callback=_seconds,
        help="Таймаут ожидания очередной порции данных в секундах.",
    ),
    should_prompt_otp: bool = typer.Option(
        False, "--otp", help="Запросить одноразовый код DSM скрытым вводом."
    ),
) -> None:
    """Сохраняет режим CLI и параметры подключения до закрытия контекста команды."""
    configure_output(ctx, output, is_non_interactive)
    network = NetworkPolicy(
        retries=retries, connect_timeout=connect_timeout, read_timeout=read_timeout
    )
    token = _options.set(_Options(profile, ca_cert, is_insecure, should_prompt_otp, network))
    ctx.call_on_close(lambda: _options.reset(token))


def selected_profile() -> str:
    """Возвращает имя из CLI, окружения или файла выбора. Неверное имя вызывает ConfigurationError."""
    return _options.get().selected()


def selected_network() -> NetworkPolicy:
    """Возвращает таймауты и лимит повторов для текущего вызова CLI."""
    return _options.get().network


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
            network=NetworkPolicy(retries=0),
        )
    name = options.selected()
    if name == DEFAULT_PROFILE and not options.should_prompt_otp:
        return SynoDSM(
            ca_cert=options.ca_cert, is_insecure=options.is_insecure, network=options.network
        )
    code = _prompt_otp() if options.should_prompt_otp else None
    return SynoDSM(
        profile=name,
        ca_cert=options.ca_cert,
        is_insecure=options.is_insecure,
        otp_code=code,
        network=options.network,
    )


def health_targets(targets: list[str], is_all: bool) -> tuple[str, ...]:
    """Выбирает NAS для health. Конфликтующие опции вызывают ConfigurationError."""
    options = _options.get()
    if not targets and not is_all:
        return (options.selected(),)
    if options.profile is not None or (targets and is_all):
        raise ConfigurationError(
            "Выберите один режим — --profile или SYNO_PROFILE, --target либо --all."
        )
    if options.should_prompt_otp or options.is_insecure or options.ca_cert:
        raise ConfigurationError(
            "Для --target и --all используйте настройки TLS и входа каждого профиля."
        )
    if not is_all:
        return tuple(profile_name(name) for name in targets)
    names = tuple(name for name in ProfileStore().names() if name != DEFAULT_PROFILE)
    if not names:
        raise ConfigurationError("Нет именованных профилей. Добавьте NAS через profile add.")
    return names


def health_factory() -> Callable[[str], SynoDSM]:
    """Возвращает фабрику для health с TLS и разовым кодом одиночного запуска."""
    options = _options.get()
    code = _prompt_otp() if options.should_prompt_otp else None

    def open_profile(name: str) -> SynoDSM:
        return SynoDSM(
            profile=name,
            ca_cert=options.ca_cert,
            is_insecure=options.is_insecure,
            otp_code=code,
            network=options.network,
        )

    return open_profile
