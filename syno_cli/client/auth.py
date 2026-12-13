"""Контракт ответа SYNO.API.Auth при входе в DSM."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, RootModel, ValidationError

from syno_cli.constants import DSM_ERR_BAD_CREDENTIALS, DSM_ERR_UNKNOWN
from syno_cli.exceptions import DsmAuthError

AUTH_API = "SYNO.API.Auth"


class _Session(BaseModel):
    """Идентификатор сессии, пригодный для передачи в cookie."""

    model_config = ConfigDict(hide_input_in_errors=True)
    # Допустимые байты cookie-octet по RFC 6265, разделители cookie исключены.
    sid: str = Field(pattern=r"^[\x21\x23-\x2B\x2D-\x3A\x3C-\x5B\x5D-\x7E]+$", repr=False)


class CachedSession(_Session):
    """Данные сохранённой сессии после проверки её области действия."""

    api_map: dict[str, dict[str, JsonValue]] = Field(default_factory=dict)


class _Success(BaseModel):
    """Успешная авторизация."""

    success: Literal[True]
    data: _Session


class _FailureDetail(BaseModel):
    """Код отказа DSM."""

    code: int = DSM_ERR_BAD_CREDENTIALS


class _Failure(BaseModel):
    """Отклонённая авторизация."""

    success: Literal[False]
    error: _FailureDetail = Field(default_factory=_FailureDetail)


class _Login(RootModel[_Success | _Failure]):
    """Выбирает структуру ответа по признаку успешного входа."""

    root: _Success | _Failure = Field(discriminator="success")


def parse_login(content: bytes) -> str:
    """Извлекает SID из ответа DSM без вывода исходных данных в ошибках.

    Args:
        content: Тело ответа в JSON.

    Returns:
        Идентификатор подтверждённой сессии.

    Raises:
        DsmAuthError: DSM отклонил вход или ответ не соответствует контракту.
    """
    try:
        response = _Login.model_validate_json(content).root
    except ValidationError:
        raise DsmAuthError(DSM_ERR_UNKNOWN, AUTH_API) from None
    if isinstance(response, _Failure):
        raise DsmAuthError(response.error.code, AUTH_API)
    return response.data.sid
