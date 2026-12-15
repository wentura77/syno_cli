"""Модульные тесты потоковой загрузки и скачивания в File Station."""

from pathlib import Path

import httpx
import pytest

from syno_cli.client.base import BaseSynoClient
from syno_cli.client.file_station import SynoFileStationClient
from syno_cli.exceptions import ConfigurationError, DsmApiError
from tests.dsm import mock_settings, request_params


@pytest.mark.asyncio
async def test_upload_file_streaming_callback(tmp_path: Path) -> None:
    """Проверяет потоковую отправку файла и срабатывание progress_callback."""
    test_file = tmp_path / "test_payload.bin"
    chunk_data = b"0" * 1024 * 64  # 64 KB
    test_file.write_bytes(chunk_data * 4)  # 256 KB

    bytes_read = 0

    def on_progress(chunk_size: int) -> None:
        nonlocal bytes_read
        bytes_read += chunk_size

    def handler(request: httpx.Request) -> httpx.Response:
        api = request_params(request).get("api")
        method = request_params(request).get("method")
        if api == "SYNO.API.Auth" and method == "login":
            return httpx.Response(200, json={"success": True, "data": {"sid": "stream_sid"}})
        if api == "SYNO.FileStation.Upload" and method == "upload":
            return httpx.Response(200, json={"success": True, "data": {"file": "uploaded"}})
        return httpx.Response(404)

    cfg = mock_settings(tmp_path / ".session.json")
    base = BaseSynoClient(config=cfg, transport=httpx.MockTransport(handler))
    fs = SynoFileStationClient(base)

    try:
        res = await fs.upload_file(
            local_path=test_file,
            dest_folder_path="/docker",
            progress_callback=on_progress,
        )
        assert res.get("file") == "uploaded"
        assert bytes_read == test_file.stat().st_size
    finally:
        await base.close()


@pytest.mark.asyncio
async def test_download_file_streams_to_directory(tmp_path: Path) -> None:
    """Проверяет скачивание бинарного потока в целевую директорию."""
    target_dir = tmp_path / "downloads"
    target_dir.mkdir()

    file_content = b"Binary stream content data payload" * 100

    def handler(request: httpx.Request) -> httpx.Response:
        api = request_params(request).get("api")
        method = request_params(request).get("method")
        if api == "SYNO.API.Auth" and method == "login":
            return httpx.Response(200, json={"success": True, "data": {"sid": "stream_sid"}})
        if api == "SYNO.FileStation.Download" and method == "download":
            return httpx.Response(
                200,
                headers={
                    "Content-Type": "application/octet-stream",
                    "Content-Length": str(len(file_content)),
                },
                content=file_content,
            )
        return httpx.Response(404)

    cfg = mock_settings(tmp_path / ".session.json")
    base = BaseSynoClient(config=cfg, transport=httpx.MockTransport(handler))
    fs = SynoFileStationClient(base)

    try:
        saved_file = await fs.download_file("/volume1/data/archive.iso", target_dir)
        assert saved_file.exists()
        assert saved_file.name == "archive.iso"
        assert saved_file.read_bytes() == file_content
    finally:
        await base.close()


@pytest.mark.asyncio
async def test_download_file_server_json_error(tmp_path: Path) -> None:
    """Проверяет, что серверная JSON-ошибка при скачивании корректно возбуждает DsmApiError."""
    target_file = tmp_path / "output.bin"

    def handler(request: httpx.Request) -> httpx.Response:
        api = request_params(request).get("api")
        if api == "SYNO.API.Auth":
            return httpx.Response(200, json={"success": True, "data": {"sid": "stream_sid"}})
        if api == "SYNO.FileStation.Download":
            return httpx.Response(
                200,
                headers={"Content-Type": "application/json; charset=UTF-8"},
                json={"success": False, "error": {"code": 408}},
            )
        return httpx.Response(404)

    cfg = mock_settings(tmp_path / ".session.json")
    base = BaseSynoClient(config=cfg, transport=httpx.MockTransport(handler))
    fs = SynoFileStationClient(base)

    try:
        with pytest.raises(DsmApiError) as exc_info:
            await fs.download_file("/volume1/data/missing.iso", target_file)
        assert exc_info.value.code == 408
        assert not target_file.exists()
    finally:
        await base.close()


@pytest.mark.parametrize(
    "remote",
    ["/docs/../a", "/docs//a", "/docs/CON.txt", "/docs/a:stream", "/docs/a.", "/docs/a\\b"],
)
async def test_unsafe_download_name_rejected_before_login(tmp_path: Path, remote: str) -> None:
    """Имя с NAS не должно задавать специальный или неоднозначный локальный путь."""

    def handler(request: httpx.Request) -> httpx.Response:
        pytest.fail("Проверка имени должна завершиться до запроса к NAS")

    async with BaseSynoClient(
        mock_settings(tmp_path / "cache"), httpx.MockTransport(handler)
    ) as base:
        with pytest.raises(ConfigurationError):
            await SynoFileStationClient(base).download_file(remote, tmp_path)


@pytest.mark.parametrize("is_directory", [True, False])
async def test_download_preserves_symlink(tmp_path: Path, is_directory: bool) -> None:
    """Отказ на ссылке сохраняет и ссылку, и содержимое исходного каталога."""
    folder = tmp_path / "real"
    folder.mkdir()
    original = folder / "data"
    original.write_bytes(b"old")
    link = tmp_path / "link"
    try:
        link.symlink_to(folder if is_directory else original, target_is_directory=is_directory)
    except OSError:
        pytest.skip("ОС запрещает создание символических ссылок")

    def handler(request: httpx.Request) -> httpx.Response:
        pytest.fail("Ссылка должна быть отклонена до скачивания")

    async with BaseSynoClient(
        mock_settings(tmp_path / "cache"), httpx.MockTransport(handler)
    ) as base:
        base.sid = "active"
        base.api_map = {"SYNO.FileStation.Download": {}}
        with pytest.raises(ConfigurationError):
            await SynoFileStationClient(base).download_file(
                "/docs/link", link if is_directory else tmp_path
            )
    assert link.is_symlink()
    assert original.read_bytes() == b"old"
    assert list(folder.iterdir()) == [original]
