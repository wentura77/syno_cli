"""Параметры подключения на время одного вызова Typer."""

from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

import typer

from syno_cli.facade import SynoDSM


@dataclass(frozen=True)
class _Options:
    """Переопределения TLS для текущей команды."""

    ca_cert: Path | None = None
    is_insecure: bool = False


_options = ContextVar("cli_connection", default=_Options())


def configure_connection(
    ctx: typer.Context,
    ca_cert: Path | None = typer.Option(None, "--ca-cert", help="Файл доверенных CA (PEM)."),
    is_insecure: bool = typer.Option(
        False, "--insecure", help="Отключить проверку сертификата HTTPS на один запуск."
    ),
) -> None:
    """Сохраняет параметры TLS до закрытия контекста команды.

    Args:
        ctx: Корневой контекст Typer.
        ca_cert: Дополнительные доверенные CA.
        is_insecure: Признак явного отказа от проверки сертификата.
    """
    token = _options.set(_Options(ca_cert, is_insecure))
    ctx.call_on_close(lambda: _options.reset(token))


def create_client() -> SynoDSM:
    """Возвращает клиент с настройками текущей команды или вызывает ConfigurationError."""
    options = _options.get()
    return SynoDSM(ca_cert=options.ca_cert, is_insecure=options.is_insecure)
