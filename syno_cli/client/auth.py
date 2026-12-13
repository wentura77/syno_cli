"""Вход и выход через SYNO.API.Auth, проверка идентификаторов сессии."""

from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, RootModel, ValidationError

from syno_cli.client.protocol import ApiMap
from syno_cli.config import SynoSettings
from syno_cli.constants import DSM_ERR_BAD_CREDENTIALS, DSM_ERR_UNKNOWN, SESSION_NAME
from syno_cli.exceptions import DsmAuthError

AUTH_API = "SYNO.API.Auth"
AUTH_VERSION = 6
AUTH_PATH = "/webapi/auth.cgi"


class _Session(BaseModel):
    """Идентификатор сессии, пригодный для передачи в cookie."""

    model_config = ConfigDict(hide_input_in_errors=True)
    # Допустимые байты cookie-octet по RFC 6265, разделители cookie исключены.
    sid: str = Field(pattern=r"^[\x21\x23-\x2B\x2D-\x3A\x3C-\x5B\x5D-\x7E]+$", repr=False)


class CachedSession(_Session):
    """Данные сохранённой сессии после проверки её области действия."""

    api_map: ApiMap = Field(default_factory=dict)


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


async def login(
    client: httpx.AsyncClient, config: SynoSettings, endpoint: tuple[str, int], otp_code: str | None
) -> str:
    """Отправляет реквизиты в теле POST и возвращает проверенный SID.

    Args:
        client: Клиент HTTPX для выбранного NAS.
        config: Настройки с учётными данными DSM.
        endpoint: Путь и версия SYNO.API.Auth.
        otp_code: Одноразовый код с приоритетом над настройками.

    Raises:
        DsmAuthError: Недопустимый ответ DSM или отказ во входе.
        httpx.HTTPError: Ошибка HTTP или транспорта.
    """
    path, version = endpoint
    form = {
        "api": AUTH_API,
        "version": str(version),
        "method": "login",
        "account": config.user,
        "passwd": config.password,
        "session": SESSION_NAME,
        "format": "sid",
    }
    if code := otp_code or config.otp_code:
        form["otp_code"] = code
    response = await client.post(path, data=form)
    response.raise_for_status()
    return parse_login(response.content)


async def logout(client: httpx.AsyncClient, endpoint: tuple[str, int], sid: str) -> None:
    """Завершает сессию sid по указанному маршруту DSM.

    Raises:
        httpx.HTTPError: Сервер не принял запрос или недоступен.
    """
    path, version = endpoint
    response = await client.post(
        path,
        headers={"Cookie": f"id={sid}"},
        data={
            "api": AUTH_API,
            "version": str(version),
            "method": "logout",
            "session": SESSION_NAME,
            "_sid": sid,
        },
    )
    response.raise_for_status()
