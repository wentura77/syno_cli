"""Проверенные сетевые параметры одного клиента DSM."""

from pydantic import BaseModel, ConfigDict, Field

from syno_cli.constants import DEFAULT_CONNECT_TIMEOUT_SEC, DEFAULT_TIMEOUT_SEC

MAX_READ_RETRIES = 5


class NetworkPolicy(BaseModel):
    """Таймауты подключения и ожидания данных в секундах и число повторов чтения.

    Таймауты должны быть конечными и положительными. Некорректные значения
    или превышение лимита повторов вызывают ValidationError.
    """

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", allow_inf_nan=False)
    retries: int = Field(default=2, ge=0, le=MAX_READ_RETRIES)
    connect_timeout: float = Field(default=DEFAULT_CONNECT_TIMEOUT_SEC, gt=0)
    read_timeout: float = Field(default=DEFAULT_TIMEOUT_SEC, gt=0)
