"""Первоначальная запись настроек подключения без учётных данных."""

import os
from pathlib import Path

from syno_cli.config import SynoSettings
from syno_cli.constants import SECURE_FILE_PERMISSIONS
from syno_cli.exceptions import ConfigurationError


def create_config_file(path: Path, host: str, port: int) -> None:
    """Создаёт новый пользовательский config.env с HTTPS.

    Args:
        path: Путь для новых настроек.
        host: DNS-имя или IP-адрес NAS.
        port: Номер порта HTTPS.

    Raises:
        ConfigurationError: Адрес отсутствует или настройки уже существуют.
        ValidationError: Некорректный адрес или порт.
        OSError: Каталог или файл недоступен.
    """
    settings = SynoSettings.model_validate({"host": host, "port": port})
    if not settings.host:
        raise ConfigurationError("Укажите адрес NAS.")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(path, "x", encoding="utf-8", opener=_private_file) as stream:
            stream.write(
                f"SYNO_HOST={settings.host}\nSYNO_PORT={settings.port}\nSYNO_SECURE=true\n"
            )
    except FileExistsError:
        raise ConfigurationError(
            "Файл config.env уже существует. Настройки сохранены без изменений."
        ) from None


def _private_file(path: str, flags: int) -> int:
    return os.open(path, flags, SECURE_FILE_PERMISSIONS)
