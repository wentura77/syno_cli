"""Потоковое скачивание DSM с атомарной заменой файла назначения."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import IO

import httpx

from syno_cli.client.protocol import ApiCall, Parameters, stream_error
from syno_cli.client.transport import serialize
from syno_cli.constants import DOWNLOAD_CHUNK_SIZE
from syno_cli.exceptions import DsmApiError

ProgressCallback = Callable[[int, int], None]


@contextmanager
def _destination(target: Path) -> Iterator[IO[bytes]]:
    # Временный файл на том же томе позволяет заменить цель после закрытия файла на Windows.
    stream = NamedTemporaryFile(dir=target.parent, suffix=".part", delete=False)
    temporary = Path(stream.name)
    try:
        with stream:
            yield stream
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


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
    response: httpx.Response, destination: IO[bytes], progress: ProgressCallback | None, api: str
) -> None:
    content_type = response.headers.get("content-type", "").partition(";")[0].strip().lower()
    is_text = content_type in {"application/json", "text/plain"}
    total = _expected_size(response)
    downloaded = 0
    async for chunk in response.aiter_bytes(chunk_size=DOWNLOAD_CHUNK_SIZE):
        destination.write(chunk)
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


async def download(
    client: httpx.AsyncClient,
    call: ApiCall,
    params: Parameters,
    target: Path,
    progress: ProgressCallback | None,
) -> Path:
    """Скачивает файл блоками и возвращает путь после успешной записи.

    Args:
        client: Клиент HTTPX с таймаутами DSM.
        call: Маршрут скачивания и сессия.
        params: Параметры File Station.
        target: Итоговый путь на локальном диске.
        progress: Обработчик числа записанных байт и полного размера.

    Raises:
        DsmApiError: Вместо файла получен отказ DSM.
        httpx.HTTPError: Ошибка HTTP или транспорта.
        OSError: Невозможно записать или заменить файл.
    """
    query = {**call.routing, **serialize(params)}
    async with client.stream("GET", call.path, params=query, headers=call.headers) as response:
        response.raise_for_status()
        with _destination(target) as stream:
            await _write(response, stream, progress, call.api)
    return target
