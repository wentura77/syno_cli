"""Выполнение согласованной операции удаления на выбранном NAS."""

from typing import assert_never

from syno_cli.facade import SynoDSM
from syno_cli.models.base import ApiResult
from syno_cli.models.deletion import DeleteOperation, Deletion
from syno_cli.models.downloads import ensure_tasks_succeeded


async def execute_deletion(nas: SynoDSM, deletion: Deletion) -> ApiResult:
    """Выполняет удаление через переданный клиент и возвращает ответ DSM.

    Args:
        nas: Открытый клиент выбранного NAS.
        deletion: Проверенная цель и параметры операции.

    Raises:
        DsmApiError: DSM отклонил операцию целиком или для части задач.
        httpx.HTTPError: Ошибка HTTP или транспорта.
    """
    match deletion.operation:
        case DeleteOperation.FILE:
            return await nas.files.delete_path(deletion.target)
        case DeleteOperation.CONTAINER:
            return await nas.docker.delete_container(deletion.target, force=deletion.is_forced)
        case DeleteOperation.TASK:
            result = await nas.downloads.delete_task(
                deletion.target, force_complete=deletion.is_forced
            )
            ensure_tasks_succeeded(result)
            return result
    assert_never(deletion.operation)
