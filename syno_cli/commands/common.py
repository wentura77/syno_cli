"""Централизованная инфраструктура CLI: единый декоратор команд и маршрутизация вывода."""

import asyncio
import json
import sys
from functools import wraps
from typing import Any, Callable, Coroutine, Optional, ParamSpec, TypeAlias, TypeVar

import httpx
import typer
from keyring.errors import KeyringError
from pydantic import BaseModel, ValidationError
from rich.console import Console

from syno_cli.client.auth import AUTH_API
from syno_cli.client.discovery import INFO_API
from syno_cli.constants import DSM_ERR_API_NOT_EXISTS, DSM_ERR_UNKNOWN, ExitCode
from syno_cli.exceptions import (
    DSM_ERROR_CODES,
    ComposeFileNotFoundError,
    ConfigurationError,
    CopyTimeoutError,
    DsmApiError,
    DsmAuthError,
    DsmBatchError,
    TransferIntegrityError,
)

console = Console(stderr=False)
error_console = Console(stderr=True)

T = TypeVar("T")
RenderCallback: TypeAlias = Optional[Callable[[Any], None]]
CommandResult: TypeAlias = tuple[Any, RenderCallback]


def emit_output(
    data: Any,
    json_output: bool,
    render_func: RenderCallback = None,
) -> None:
    """Осуществляет централизованный вывод результата работы команды.

    Args:
        data: Данные ответа (Pydantic-модель, список, словарь или примитив).
        json_output: Флаг принудительного вывода в формате JSON.
        render_func: Пользовательская функция отрисовки Rich-таблицы или панели.
    """
    if json_output:
        if isinstance(data, BaseModel):
            payload = data.model_dump_json(indent=2)
        elif isinstance(data, (dict, list)):
            payload = json.dumps(data, indent=2, ensure_ascii=False)
        else:
            payload = json.dumps({"result": str(data)}, indent=2, ensure_ascii=False)
        sys.stdout.write(payload + "\n")
        sys.stdout.flush()
        return

    if render_func is not None:
        render_func(data)
    elif isinstance(data, BaseModel):
        console.print(data.model_dump())
    elif isinstance(data, str):
        console.print(data)


def _network_message(exc: httpx.HTTPError | OSError) -> str:
    if isinstance(exc, (CopyTimeoutError, TransferIntegrityError)):
        return str(exc)
    if isinstance(exc, FileExistsError):
        return "Путь назначения уже существует. Выберите другой путь."
    if isinstance(exc, ComposeFileNotFoundError):
        return "Файл compose не найден."
    if isinstance(exc, FileNotFoundError):
        return "Локальный файл не найден."
    if isinstance(exc, httpx.HTTPStatusError):
        return f"Сервер DSM вернул HTTP {exc.response.status_code}."
    if isinstance(exc, httpx.TimeoutException):
        return "Истекло время ожидания ответа NAS."
    if "CERTIFICATE_VERIFY_FAILED" in str(exc):
        return "Ошибка проверки сертификата TLS. Проверьте имя NAS и укажите CA через --ca-cert."
    return "Ошибка соединения с NAS или доступа к файлу."


def _api_message(exc: DsmApiError) -> str:
    if exc.api_name == "SYNO.FileStation.CopyMove":
        return "Не удалось выполнить операцию копирования или перемещения File Station."
    if isinstance(exc, DsmBatchError):
        return f"Задачи Download Station с ошибками — {exc.failed_count}."
    if exc.api_name == INFO_API and exc.code == DSM_ERR_UNKNOWN:
        return "Не удалось получить карту API DSM. Проверьте адрес NAS и путь /webapi/query.cgi."
    if exc.api_name == AUTH_API and not isinstance(exc, DsmAuthError):
        if exc.code == DSM_ERR_API_NOT_EXISTS:
            return "В карте DSM отсутствует SYNO.API.Auth."
        if exc.code == DSM_ERR_UNKNOWN:
            return "Проверьте путь и максимальную версию SYNO.API.Auth в карте DSM."
    return DSM_ERROR_CODES.get(exc.code, "Ошибка Synology DSM API")


def _classify_error(exc: Exception) -> tuple[str, str, ExitCode]:
    if isinstance(exc, DsmAuthError):
        return "AuthError", _api_message(exc), ExitCode.AUTH_ERROR
    if isinstance(exc, DsmApiError):
        return "DsmApiError", _api_message(exc), ExitCode.API_ERROR
    if isinstance(exc, typer.Abort):
        return "Cancelled", "Операция отменена.", ExitCode.CANCELLED
    if isinstance(exc, KeyringError):
        return (
            "ConfigurationError",
            "Системная связка ключей недоступна. Проверьте keyring.",
            ExitCode.VALIDATION_ERROR,
        )
    if isinstance(exc, ConfigurationError):
        return "ConfigurationError", str(exc), ExitCode.VALIDATION_ERROR
    if isinstance(exc, ValidationError):
        return "ValidationError", "Ошибка схемы данных.", ExitCode.VALIDATION_ERROR
    if isinstance(exc, (httpx.HTTPError, OSError)):
        return "NetworkError", _network_message(exc), ExitCode.NETWORK_ERROR
    return "UnexpectedError", "Непредвиденный сбой.", ExitCode.UNEXPECTED_ERROR


def _handle_cli_exception(exc: Exception, json_output: bool) -> int:
    """Форматирует перехваченное исключение в stderr и возвращает код выхода процесса.

    Args:
        exc: Перехваченное исключение.
        json_output: Выводить ли ошибку в формате JSON.

    Returns:
        int: Код завершения процесса из `ExitCode`.
    """
    error_type, detail, exit_code = _classify_error(exc)
    err_payload: dict[str, str | int] = {"error": error_type, "detail": detail}
    if isinstance(exc, DsmApiError):
        err_payload["code"] = exc.code
        detail = f"DSM ({exc.code}): {detail}"
    if json_output:
        sys.stderr.write(json.dumps(err_payload, ensure_ascii=False) + "\n")
    else:
        error_console.print(detail, style="bold red", markup=False)
    return int(exit_code)


def cli_command(
    spinner_message: Optional[str] = None,
) -> Callable[
    [Callable[..., Coroutine[Any, Any, CommandResult]]],
    Callable[..., None],
]:
    """Декоратор консольных команд для запуска корутин и централизованной обработки ошибок.

    Args:
        spinner_message: Текст для анимации ожидания в терминале.

    Returns:
        Callable: Обернутая синхронная функция для регистрации в Typer.
    """

    def decorator(
        func: Callable[..., Coroutine[Any, Any, CommandResult]],
    ) -> Callable[..., None]:
        @wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> None:
            json_output: bool = bool(kwargs.get("json_output", False))

            async def _executor() -> None:
                if spinner_message and not json_output:
                    with console.status(f"[bold cyan]{spinner_message}[/bold cyan]"):
                        result, render_func = await func(*args, **kwargs)
                else:
                    result, render_func = await func(*args, **kwargs)
                emit_output(result, json_output=json_output, render_func=render_func)

            try:
                asyncio.run(_executor())
            except Exception as exc:
                sys.exit(_handle_cli_exception(exc, json_output))

        return wrapper

    return decorator


_Params = ParamSpec("_Params")


def local_command(func: Callable[_Params, None]) -> Callable[_Params, None]:
    """Защищает локальные команды от вывода содержимого исключений хранилища.

    Args:
        func: Синхронный обработчик локальной команды.

    Returns:
        Обработчик с теми же параметрами и общей диагностикой CLI.
    """

    @wraps(func)
    def wrapper(*args: _Params.args, **kwargs: _Params.kwargs) -> None:
        try:
            func(*args, **kwargs)
        except Exception as exc:
            sys.exit(_handle_cli_exception(exc, json_output=bool(kwargs.get("json_output", False))))

    return wrapper
