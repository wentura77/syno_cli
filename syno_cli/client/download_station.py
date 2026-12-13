"""Клиент мониторинга и управления задачами закачки в Download Station."""

import json
import re
from pathlib import Path
from typing import Optional

from syno_cli.client.base import BaseSynoClient
from syno_cli.client.protocol import Parameters
from syno_cli.constants import DSM_ERR_API_NOT_EXISTS
from syno_cli.exceptions import DsmApiError, DsmUnsupportedApiError
from syno_cli.models.base import ApiData, ApiResult
from syno_cli.models.downloads import DownloadStats, DownloadTask, TaskResult


def normalize_destination(destination: Optional[str]) -> Optional[str]:
    """Нормализует относительный путь назначения для Download Station (без ведущих слэшей).

    Args:
        destination: Сырая строка пути назначения.

    Returns:
        Optional[str]: Очищенный путь или None.
    """
    if not destination:
        return None
    normalized = destination.replace("\\", "/").strip("/ ")
    normalized = re.sub(r"/+", "/", normalized)
    return normalized or None


class SynoDownloadStationClient:
    """Клиент для взаимодействия с интерфейсами `SYNO.DownloadStation.*` и `SYNO.DownloadStation2.*`."""

    def __init__(self, base: BaseSynoClient) -> None:
        """Инициализирует клиент Download Station.

        Args:
            base: Экземпляр базового клиента DSM.
        """
        self.base = base

    def _normalize_task_ids(self, task_id: str | list[str]) -> str:
        """Приводит одиночный ID или список к строке формата DSM 'id1,id2'."""
        if isinstance(task_id, (list, tuple, set)):
            return ",".join(str(i).strip() for i in task_id if str(i).strip())
        return str(task_id).strip()

    async def list_tasks(self) -> list[ApiData]:
        """Получает список всех задач загрузки с детальной информацией о прогрессе.

        Returns:
            list[ApiData]: Список задач скачивания.

        Raises:
            DsmApiError: Если пакет Download Station не установлен.
        """
        return [task.as_data() for task in await self.tasks()]

    async def tasks(self) -> list[DownloadTask]:
        """Возвращает модели задач или вызывает DsmApiError при отказе либо неверном ответе."""
        await self.base.ensure_authenticated()

        if self.base.api_map:
            has_ds = any(k.startswith("SYNO.DownloadStation") for k in self.base.api_map)
            if not has_ds:
                raise DsmApiError(
                    code=DSM_ERR_API_NOT_EXISTS,
                    api_name="DownloadStation",
                    details="Пакет 'Download Station' не установлен или остановлен в DSM",
                )

        if (
            "SYNO.DownloadStation2.Task" in self.base.api_map
            and "SYNO.DownloadStation.Task" not in self.base.api_map
        ):
            data = await self.base.request(
                "SYNO.DownloadStation2.Task",
                "list",
                params={"additional": ["detail", "transfer"]},
            )
            return DownloadTask.read_many(data.get("task", data.get("tasks", [])))

        data = await self.base.request(
            "SYNO.DownloadStation.Task",
            "list",
            version=1,
            params={"additional": "detail,transfer"},
        )
        return DownloadTask.read_many(data.get("tasks", []))

    async def get_statistic(self) -> ApiData:
        """Возвращает агрегированную статистику скоростей Download Station.

        Returns:
            ApiData: Словарь с ключами `speed_download` и `speed_upload`.
        """
        try:
            data = await self.base.request("SYNO.DownloadStation.Statistic", "getinfo", version=1)
        except DsmUnsupportedApiError as exc:
            if exc.code != DSM_ERR_API_NOT_EXISTS:
                raise
            return DownloadStats.aggregate(await self.tasks()).as_data()
        return DownloadStats.read(data).as_data()

    async def add_task(self, uri: str, destination: Optional[str] = None) -> ApiData:
        """Добавляет новую задачу на скачивание по URL, magnet-ссылке или локальному торрент-файлу.

        Args:
            uri: Ссылка (HTTP/Magnet), путь к локальному `.torrent` или путь на томе NAS.
            destination: Целевая папка сохранения на NAS.

        Returns:
            ApiData: Ответ сервера о создании задачи.
        """
        await self.base.ensure_authenticated()
        clean_dest = normalize_destination(destination)

        local_file = Path(uri).expanduser()
        if local_file.is_file():
            return await self._add_local_file_task(local_file, clean_dest)

        if uri.startswith("/") and "SYNO.DownloadStation2.Task" in self.base.api_map:
            params_v2: ApiData = {
                "type": "file",
                "file": [uri],
                "create_list": False,
            }
            if clean_dest:
                params_v2["destination"] = clean_dest
            return await self.base.request(
                "SYNO.DownloadStation2.Task",
                "create",
                version=2,
                params=params_v2,
                http_method="POST",
            )

        params: ApiData = {"uri": uri}
        if clean_dest:
            params["destination"] = clean_dest

        return await self.base.request(
            "SYNO.DownloadStation.Task",
            "create",
            version=1,
            params=params,
            http_method="POST",
        )

    async def _add_local_file_task(
        self, file_path: Path, clean_dest: Optional[str] = None
    ) -> ApiData:
        """Загружает локальный `.torrent` или `.nzb` файл через базовый клиент.

        Args:
            file_path: Путь к локальному файлу.
            clean_dest: Нормализованный путь назначения.

        Returns:
            ApiData: Ответ сервера.
        """
        if "SYNO.DownloadStation2.Task" in self.base.api_map:
            _, ver = self.base.resolve_endpoint("SYNO.DownloadStation2.Task", 2)
            form_v2 = {
                "type": '"file"',
                "file": '["torrent"]',
                "create_list": "false",
                "destination": json.dumps(clean_dest or ""),
            }
            try:
                return await self._upload_task(
                    file_path, "SYNO.DownloadStation2.Task", ver, "torrent", form_v2
                )
            except DsmUnsupportedApiError:
                if "SYNO.DownloadStation.Task" not in self.base.api_map:
                    raise

        _, ver_v1 = self.base.resolve_endpoint("SYNO.DownloadStation.Task", 2)
        form_v1 = {"destination": clean_dest} if clean_dest else {}
        return await self._upload_task(
            file_path, "SYNO.DownloadStation.Task", min(ver_v1, 3), "file", form_v1
        )

    async def _upload_task(
        self, path: Path, api: str, version: int, field: str, form: Parameters
    ) -> ApiData:
        with path.open("rb") as stream:
            return await self.base.request(
                api,
                "create",
                version=version,
                params=form,
                http_method="POST",
                files={field: (path.name, stream, "application/x-bittorrent")},
            )

    async def _change_tasks(
        self, method: str, task_id: str | list[str], force_complete: bool | None = None
    ) -> ApiResult:
        await self.base.ensure_authenticated()
        api = "SYNO.DownloadStation2.Task"
        if api not in self.base.api_map:
            api = "SYNO.DownloadStation.Task"
        params: ApiData = {"id": self._normalize_task_ids(task_id)}
        if force_complete is not None:
            params["force_complete"] = force_complete
        result = await self.base.request_batch(api, method, params)
        if isinstance(result, list):
            return [TaskResult.read(item).as_data() for item in result]
        return TaskResult.read(result).as_data() if "error" in result else result

    async def pause_task(self, task_id: str | list[str]) -> ApiResult:
        """Приостанавливает задачи по ID. Возвращает общий ответ или результаты по ID.

        Raises:
            DsmApiError: Общий отказ DSM или неверный формат результатов.
        """
        return await self._change_tasks("pause", task_id)

    async def resume_task(self, task_id: str | list[str]) -> ApiResult:
        """Возобновляет задачи по ID. Возвращает общий ответ или результаты по ID.

        Raises:
            DsmApiError: Общий отказ DSM или неверный формат результатов.
        """
        return await self._change_tasks("resume", task_id)

    async def delete_task(
        self, task_id: str | list[str], force_complete: bool = False
    ) -> ApiResult:
        """Удаляет задачи по ID с опциональным принудительным завершением.

        Returns:
            Общий ответ или результаты по ID, включая индивидуальные ошибки.

        Raises:
            DsmApiError: Общий отказ DSM или неверный формат результатов.
        """
        return await self._change_tasks("delete", task_id, force_complete)
