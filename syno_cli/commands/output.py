"""Формат вывода и режим диалогов на время одного запуска CLI."""

import json
import sys
from contextvars import ContextVar
from dataclasses import dataclass
from enum import StrEnum

import typer
from pydantic import BaseModel

from syno_cli.exceptions import ConfigurationError


class OutputFormat(StrEnum):
    """Форматы результатов для терминала и скриптов."""

    TEXT = "text"
    JSON = "json"
    JSONL = "jsonl"


@dataclass(frozen=True)
class _Options:
    """Настройки ввода и вывода текущей команды."""

    output: OutputFormat = OutputFormat.TEXT
    is_non_interactive: bool = False


_options = ContextVar("cli_output", default=_Options())


def configure_output(ctx: typer.Context, output: OutputFormat, is_non_interactive: bool) -> None:
    """Устанавливает опции до закрытия корневого контекста Typer."""
    token = _options.set(_Options(output, is_non_interactive))
    ctx.call_on_close(lambda: _options.reset(token))


def is_non_interactive() -> bool:
    """Возвращает запрет диалогов, заданный флагом --non-interactive."""
    return _options.get().is_non_interactive


def require_prompt(message: str) -> None:
    """Вызывает ConfigurationError с безопасным сообщением, если диалоги запрещены."""
    if is_non_interactive():
        raise ConfigurationError(message)


def prepare_output(params: dict[str, object]) -> bool:
    """Согласует локальный --json с глобальным форматом до запуска диалогов и индикаторов."""
    if _options.get().output != OutputFormat.TEXT:
        params["json_output"] = True
    return params.get("json_output") is True


def write_json(data: object) -> None:
    """Пишет результат в stdout. В JSONL разделяет только верхний список.

    Raises:
        ValueError: В ответе встречается недопустимое число JSON.
        OSError: Поток вывода недоступен.
    """
    if isinstance(data, BaseModel):
        data = data.model_dump(mode="json")
    elif not isinstance(data, (dict, list)):
        data = {"result": str(data)}

    if _options.get().output == OutputFormat.JSONL:
        rows = data if isinstance(data, list) else (data,)
        for row in rows:
            line = json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            sys.stdout.write(line + "\n")
    else:
        sys.stdout.write(json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n")
    sys.stdout.flush()
