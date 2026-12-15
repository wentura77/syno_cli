"""Потоковое скачивание DSM с атомарной заменой файла назначения."""

from collections.abc import Callable
from hashlib import sha256
from pathlib import Path
from typing import IO

import httpx

from syno_cli.client.download_target import DownloadTarget
from syno_cli.client.protocol import ApiCall, Parameters, stream_error
from syno_cli.client.transport import serialize
from syno_cli.constants import DOWNLOAD_CHUNK_SIZE
from syno_cli.exceptions import DsmApiError
from syno_cli.models.integrity import FileIntegrity

ProgressCallback = Callable[[int, int], None]


def _expected_size(response: httpx.Response) -> int | None:
    # При сжатии Content-Length описывает переданные по сети, а не распакованные байты.
    if response.headers.get("content-encoding", "identity").lower() != "identity":
        return None
    raw = response.headers.get("content-length")
    if raw is None:
        return None
    if not raw.isascii() or not raw.isdecimal():
        raise httpx.RemoteProtocolError("Недопустимый Content-Length")
    return int(raw)


async def _write(
    response: httpx.Response,
    destination: IO[bytes],
    progress: ProgressCallback | None,
    api: str,
    integrity: FileIntegrity,
) -> None:
    content_type = response.headers.get("content-type", "").partition(";")[0].strip().lower()
    is_text = content_type in {"application/json", "text/plain"}
    total = _expected_size(response)
    digest = sha256() if integrity.sha256 else None
    downloaded = 0
    async for chunk in response.aiter_bytes(chunk_size=DOWNLOAD_CHUNK_SIZE):
        destination.write(chunk)
        if digest:
            digest.update(chunk)
        downloaded += len(chunk)
        if progress and (not is_text or downloaded > DOWNLOAD_CHUNK_SIZE):
            progress(downloaded, total or 0)

    if total is not None and downloaded != total:
        raise httpx.RemoteProtocolError("Размер файла не совпадает с Content-Length")

    # DSM может вернуть короткий JSON с ошибкой вместо файла даже при HTTP 200.
    if is_text and downloaded <= DOWNLOAD_CHUNK_SIZE:
        destination.seek(0)
        code = stream_error(destination.read(DOWNLOAD_CHUNK_SIZE))
        if code is not None:
            raise DsmApiError(code, api)
        if progress:
            progress(downloaded, downloaded)
    integrity.check(downloaded, digest.hexdigest() if digest else None)


async def download(
    client: httpx.AsyncClient,
    call: ApiCall,
    params: Parameters,
    target: DownloadTarget,
    progress: ProgressCallback | None,
    integrity: FileIntegrity = FileIntegrity(),
) -> Path:
    """Скачивает файл блоками и возвращает путь после успешной записи.

    Args:
        client: Клиент HTTPX с таймаутами DSM.
        call: Маршрут скачивания и сессия.
        params: Параметры File Station.
        target: Снимок пути назначения до начала передачи.
        integrity: Проверки до замены локальной копии.
        progress: Обработчик числа записанных байт и полного размера.

    Raises:
        DsmApiError: Вместо файла получен отказ DSM.
        httpx.HTTPError: Ошибка HTTP или транспорта.
        ConfigurationError: По пути назначения появился специальный файл или ссылка.
        OSError: Невозможно записать или заменить файл.
    """
    query = {**call.routing, **serialize(params)}
    async with client.stream("GET", call.path, params=query, headers=call.headers) as response:
        response.raise_for_status()
        with target.stage() as stream:
            await _write(response, stream, progress, call.api, integrity)
    return target.path
