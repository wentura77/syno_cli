"""Обнаружение маршрутов DSM и выбор версий API."""

import httpx
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    TypeAdapter,
    ValidationError,
    field_validator,
)

from syno_cli.client.protocol import ApiMap, parse_response
from syno_cli.constants import DOWNLOAD_CHUNK_SIZE, DSM_ERR_API_NOT_EXISTS, DSM_ERR_UNKNOWN
from syno_cli.exceptions import DsmApiError, DsmUnsupportedApiError

INFO_API = "SYNO.API.Info"
_DEFAULT_PATH = "entry.cgi"
_MAX_MAP_BYTES = 4 * 1024 * 1024
_MAP: TypeAdapter[ApiMap] = TypeAdapter(ApiMap)


class _Endpoint(BaseModel):
    """Относительный путь CGI и максимальная версия API, объявленная DSM."""

    model_config = ConfigDict(hide_input_in_errors=True)
    path: str = Field(default=_DEFAULT_PATH, pattern=r"^/?(?:[\w.-]+/)*[\w.-]+$")
    version: int | None = Field(default=None, alias="maxVersion", ge=1)

    @field_validator("version", mode="before")
    @classmethod
    def _parse_version(cls, value: JsonValue) -> JsonValue:
        # DSM может прислать десятичную строку. True не должен стать версией 1.
        if isinstance(value, (bool, float)):
            raise ValueError("Ожидался целый номер версии DSM.")
        return value


async def discover(client: httpx.AsyncClient) -> ApiMap:
    """Возвращает карту API через HTTP-клиент DSM.

    Raises:
        DsmApiError: Неверный ответ сервера или структура карты API.
        httpx.HTTPError: Ошибка HTTP или транспорта.
    """
    params = {"api": INFO_API, "version": "1", "method": "query", "query": "all"}
    content = bytearray()
    async with client.stream("GET", "/webapi/query.cgi", params=params) as response:
        response.raise_for_status()
        async for chunk in response.aiter_bytes(DOWNLOAD_CHUNK_SIZE):
            if len(content) + len(chunk) > _MAX_MAP_BYTES:
                raise DsmApiError(DSM_ERR_UNKNOWN, INFO_API, "Превышен размер карты API")
            content.extend(chunk)
    data = parse_response(bytes(content), INFO_API)
    try:
        return _MAP.validate_python(data)
    except ValidationError:
        raise DsmApiError(DSM_ERR_UNKNOWN, INFO_API, "Некорректная карта API") from None


def _endpoint(api_map: ApiMap, api: str) -> _Endpoint:
    try:
        endpoint = _Endpoint.model_validate(api_map.get(api, {}))
    except ValidationError:
        raise DsmApiError(DSM_ERR_UNKNOWN, api, "Некорректный маршрут DSM") from None
    if any(part in {".", ".."} for part in endpoint.path.split("/")):
        raise DsmApiError(DSM_ERR_UNKNOWN, api, "Недопустимый путь CGI")
    return endpoint


def advertised_version(api_map: ApiMap, api: str) -> int:
    """Возвращает объявленную версию API без подстановки стандартного маршрута SDK.

    Raises:
        DsmUnsupportedApiError: Интерфейс отсутствует в карте.
        DsmApiError: DSM не сообщил корректный путь или максимальную версию.
    """
    if api not in api_map:
        raise DsmUnsupportedApiError(DSM_ERR_API_NOT_EXISTS, api)
    endpoint = _endpoint(api_map, api)
    if "path" not in endpoint.model_fields_set or endpoint.version is None:
        raise DsmApiError(DSM_ERR_UNKNOWN, api, "Неполный маршрут DSM")
    return endpoint.version


def resolve(api_map: ApiMap, api: str, default_version: int) -> tuple[str, int]:
    """Возвращает локальный путь и версию API из карты или стандартные значения.

    Args:
        api_map: Текущая карта интерфейсов DSM.
        api: Имя интерфейса.
        default_version: Версия при отсутствии maxVersion.

    Raises:
        DsmApiError: В карте указан недопустимый путь или версия.
    """
    endpoint = _endpoint(api_map, api)
    return f"/webapi/{endpoint.path.lstrip('/')}", endpoint.version or default_version
