"""Записи File Station, ссылки и состояние файловых операций."""

from pydantic import Field

from syno_cli.models.base import Count, DsmModel


class FileTimes(DsmModel):
    """Моменты изменения и создания в секундах Unix."""

    mtime: int | None = None
    crtime: int | None = None


class FileMetadata(DsmModel):
    """Размер объекта в байтах и временные метки."""

    size: Count = 0
    time: FileTimes = Field(default_factory=FileTimes)


class FileEntry(DsmModel):
    """Файл, каталог или общая папка File Station."""

    name: str
    path: str | None = None
    is_dir: bool = Field(default=True, alias="isdir")
    additional: FileMetadata = Field(default_factory=FileMetadata)


class SharingLink(DsmModel):
    """Ссылка File Station с необязательной защитой паролем."""

    url: str = Field(repr=False, min_length=1)
    has_password: bool = False


class SharingResult(DsmModel):
    """Ответ DSM при создании публичных ссылок."""

    links: list[SharingLink]


class CopyStatus(DsmModel):
    """Состояние CopyMove, прогресс и счётчики байтов."""

    finished: bool
    progress: float | int = 0
    processed_size: Count = 0
    total: Count = 0
