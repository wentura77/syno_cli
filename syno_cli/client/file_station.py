"""Клиент управления файловой системой на томах хранилища через File Station API."""

import io
import json
from pathlib import Path
from typing import IO, Callable, Optional

import httpx

from syno_cli.client.base import BaseSynoClient
from syno_cli.constants import (
    DEFAULT_CONNECT_TIMEOUT_SEC,
    DEFAULT_TIMEOUT_SEC,
    UPLOAD_POOL_TIMEOUT_SEC,
    UPLOAD_WRITE_TIMEOUT_SEC,
)
from syno_cli.models.base import ApiData
from syno_cli.models.deletion import deletion_path
from syno_cli.models.files import CopyStatus, FileEntry, SharingResult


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
            connect=DEFAULT_CONNECT_TIMEOUT_SEC,
            read=DEFAULT_TIMEOUT_SEC,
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
    ) -> Path:
        """Скачивает файл с сетевого хранилища Synology NAS на локальный компьютер.

        Args:
            remote_path: Полный путь к файлу в File Station.
            local_dest_path: Локальный путь к файлу или папке назначения.
            progress_callback: Коллбэк прогресса `(downloaded_bytes, total_bytes)`.

        Returns:
            Path: Путь к сохраненному локальному файлу.
        """
        await self.base.ensure_authenticated()
        clean_remote = _normalize_remote_path(remote_path)
        _, ver = self.base.resolve_endpoint("SYNO.FileStation.Download", 2)

        dest = local_dest_path.expanduser()
        if dest.is_dir():
            target_file = dest / Path(clean_remote).name
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
            target_file = dest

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
        self, src_path: str, dest_folder_path: str, remove_src: bool = False
    ) -> ApiData:
        """Запускает операцию копирования или перемещения файла/директории.

        Args:
            src_path: Исходный путь к файлу или папке.
            dest_folder_path: Целевая папка назначения.
            remove_src: Если `True` — выполняет перемещение (`mv`), иначе копирование (`cp`).

        Returns:
            ApiData: Идентификатор задачи копирования/перемещения.
        """
        return await self.base.request(
            "SYNO.FileStation.CopyMove",
            "start",
            version=3,
            params={
                "path": [_normalize_remote_path(src_path)],
                "dest_folder_path": _normalize_remote_path(dest_folder_path),
                "overwrite": True,
                "remove_src": remove_src,
            },
            http_method="POST",
        )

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
            "SYNO.FileStation.Sharing",
            "create",
            version=3,
            params=params,
            http_method="POST",
        )

        return SharingResult.read(data).as_data()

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
            "SYNO.FileStation.CopyMove",
            "status",
            version=3,
            params={"taskid": f'"{taskid}"'},
            http_method="GET",
        )

        return CopyStatus.read(data)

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
        import asyncio
        import time

        start_time = time.monotonic()
        while True:
            status = await self.copy_status(taskid)
            if status.finished:
                return status.as_data()
            if time.monotonic() - start_time > timeout:
                raise TimeoutError(f"Превышен таймаут ожидания задачи CopyMove {taskid}")
            await asyncio.sleep(poll_interval)
