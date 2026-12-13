"""Задачи, скорости и результаты пакетных команд Download Station."""

from collections.abc import Iterable

from pydantic import Field

from syno_cli.exceptions import DsmBatchError
from syno_cli.models.base import ApiResult, Count, DsmModel


class DownloadStats(DsmModel):
    """Мгновенные скорости скачивания и отдачи в байтах в секунду."""

    speed_download: Count = 0
    speed_upload: Count = 0

    @classmethod
    def aggregate(cls, tasks: Iterable["DownloadTask"]) -> "DownloadStats":
        """Суммирует скорости задач в байтах в секунду для DSM без API статистики."""
        download = upload = 0
        for task in tasks:
            transfer = task.additional.transfer
            download += int(transfer.speed_download)
            upload += int(transfer.speed_upload)
        return cls(speed_download=download, speed_upload=upload)


class Transfer(DownloadStats):
    """Скорости задачи и число полученных байт."""

    size_downloaded: Count = 0


class TaskDetail(DsmModel):
    """Каталог назначения загрузки на NAS."""

    destination: str | None = None


class TaskMetadata(DsmModel):
    """Дополнительные данные задачи, запрашиваемые через additional."""

    detail: TaskDetail = Field(default_factory=TaskDetail)
    transfer: Transfer = Field(default_factory=Transfer)


class DownloadTask(DsmModel):
    """Задача Download Station и её полный размер в байтах."""

    id: str | int | None = None
    title: str | None = None
    status: str | None = None
    size: Count = 0
    additional: TaskMetadata = Field(default_factory=TaskMetadata)


class TaskResult(DsmModel):
    """Результат действия над одной задачей в пакетном ответе DSM."""

    id: str | int
    error: int = Field(ge=0)


def ensure_tasks_succeeded(result: ApiResult) -> None:
    """Вызывает DsmBatchError при отказе одной или нескольких задач Download Station."""
    if isinstance(result, dict) and "error" not in result:
        return
    items = result if isinstance(result, list) else [result]
    errors = [code for item in items if (code := TaskResult.read(item).error)]
    if errors:
        raise DsmBatchError(errors[0], len(errors))
