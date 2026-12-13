"""Обнаружение маршрутов DSM и выбор версий API."""

import httpx
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from syno_cli.client.protocol import ApiMap, parse_response
from syno_cli.constants import DSM_ERR_UNKNOWN
from syno_cli.exceptions import DsmApiError

_INFO_API = "SYNO.API.Info"
_DEFAULT_PATH = "entry.cgi"
_MAP: TypeAdapter[ApiMap] = TypeAdapter(ApiMap)


class _Endpoint(BaseModel):
    """Относительный путь CGI и максимальная версия API, объявленная DSM."""

    model_config = ConfigDict(hide_input_in_errors=True)
    path: str = Field(default=_DEFAULT_PATH, pattern=r"^/?(?:[\w.-]+/)*[\w.-]+$")
    version: int | None = Field(default=None, alias="maxVersion", ge=1)


async def discover(client: httpx.AsyncClient) -> ApiMap:
    """Возвращает карту API через HTTP-клиент DSM.

    Raises:
        DsmApiError: Неверный ответ сервера или структура карты API.
        httpx.HTTPError: Ошибка HTTP или транспорта.
    """
    response = await client.get(
        "/webapi/query.cgi",
        params={"api": _INFO_API, "version": "1", "method": "query", "query": "all"},
    )
    response.raise_for_status()
    data = parse_response(response.content, _INFO_API)
    try:
        return _MAP.validate_python(data)
    except ValidationError:
        raise DsmApiError(DSM_ERR_UNKNOWN, _INFO_API, "Некорректная карта API") from None


def resolve(api_map: ApiMap, api: str, default_version: int) -> tuple[str, int]:
    """Возвращает локальный путь и версию API из карты или стандартные значения.

    Args:
        api_map: Текущая карта интерфейсов DSM.
        api: Имя интерфейса.
        default_version: Версия при отсутствии maxVersion.

    Raises:
        DsmApiError: В карте указан недопустимый путь или версия.
    """
    try:
        endpoint = _Endpoint.model_validate(api_map.get(api, {}))
    except ValidationError:
        raise DsmApiError(DSM_ERR_UNKNOWN, api, "Некорректный маршрут DSM") from None
    if any(part in {".", ".."} for part in endpoint.path.split("/")):
        raise DsmApiError(DSM_ERR_UNKNOWN, api, "Недопустимый путь CGI")
    return f"/webapi/{endpoint.path.lstrip('/')}", endpoint.version or default_version
