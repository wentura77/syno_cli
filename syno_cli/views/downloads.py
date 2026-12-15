"""Публичные поля Download Station для таблиц, JSON и JSONL."""

from typing import Final, TypedDict

from syno_cli.models.base import ApiData, ApiResult
from syno_cli.models.downloads import DownloadStats, DownloadTask

_MASK: Final = "***"
_ID_FIELDS: Final = frozenset({"id", "task_id", "taskid"})


class DownloadReport(TypedDict):
    """Сводка без исходных ссылок, реквизитов и расширений ответа DSM."""

    tasks: list[ApiData]
    stats: ApiData


def _hide_links(record: ApiData) -> None:
    # Пока имя файла неизвестно, DSM может использовать исходную ссылку как заголовок.
    for key, value in record.items():
        if isinstance(value, dict):
            _hide_links(value)
        elif isinstance(value, str) and ("://" in value or "magnet:" in value.casefold()):
            record[key] = _MASK


def _task_row(task: DownloadTask) -> ApiData:
    row = task.model_dump(
        exclude_unset=True,
        include={
            "id": True,
            "title": True,
            "status": True,
            "size": True,
            "additional": {
                "detail": {"destination"},
                "transfer": {"size_downloaded", "speed_download", "speed_upload"},
            },
        },
    )
    _hide_links(row)
    return row


def download_report(tasks: list[ApiData], stats: ApiData) -> DownloadReport:
    """Возвращает только поля сводки CLI. Неверный ответ вызывает DsmApiError."""
    speeds = DownloadStats.read(stats)
    return DownloadReport(
        tasks=[_task_row(DownloadTask.read(row)) for row in tasks],
        stats=speeds.model_dump(exclude_unset=True, include={"speed_download", "speed_upload"}),
    )


def _action_row(data: ApiData) -> ApiData:
    row: ApiData = {}
    for key, value in data.items():
        if key in _ID_FIELDS and isinstance(value, (str, int)):
            row[key] = value
        elif key == "error" and isinstance(value, int):
            row[key] = value
        elif key in {"done", "success"} and isinstance(value, bool):
            row[key] = value
    _hide_links(row)
    return row


def download_result(result: ApiResult) -> ApiResult:
    """Сохраняет ID, коды и признаки выполнения без эха параметров одиночной или пакетной операции."""
    if isinstance(result, list):
        return [_action_row(row) for row in result]
    return _action_row(result)
