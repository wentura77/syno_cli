"""Первоначальная запись настроек подключения без учётных данных."""

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator

from syno_cli.exceptions import ConfigurationError
from syno_cli.models.profile import parse_host
from syno_cli.private_files import write_version


class _InitialConnection(BaseModel):
    """Параметры первого подключения без чтения окружения и файлов настроек."""

    model_config = ConfigDict(strict=True, frozen=True, hide_input_in_errors=True)
    host: str
    port: int = Field(ge=1, le=65535)

    _parse_host = field_validator("host")(parse_host)


def create_config_file(path: Path, host: str, port: int) -> None:
    """Создаёт новый пользовательский config.env с HTTPS без замены занятого пути.

    Args:
        path: Путь для новых настроек.
        host: DNS-имя или IP-адрес NAS.
        port: Номер порта HTTPS.

    Raises:
        ConfigurationError: Адрес отсутствует или настройки уже существуют.
        ValidationError: Некорректный адрес или порт.
        OSError: Каталог или файл недоступен.
    """
    settings = _InitialConnection(host=host, port=port)
    if not settings.host:
        raise ConfigurationError("Укажите адрес NAS.")
    content = f"SYNO_HOST={settings.host}\nSYNO_PORT={settings.port}\nSYNO_SECURE=true\n"
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        write_version(path, content, expected=None)
    except FileExistsError:
        raise ConfigurationError(
            "Файл config.env уже существует. Настройки сохранены без изменений."
        ) from None
