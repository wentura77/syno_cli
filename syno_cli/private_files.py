"""Закрытые файлы локальных настроек и зашифрованных данных."""

import os
import stat
from pathlib import Path
from tempfile import NamedTemporaryFile

from syno_cli.constants import SECURE_FILE_PERMISSIONS
from syno_cli.exceptions import ConfigurationError


def private_opener(path: str, flags: int) -> int:
    """Открывает путь с флагами open и режимом 0600. Ошибки ОС передаются вызывающему."""
    return os.open(path, flags, SECURE_FILE_PERMISSIONS)


def replace_private(path: Path, content: str) -> None:
    """Заменяет файл UTF-8 по указанному пути, сохраняя прежнюю версию при ошибке записи.

    Raises:
        OSError: Невозможно создать каталог, записать или заменить файл.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
    temporary = Path(stream.name)
    try:
        with stream:
            stream.write(content)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def read_private(path: Path, limit: int) -> bytes:
    """Читает до limit байт из обычного файла. Нарушение формата вызывает ConfigurationError.

    Raises:
        OSError: Невозможно получить доступ к файлу.
    """
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
        raise ConfigurationError("Проверьте тип и размер файла локального хранилища.")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ConfigurationError("Превышен размер файла локального хранилища.")
    return data.strip()
