"""Цели удаления DSM и правила защиты корневых каталогов File Station."""

import re
from dataclasses import dataclass
from enum import StrEnum

from syno_cli.exceptions import ConfigurationError

_VOLUME = re.compile(r"volume(?:usb)?[0-9]+", re.IGNORECASE)
_CONTAINER = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*")
_TASK_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]*")


class DeleteOperation(StrEnum):
    """Идентификаторы команд удаления в отчёте предварительного просмотра."""

    FILE = "files.rm"
    CONTAINER = "docker.rm"
    TASK = "download.delete"


def deletion_path(path: str) -> str:
    """Возвращает путь внутри общей папки или вызывает ConfigurationError до запроса к NAS."""
    if not path.isprintable() or "\\" in path:
        raise ConfigurationError(
            "Укажите путь File Station без управляющих символов и обратных слэшей."
        )
    parts = path.removeprefix("/").rstrip("/").split("/")
    if any(not part or part != part.strip() or part in {".", ".."} for part in parts):
        raise ConfigurationError("Укажите однозначный путь к объекту внутри общей папки.")
    # File Station использует /share/file, а полный путь может включать том /volume1/share/file.
    root_depth = 2 if _VOLUME.fullmatch(parts[0]) else 1
    if len(parts) <= root_depth:
        raise ConfigurationError("Удаление корня тома или общей папки запрещено.")
    return "/" + "/".join(parts)


@dataclass(frozen=True, slots=True)
class Deletion:
    """Проверенная цель одной команды и режим принудительного выполнения в DSM."""

    operation: DeleteOperation
    target: str
    is_forced: bool = False

    @classmethod
    def file(cls, path: str) -> "Deletion":
        """Готовит удаление файла или папки. Небезопасный путь вызывает ConfigurationError."""
        return cls(DeleteOperation.FILE, deletion_path(path))

    @classmethod
    def container(cls, name: str, is_forced: bool) -> "Deletion":
        """Убирает префикс Docker и возвращает цель. Неверное имя вызывает ConfigurationError."""
        target = name.removeprefix("/")
        if not _CONTAINER.fullmatch(target):
            raise ConfigurationError("Укажите имя одного контейнера Docker.")
        return cls(DeleteOperation.CONTAINER, target, is_forced)

    @classmethod
    def tasks(cls, ids: str, is_forced: bool) -> "Deletion":
        """Разбирает ID задач через запятую. Пустой или неверный ID вызывает ConfigurationError."""
        targets = [item.strip(" ") for item in ids.split(",")]
        if not all(_TASK_ID.fullmatch(item) for item in targets):
            raise ConfigurationError("Укажите ID задач Download Station через запятую.")
        return cls(DeleteOperation.TASK, ",".join(targets), is_forced)
