"""Контракты общего ответа DSM и параметры авторизованного вызова."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import IO, TypeAlias

from pydantic import BaseModel, ConfigDict, JsonValue, StrictBool, ValidationError, field_validator

from syno_cli.constants import AUTH_ERROR_CODES, DSM_ERR_UNKNOWN, UNSUPPORTED_API_CODES
from syno_cli.exceptions import DsmApiError, DsmAuthError, DsmUnsupportedApiError
from syno_cli.models.base import ApiData as ApiData
from syno_cli.models.base import ApiResult

ApiMap: TypeAlias = dict[str, ApiData]
Parameters: TypeAlias = Mapping[str, JsonValue]
FileContent: TypeAlias = IO[bytes] | bytes | str
FilePart: TypeAlias = (
    FileContent
    | tuple[str | None, FileContent]
    | tuple[str | None, FileContent, str | None]
    | tuple[str | None, FileContent, str | None, Mapping[str, str]]
)
Files: TypeAlias = Mapping[str, FilePart]


@dataclass(frozen=True, slots=True)
class ApiCall:
    """Маршрут одного вызова DSM и секрет текущей сессии."""

    api: str
    method: str
    path: str
    version: int
    sid: str = field(repr=False)

    @property
    def routing(self) -> dict[str, str]:
        """Возвращает только публичные параметры маршрутизации CGI."""
        return {"api": self.api, "version": str(self.version), "method": self.method}

    @property
    def headers(self) -> dict[str, str]:
        """Возвращает cookie сессии для HTTP-заголовков."""
        return {"Cookie": f"id={self.sid}"}


class _Error(BaseModel):
    """Числовой код ошибки DSM."""

    code: int = DSM_ERR_UNKNOWN

    @field_validator("code", mode="before")
    @classmethod
    def _parse_code(cls, value: JsonValue) -> int:
        # Приведение строки или float к коду истечения SID может повторно отправить POST.
        # Сохраняем отказ DSM, чтобы при скачивании он не считался содержимым файла.
        return value if type(value) is int else DSM_ERR_UNKNOWN


class _Reply(BaseModel):
    """Общая оболочка JSON-ответа DSM без привязки к пакету NAS."""

    model_config = ConfigDict(hide_input_in_errors=True, allow_inf_nan=False)
    success: StrictBool
    data: JsonValue = None
    error: _Error | None = None

    @property
    def error_code(self) -> int:
        """Возвращает протокольный код ошибки или код неизвестной ошибки."""
        return self.error.code if self.error else DSM_ERR_UNKNOWN


def parse_payload(content: bytes, api: str) -> ApiResult:
    """Разбирает ответ DSM и возвращает объект или список результатов.

    Args:
        content: Тело ответа в байтах.
        api: Название вызванного API.

    Raises:
        DsmAuthError: DSM отклонил учётные данные.
        DsmApiError: DSM вернул ошибку или нарушил контракт ответа.
    """
    try:
        reply = _Reply.model_validate_json(content)
    except ValidationError:
        raise DsmApiError(DSM_ERR_UNKNOWN, api, "Некорректный ответ DSM") from None
    if not reply.success:
        if reply.error_code in UNSUPPORTED_API_CODES:
            raise DsmUnsupportedApiError(reply.error_code, api)
        error = DsmAuthError if reply.error_code in AUTH_ERROR_CODES else DsmApiError
        raise error(reply.error_code, api)
    if reply.data is None:
        return {}
    if isinstance(reply.data, dict):
        return reply.data
    return records(reply.data)


def require_object(value: ApiResult, api: str) -> ApiData:
    """Возвращает объект data или вызывает DsmApiError для неожиданного массива."""
    if isinstance(value, list):
        raise DsmApiError(DSM_ERR_UNKNOWN, api, "Ожидался объект данных DSM")
    return value


def parse_response(content: bytes, api: str) -> ApiData:
    """Разбирает одиночный ответ DSM или вызывает DsmApiError при неверной структуре."""
    return require_object(parse_payload(content, api), api)


def stream_error(content: bytes) -> int | None:
    """Возвращает код ошибки DSM для JSON-ответа или None для содержимого файла."""
    try:
        reply = _Reply.model_validate_json(content)
    except ValidationError:
        return None
    return None if reply.success else reply.error_code


def records(value: JsonValue) -> list[ApiData]:
    """Возвращает записи списка DSM, отклоняя некорректные элементы с DsmApiError."""
    if not isinstance(value, list):
        raise DsmApiError(DSM_ERR_UNKNOWN, details="Ожидался список записей DSM")
    result: list[ApiData] = []
    for item in value:
        if not isinstance(item, dict):
            raise DsmApiError(DSM_ERR_UNKNOWN, details="Некорректная запись DSM")
        result.append(item)
    return result
