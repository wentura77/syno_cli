"""Проверка потокового чтения, отмены и замены локального файла."""

import asyncio
import gzip
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest

from syno_cli import BaseSynoClient, DsmApiError
from syno_cli.constants import DOWNLOAD_CHUNK_SIZE
from tests.dsm import mock_settings


class _Chunks(httpx.AsyncByteStream):
    """Поток HTTPX с наблюдаемым закрытием и опциональным сбоем после первого блока."""

    def __init__(self, failure: BaseException | None = None) -> None:
        self.failure = failure
        self.is_closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        """Выдаёт полный блок и остаток или указанную ошибку."""
        yield b"x" * DOWNLOAD_CHUNK_SIZE
        if self.failure:
            raise self.failure
        yield b"y" * DOWNLOAD_CHUNK_SIZE
        yield b"end"

    async def aclose(self) -> None:
        """Фиксирует освобождение HTTP-потока."""
        self.is_closed = True


@pytest.mark.parametrize("mime", ["application/octet-stream", "text/plain", "application/json"])
async def test_large_download_streams_incrementally(tmp_path: Path, mime: str) -> None:
    """Передача большого текста и бинарных данных не требует чтения всего ответа."""
    target = tmp_path / "target"
    target.write_bytes(b"old")
    stream = _Chunks()
    progress: list[int] = []

    def report(count: int, total: int) -> None:
        assert target.read_bytes() == b"old"
        assert total == 0
        progress.append(count)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=stream, headers={"content-type": mime})

    async with BaseSynoClient(
        mock_settings(tmp_path / "cache"), httpx.MockTransport(handler)
    ) as base:
        base.api_map = {"files": {}}
        base.sid = "active"
        await base.stream_download("files", "download", {}, target, progress_callback=report)
    expected = b"x" * DOWNLOAD_CHUNK_SIZE + b"y" * DOWNLOAD_CHUNK_SIZE + b"end"
    assert target.read_bytes() == expected
    assert progress[-2:] == [2 * DOWNLOAD_CHUNK_SIZE, len(expected)]
    assert not list(tmp_path.glob("*.part"))
    assert stream.is_closed


@pytest.mark.parametrize("failure", [httpx.ReadError("closed"), asyncio.CancelledError()])
async def test_interrupted_download_keeps_destination(
    tmp_path: Path, failure: BaseException
) -> None:
    """Разрыв ответа и отмена корутины оставляют предыдущий файл неизменным."""
    target = tmp_path / "target"
    target.write_bytes(b"old")
    stream = _Chunks(failure)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=stream)

    async with BaseSynoClient(
        mock_settings(tmp_path / "cache"), httpx.MockTransport(handler)
    ) as base:
        base.api_map = {"files": {}}
        base.sid = "active"
        with pytest.raises(type(failure)):
            await base.stream_download("files", "download", {}, target)
    assert target.read_bytes() == b"old"
    assert not list(tmp_path.glob("*.part"))
    assert stream.is_closed


@pytest.mark.parametrize(
    ("code", "expected"), [(408, 408), ("119", 100), (106.0, 100), (None, 100)]
)
async def test_text_error_does_not_replace_destination(
    tmp_path: Path, code: int | str | float | None, expected: int
) -> None:
    """Ответ DSM с ошибкой и HTTP 200 не перезаписывает существующий файл."""
    target = tmp_path / "target"
    target.write_bytes(b"old")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"success": False, "error": {"code": code}},
            headers={"content-type": "text/plain"},
        )

    async with BaseSynoClient(
        mock_settings(tmp_path / "cache"), httpx.MockTransport(handler)
    ) as base:
        base.api_map = {"files": {}}
        base.sid = "active"
        with pytest.raises(DsmApiError) as error:
            await base.stream_download("files", "download", {}, target)
        assert error.value.code == expected
        assert base.sid == "active"
    assert target.read_bytes() == b"old"
    assert not list(tmp_path.glob("*.part"))


@pytest.mark.parametrize("length", ["1024", "-1"])
async def test_invalid_download_length(tmp_path: Path, length: str) -> None:
    """Неверная длина или преждевременный конец ответа не приводят к замене файла."""
    target = tmp_path / "target"
    target.write_bytes(b"old")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"partial", headers={"Content-Length": length})

    async with BaseSynoClient(
        mock_settings(tmp_path / "cache"), httpx.MockTransport(handler)
    ) as base:
        base.api_map = {"files": {}}
        base.sid = "active"
        with pytest.raises(httpx.RemoteProtocolError):
            await base.stream_download("files", "download", {}, target)
    assert target.read_bytes() == b"old"
    assert not list(tmp_path.glob("*.part"))


async def test_compressed_text_download(tmp_path: Path) -> None:
    """Для сжатого текста прогресс и итоговое содержимое учитывают распакованные байты."""
    target = tmp_path / "target"
    content = b"example text"
    progress: list[tuple[int, int]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        headers = {"Content-Type": "text/plain", "Content-Encoding": "gzip"}
        return httpx.Response(200, content=gzip.compress(content), headers=headers)

    def report(count: int, total: int) -> None:
        progress.append((count, total))

    async with BaseSynoClient(
        mock_settings(tmp_path / "cache"), httpx.MockTransport(handler)
    ) as base:
        base.api_map = {"files": {}}
        base.sid = "active"
        await base.stream_download("files", "download", {}, target, progress_callback=report)
    assert progress == [(len(content), len(content))]
    assert target.read_bytes() == content


@pytest.mark.parametrize("change", ["create", "edit", "replace", "delete"])
async def test_local_changes_survive_download(tmp_path: Path, change: str) -> None:
    """Изменения другого процесса во время ответа остаются на диске после отказа публикации."""
    target = tmp_path / "target"
    if change != "create":
        target.write_bytes(b"old")

    def handler(request: httpx.Request) -> httpx.Response:
        if change == "delete":
            target.unlink()
        elif change == "replace":
            other = tmp_path / "other"
            other.write_bytes(b"new")
            other.replace(target)
        else:
            target.write_bytes(b"local")
        return httpx.Response(200, content=b"remote")

    async with BaseSynoClient(
        mock_settings(tmp_path / "cache"), httpx.MockTransport(handler)
    ) as base:
        base.api_map = {"files": {}}
        base.sid = "active"
        with pytest.raises(FileExistsError):
            await base.stream_download("files", "download", {}, target)
    if change == "delete":
        assert not target.exists()
    else:
        assert target.read_bytes() == (b"new" if change == "replace" else b"local")
    assert not list(tmp_path.glob("*.part"))
