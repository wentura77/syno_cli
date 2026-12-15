"""Клиент управления файловой системой на томах хранилища через File Station API."""

import asyncio
import io
import json
import math
from collections.abc import AsyncGenerator
from pathlib import Path, PurePosixPath
from typing import IO, Callable, Optional

import httpx

from syno_cli.client.base import BaseSynoClient
from syno_cli.constants import (
    DSM_ERR_UNKNOWN,
    UPLOAD_POOL_TIMEOUT_SEC,
    UPLOAD_WRITE_TIMEOUT_SEC,
)
from syno_cli.exceptions import ConfigurationError, CopyTimeoutError, DsmApiError
from syno_cli.models.base import ApiData
from syno_cli.models.deletion import deletion_path
from syno_cli.models.file_paths import local_name, rename_target, sharing_id, transfer_paths
from syno_cli.models.file_paths import remote_path as checked_path
from syno_cli.models.files import (
    CopyStatus,
    CopyTask,
    DirectoryEntry,
    DirectoryPage,
    FileEntry,
    LinkInfo,
    SharingResult,
)
from syno_cli.models.integrity import FileIntegrity

_PAGE_SIZE = 200
_COPY_API = "SYNO.FileStation.CopyMove"
_SHARING_API = "SYNO.FileStation.Sharing"
_LIST_API = "SYNO.FileStation.List"


class _ProgressFileReader(io.BufferedReader):
    """Потоковый ридер с методом .read() для httpx и вызовом прогресс-коллбэка."""

    def __init__(self, raw: io.RawIOBase, callback: Optional[Callable[[int], None]] = None) -> None:
        """Инициализирует потоковый ридер с обратным вызовом прогресса.

        Args:
            raw: Базовый бинарный поток файла.
            callback: Функция, принимающая количество прочитанных байт.
        """
        super().__init__(raw)
        self._callback = callback

    def read(self, size: Optional[int] = -1) -> bytes:
        """Читает блок байт из файла и уведомляет прогресс-коллбэк.

        Args:
            size: Размер читаемого блока.

        Returns:
            bytes: Прочитанные байты.
        """
        chunk = super().read(size)
        if chunk and self._callback:
            self._callback(len(chunk))
        return chunk


def _open_upload(
    path: Path, content: bytes | None, callback: Callable[[int], None] | None
) -> IO[bytes]:
    if content is not None:
        return io.BytesIO(content)
    if callback:
        return _ProgressFileReader(io.FileIO(path, "rb"), callback)
    return path.open("rb")


def _normalize_remote_path(path: str) -> str:
    """Нормализует путь в файловой системе Synology File Station.

    Args:
        path: Исходный путь.

    Returns:
        str: Нормализованный путь с ведущим слэшем.
    """
    clean = path.strip()
    if not clean.startswith("/"):
        clean = f"/{clean}"
    if clean != "/":
        clean = clean.rstrip("/")
    return clean


class SynoFileStationClient:
    """Клиент для работы с семейством интерфейсов `SYNO.FileStation.*`."""

    def __init__(self, base: BaseSynoClient) -> None:
        """Инициализирует клиент File Station.

        Args:
            base: Экземпляр базового клиента DSM.
        """
        self.base = base

    async def list_shares(self) -> list[ApiData]:
        """Возвращает список корневых папок общего доступа (Shared Folders).

        Returns:
            list[ApiData]: Список общих папок с их путями, размерами и временем.
        """
        return [item.as_data() for item in await self.shares()]

    async def shares(self) -> list[FileEntry]:
        """Возвращает общие папки. При отказе или неверном ответе вызывает DsmApiError."""
        data = await self.base.request(
            "SYNO.FileStation.List",
            "list_share",
            version=2,
            params={"additional": ["real_path", "size", "time"]},
        )
        return FileEntry.read_many(data.get("shares", []))

    async def list_dir(self, folder_path: str) -> list[ApiData]:
        """Возвращает список файлов и подпапок в указанной директории.

        Args:
            folder_path: Путь в File Station (например, `/docker` или `/video`).

        Returns:
            list[ApiData]: Список объектов файлов и директорий с метаданными.
        """
        return [item.as_data() for item in await self.entries(folder_path)]

    async def entries(self, folder_path: str) -> list[FileEntry]:
        """Возвращает содержимое каталога folder_path. При отказе или неверном ответе вызывает DsmApiError."""
        clean_path = folder_path.strip()
        if not clean_path or clean_path == "/":
            return await self.shares()

        data = await self.base.request(
            "SYNO.FileStation.List",
            "list",
            version=2,
            params={
                "folder_path": _normalize_remote_path(clean_path),
                "additional": ["real_path", "size", "time", "perm"],
            },
        )
        return FileEntry.read_many(data.get("files", []))

    async def iter_entries(self, folder_path: str) -> AsyncGenerator[DirectoryEntry, None]:
        """Читает каталог страницами. Неверный ответ или сбой пагинации вызывает DsmApiError."""
        folder = checked_path(folder_path)
        offset = 0
        while True:
            data = await self.base.request(
                _LIST_API,
                "list",
                version=2,
                params={
                    "folder_path": folder,
                    "additional": ["size"],
                    "offset": offset,
                    "limit": _PAGE_SIZE,
                    "sort_by": "name",
                    "sort_direction": "asc",
                },
            )
            page = DirectoryPage.read(data)
            if page.offset not in (None, offset) or len(page.files) > _PAGE_SIZE:
                raise DsmApiError(DSM_ERR_UNKNOWN, _LIST_API, "Неверное смещение страницы")
            for item in page.files:
                yield item
            offset += len(page.files)
            if page.total is None:
                if len(page.files) == _PAGE_SIZE:
                    raise DsmApiError(DSM_ERR_UNKNOWN, _LIST_API, "Неизвестен конец списка")
                return
            if offset >= page.total:
                return
            if not page.files:
                raise DsmApiError(DSM_ERR_UNKNOWN, _LIST_API, "Неполный список файлов")

    async def rename(self, path: str, new_name: str) -> ApiData:
        """Переименовывает объект на месте. Ошибки пути вызывают ConfigurationError, DSM — DsmApiError."""
        source, name = rename_target(path, new_name)
        return await self.base.request(
            "SYNO.FileStation.Rename",
            "rename",
            version=2,
            params={"path": [source], "name": [name]},
            http_method="POST",
        )

    async def mkdir(self, folder_path: str, name: str) -> ApiData:
        """Создает новую папку внутри указанного каталога.

        Args:
            folder_path: Родительский путь в File Station.
            name: Имя новой директории.

        Returns:
            ApiData: Данные о созданной папке.
        """
        clean_parent = _normalize_remote_path(folder_path)
        return await self.base.request(
            "SYNO.FileStation.CreateFolder",
            "create",
            version=2,
            params={"folder_path": [clean_parent], "name": [name]},
            http_method="POST",
        )

    async def upload_file(
        self,
        local_path: Path,
        dest_folder_path: str,
        overwrite: bool = True,
        content_stream: Optional[bytes] = None,
        progress_callback: Optional[Callable[[int], None]] = None,
    ) -> ApiData:
        """Загружает локальный файл в целевую директорию на Synology NAS.

        Args:
            local_path: Путь к локальному файлу на компьютере.
            dest_folder_path: Целевой каталог в File Station.
            overwrite: Перезаписывать ли существующий файл.
            content_stream: Опциональные байты файла в памяти (для тестирования).
            progress_callback: Функция обратного вызова для передачи прогресса по байтам.

        Returns:
            ApiData: Ответ сервера о завершении загрузки.
        """
        await self.base.ensure_authenticated()
        clean_dest = _normalize_remote_path(dest_folder_path)
        _, max_ver = self.base.resolve_endpoint("SYNO.FileStation.Upload", 2)
        use_ver = min(max_ver, 3) if "SYNO.FileStation.Upload" in self.base.api_map else 2

        upload_timeout = httpx.Timeout(
            connect=self.base.network.connect_timeout,
            read=self.base.network.read_timeout,
            write=UPLOAD_WRITE_TIMEOUT_SEC,
            pool=UPLOAD_POOL_TIMEOUT_SEC,
        )

        form_params = {
            "path": clean_dest,
            "create_parents": "true",
            "overwrite": "true" if overwrite else "false",
        }

        with _open_upload(local_path, content_stream, progress_callback) as file_obj:
            return await self.base.request(
                "SYNO.FileStation.Upload",
                "upload",
                version=use_ver,
                params=form_params,
                http_method="POST",
                files={"file": (local_path.name, file_obj, "application/octet-stream")},
                timeout=upload_timeout,
            )

    async def download_file(
        self,
        remote_path: str,
        local_dest_path: Path,
        progress_callback: Optional[Callable[[int, int], None]] = None,
        *,
        integrity: FileIntegrity = FileIntegrity(),
    ) -> Path:
        """Скачивает файл с сетевого хранилища Synology NAS на локальный компьютер.

        Args:
            remote_path: Полный путь к файлу в File Station.
            local_dest_path: Локальный путь к файлу или папке назначения.
            integrity: Проверки размера и SHA-256 перед заменой файла.
            progress_callback: Коллбэк прогресса `(downloaded_bytes, total_bytes)`.

        Returns:
            Path: Путь к сохраненному локальному файлу.

        Raises:
            ConfigurationError: Неоднозначный путь или небезопасное имя назначения.
            OSError: Ошибка записи или конфликт с изменениями на диске.
        """
        clean_remote = checked_path(remote_path)
        dest = local_dest_path.expanduser()
        if dest.is_symlink():
            raise ConfigurationError("Путь назначения не должен быть символической ссылкой.")
        if dest.is_dir():
            target_file = dest / local_name(PurePosixPath(clean_remote).name)
        else:
            target_file = dest

        await self.base.ensure_authenticated()
        _, ver = self.base.resolve_endpoint("SYNO.FileStation.Download", 2)
        target_file.parent.mkdir(parents=True, exist_ok=True)
        dl_params = {
            "path": json.dumps([clean_remote]) if ver >= 2 else clean_remote,
            "mode": '"download"' if ver >= 2 else "download",
        }
        return await self.base.stream_download(
            api_name="SYNO.FileStation.Download",
            method="download",
            params=dl_params,
            target_file=target_file,
            default_version=2,
            progress_callback=progress_callback,
            integrity=integrity,
        )

    async def delete_path(self, path: str) -> ApiData:
        """Удаляет указанный файл или директорию на хранилище Synology.

        Args:
            path: Путь внутри общей папки File Station.

        Returns:
            ApiData: Ответ сервера.

        Raises:
            ConfigurationError: Путь неоднозначен или указывает на корневой каталог.
        """
        return await self.base.request(
            "SYNO.FileStation.Delete",
            "delete",
            version=2,
            params={"path": [deletion_path(path)]},
            http_method="POST",
        )

    async def copy_or_move(
        self,
        src_path: str,
        dest_folder_path: str,
        remove_src: bool = False,
        *,
        overwrite: bool = True,
    ) -> ApiData:
        """Запускает операцию копирования или перемещения файла/директории.

        Args:
            src_path: Исходный путь к файлу или папке.
            dest_folder_path: Целевая папка назначения.
            overwrite: Разрешить перезапись. По умолчанию сохраняется поведение SDK.
            remove_src: Если `True` — выполняет перемещение (`mv`), иначе копирование (`cp`).

        Returns:
            ApiData: Идентификатор задачи копирования/перемещения.
        """
        task = await self.start_copy_move(
            src_path, dest_folder_path, remove_src=remove_src, overwrite=overwrite
        )
        return task.as_data()

    async def start_copy_move(
        self,
        src_path: str,
        dest_folder_path: str,
        *,
        remove_src: bool = False,
        overwrite: bool = False,
    ) -> CopyTask:
        """Запускает CopyMove и возвращает проверенный ID задачи.

        Args:
            src_path: Файл или каталог на NAS.
            dest_folder_path: Целевая папка на том же NAS.
            remove_src: Переместить объект.
            overwrite: Разрешить перезапись файлов.

        Raises:
            ConfigurationError: Защищённый или неоднозначный путь.
            DsmApiError: Отказ DSM или некорректный ID.
        """
        source, destination = transfer_paths(src_path, dest_folder_path, is_move=remove_src)
        data = await self.base.request(
            _COPY_API,
            "start",
            version=3,
            params={
                "path": [source],
                "dest_folder_path": destination,
                "overwrite": overwrite,
                "remove_src": remove_src,
            },
            http_method="POST",
        )

        return CopyTask.read(data)

    async def create_sharing_link(
        self,
        path: str,
        password: Optional[str] = None,
        date_expired: Optional[str] = None,
    ) -> ApiData:
        """Создает публичную ссылку для скачивания файла или папки.

        Args:
            path: Путь к файлу или директории в File Station.
            password: Пароль для защиты ссылки (опционально).
            date_expired: Дата истечения срока в формате `YYYY-MM-DD`.

        Returns:
            ApiData: Сгенерированная ссылка в списке `links`.
        """
        params: ApiData = {"path": [_normalize_remote_path(path)]}
        if password:
            params["password"] = password
        if date_expired:
            params["date_expired"] = date_expired
        data = await self.base.request(
            _SHARING_API,
            "create",
            version=3,
            params=params,
            http_method="POST",
        )

        return SharingResult.read(data).as_data()

    async def sharing_links(self, offset: int = 0, limit: int = _PAGE_SIZE) -> list[LinkInfo]:
        """Возвращает страницу ссылок от offset. Ошибки диапазона или ответа вызывают ConfigurationError или DsmApiError."""
        if offset < 0 or limit < 1:
            raise ConfigurationError("Проверьте смещение и размер страницы ссылок.")
        data = await self.base.request(
            _SHARING_API, "list", version=3, params={"offset": offset, "limit": limit}
        )
        return LinkInfo.read_many(data.get("links"))

    async def revoke_link(self, link_id: str) -> ApiData:
        """Отзывает ссылку по одному ID. Ошибка ID вызывает ConfigurationError, отказ DSM — DsmApiError."""
        return await self.base.request(
            _SHARING_API,
            "delete",
            version=3,
            params={"id": sharing_id(link_id)},
            http_method="POST",
        )

    async def get_copy_move_status(self, taskid: str) -> ApiData:
        """Запрашивает статус выполнения асинхронной задачи копирования или перемещения.

        Args:
            taskid: Идентификатор задачи, полученный при вызове `copy_or_move`.

        Returns:
            ApiData: Словарь с состоянием задачи (finished, progress, processed_size и др.).
        """
        return (await self.copy_status(taskid)).as_data()

    async def copy_status(self, taskid: str) -> CopyStatus:
        """Возвращает состояние задачи по ID или вызывает DsmApiError при неверном ответе."""
        data = await self.base.request(
            _COPY_API,
            "status",
            version=3,
            params={"taskid": json.dumps(CopyTask(taskid=taskid).taskid)},
            http_method="GET",
        )

        status = CopyStatus.read(data)
        if status.taskid is not None and status.taskid != taskid:
            raise DsmApiError(DSM_ERR_UNKNOWN, _COPY_API, "Получен статус другой задачи")
        if status.error or status.errors:
            raise DsmApiError(status.error or status.errors[0].code, _COPY_API)
        if not status.is_successful:
            raise DsmApiError(DSM_ERR_UNKNOWN, _COPY_API)
        return status

    async def wait_copy_move(
        self,
        taskid: str,
        poll_interval: float = 0.5,
        timeout: float = 60.0,
    ) -> ApiData:
        """Ожидает завершения асинхронной задачи копирования или перемещения.

        Args:
            taskid: Идентификатор задачи.
            poll_interval: Интервал опроса статуса в секундах.
            timeout: Максимальное время ожидания завершения задачи в секундах.

        Returns:
            ApiData: Финальное состояние задачи.

        Raises:
            TimeoutError: Если операция не завершилась за отведенное время.
            DsmApiError: Если статус задачи сообщает об ошибке выполнения.
        """
        if not all(math.isfinite(value) and value > 0 for value in (poll_interval, timeout)):
            raise ConfigurationError("Интервал и время ожидания должны быть положительными.")
        task = CopyTask(taskid=taskid)
        try:
            async with asyncio.timeout(timeout):
                while True:
                    status = await self.copy_status(task.taskid)
                    if status.finished:
                        return status.as_data()
                    await asyncio.sleep(poll_interval)
        except TimeoutError:
            raise CopyTimeoutError(task.taskid) from None
