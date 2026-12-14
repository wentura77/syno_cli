"""Записи File Station, ссылки и состояние файловых операций."""

from pydantic import ConfigDict, Field, HttpUrl, TypeAdapter, field_validator

from syno_cli.models.base import Count, DsmModel

_HTTP_URL = TypeAdapter(HttpUrl)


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

    has_password: bool = False
    url: str = Field(repr=False, min_length=1)
    id: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_.-]+$")
    date_expired: str | None = None

    @field_validator("url")
    @classmethod
    def _valid_url(cls, value: str) -> str:
        parsed = _HTTP_URL.validate_python(value)
        if not value.isprintable() or parsed.username or parsed.password:
            raise ValueError("Недопустимый URL ссылки.")
        return value


class SharingResult(DsmModel):
    """Ответ DSM при создании публичных ссылок."""

    links: list[SharingLink] = Field(min_length=1)


class FileOperationError(DsmModel):
    """Ошибка отдельного объекта в ответе File Station."""

    code: int = Field(gt=0)


class CopyStatus(DsmModel):
    """Состояние CopyMove, прогресс и счётчики байтов."""

    error: int = Field(default=0, ge=0)
    is_successful: bool = Field(default=True, alias="success")
    taskid: str | None = None
    errors: list[FileOperationError] = Field(default_factory=list)
    finished: bool
    progress: float | int = 0
    processed_size: Count = 0
    total: Count = 0


class CopyTask(DsmModel):
    """Идентификатор запущенной на NAS задачи CopyMove."""

    taskid: str = Field(pattern=r"^[a-zA-Z0-9_.:-]{1,256}$")


class DirectoryEntry(FileEntry):
    """Объект каталога. Обход не должен угадывать тип по отсутствующему isdir."""

    is_dir: bool = Field(alias="isdir")


class DirectoryPage(DsmModel):
    """Страница списка File Station с явным типом каждого объекта."""

    files: list[DirectoryEntry]
    total: int | None = Field(default=None, ge=0)
    offset: int | None = Field(default=None, ge=0)


class LinkInfo(DsmModel):
    """Публичные метаданные ссылки без URL и пароля в представлении CLI."""

    model_config = ConfigDict(extra="ignore")
    id: str = Field(pattern=r"^[a-zA-Z0-9_.-]+$")
    path: str
    date_expired: str | None = Field(default=None, pattern=r"^[0-9-]*$")
    has_password: bool = False

    @field_validator("path")
    @classmethod
    def _printable(cls, value: str) -> str:
        if not value.isprintable():
            raise ValueError("Некорректный путь ссылки.")
        return value


class TransferSummary(DsmModel):
    """Число переданных файлов и каталогов вместе с корнем и итоговый путь."""

    destination: str
    files: int = 0
    directories: int = 1
