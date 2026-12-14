"""Закрытые файлы локальных настроек и зашифрованных данных."""

import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from syno_cli.constants import SECURE_FILE_PERMISSIONS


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
