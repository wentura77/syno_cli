"""Жизненный цикл и параллельное использование сессий базового клиента."""

import asyncio
from collections import Counter
from pathlib import Path
from unittest.mock import create_autospec

import httpx
import pytest

from syno_cli import BaseSynoClient, DsmApiError, SynoDSM
from syno_cli.session_storage import BaseSessionStorage
from tests.dsm import mock_settings, request_params


async def test_concurrent_requests_share_login_and_refresh(tmp_path: Path) -> None:
    """Два запроса с отклонённым SID проходят только один общий повторный вход."""
    counts: Counter[str] = Counter()
    both_sent = asyncio.Barrier(2)

    async def handler(request: httpx.Request) -> httpx.Response:
        api = request_params(request)["api"]
        counts[api] += 1
        await asyncio.sleep(0)
        if api == "SYNO.API.Info":
            return httpx.Response(200, json={"success": True, "data": {}})
        if api == "SYNO.API.Auth":
            return httpx.Response(
                200, json={"success": True, "data": {"sid": f"sid-{counts[api]}"}}
            )
        if request.headers["cookie"] == "id=sid-1":
            await both_sent.wait()
            return httpx.Response(200, json={"success": False, "error": {"code": 119}})
        assert request.headers["cookie"] == "id=sid-2"
        return httpx.Response(200, json={"success": True, "data": {"ok": True}})

    async with BaseSynoClient(
        mock_settings(tmp_path / "sid"), httpx.MockTransport(handler)
    ) as base:
        async with asyncio.timeout(5):
            replies = await asyncio.gather(
                base.request("test", "read"), base.request("test", "read")
            )
        assert list(replies) == [{"ok": True}, {"ok": True}]
        assert counts == {"SYNO.API.Info": 1, "SYNO.API.Auth": 2, "test": 4}
        assert base.sid == "sid-2"
    assert base.client.is_closed


@pytest.mark.parametrize("can_retry", [False, True])
async def test_refresh_limit(tmp_path: Path, can_retry: bool) -> None:
    """Повторный отказ не запускает бесконечный цикл и очищает устаревший SID."""
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        method = request_params(request)["method"]
        calls.append(method)
        if method == "login":
            return httpx.Response(200, json={"success": True, "data": {"sid": "fresh"}})
        return httpx.Response(200, json={"success": False, "error": {"code": 106}})

    async with BaseSynoClient(
        mock_settings(tmp_path / "sid"), httpx.MockTransport(handler)
    ) as base:
        base.api_map = {"test": {}}
        base.sid = "expired"
        with pytest.raises(DsmApiError) as error:
            await base.request("test", "list", retry_auth=can_retry)
        assert error.value.code == 106
        assert calls == (["list", "login", "list"] if can_retry else ["list"])
        assert base.sid is None


async def test_injected_storage_and_logout_failure(tmp_path: Path) -> None:
    """Сбой выхода не оставляет SID или cookie в памяти и внедрённом хранилище."""
    storage = create_autospec(BaseSessionStorage, instance=True)
    storage.load.return_value = {}
    settings = mock_settings(tmp_path / "unused")

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/webapi/current.cgi"
        assert request_params(request)["version"] == "7"
        if request_params(request)["method"] == "logout":
            return httpx.Response(503)
        return httpx.Response(
            200,
            json={"success": True, "data": {"sid": "active"}},
            headers={"Set-Cookie": "id=active"},
        )

    async with SynoDSM(
        settings=settings, storage=storage, transport=httpx.MockTransport(handler)
    ) as nas:
        nas.base.api_map = {"SYNO.API.Auth": {"path": "/current.cgi", "maxVersion": 7}}
        await nas.base.login()
        storage.save.assert_called_once()
        assert nas.base.client.cookies["id"] == "active"
        with pytest.raises(httpx.HTTPStatusError):
            await nas.base.logout()
        assert not nas.base.client.cookies and nas.base.sid is None
        await nas.base.logout()
        storage.clear.assert_called_once()
        assert nas.base.storage is storage
        assert not settings.session_file.exists()


async def test_storage_errors_do_not_leak_secrets(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """При отказе кэша клиент работает в памяти и скрывает детали исключения."""
    storage = create_autospec(BaseSessionStorage, instance=True)
    storage.load.side_effect = OSError("private-data")
    storage.save.side_effect = OSError("private-data")
    storage.clear.side_effect = OSError("private-data")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"success": True, "data": {"sid": "active"}})

    async with BaseSynoClient(
        mock_settings(tmp_path / "sid"), httpx.MockTransport(handler), storage=storage
    ) as base:
        base.api_map = {"test": {}}
        assert await base.login() == "active"
        base.clear_session()
        assert base.sid is None
    assert "private-data" not in caplog.text
    assert "кэш" in caplog.text


@pytest.mark.parametrize("path", ["../outside.cgi", "https://other.invalid", "auth.cgi?x=value"])
async def test_reject_invalid_credential_route(tmp_path: Path, path: str) -> None:
    """Отклоняет неподходящие пути из карты до отправки пароля."""
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        data = {"SYNO.API.Auth": {"path": path}}
        return httpx.Response(200, json={"success": True, "data": data})

    async with BaseSynoClient(
        mock_settings(tmp_path / "sid"), httpx.MockTransport(handler)
    ) as base:
        with pytest.raises(DsmApiError):
            await base.login()
    assert calls == ["/webapi/query.cgi"]


async def test_late_rejection_does_not_clear_new_session(tmp_path: Path) -> None:
    """Запоздавший отказ старой сессии сохраняет новый SID и его хранилище."""
    storage = create_autospec(BaseSessionStorage, instance=True)

    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["cookie"] == "id=previous"
        base.sid = "current"
        return httpx.Response(200, json={"success": False, "error": {"code": 119}})

    async with BaseSynoClient(
        mock_settings(tmp_path / "sid"), httpx.MockTransport(handler)
    ) as base:
        base.storage = storage
        base.api_map = {"test": {}}
        base.sid = "previous"
        with pytest.raises(DsmApiError):
            await base.request("test", "list", retry_auth=False)
        assert base.sid == "current"
        storage.clear.assert_not_called()


async def test_unrelated_file_survives_login_and_logout(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Ошибочный путь кэша оставляет вход и выход рабочими без изменения чужого файла."""
    path = tmp_path / "document"
    original = b"private-document"
    path.write_bytes(original)

    def handler(request: httpx.Request) -> httpx.Response:
        data = {"sid": "active"} if request_params(request)["method"] == "login" else {}
        return httpx.Response(200, json={"success": True, "data": data})

    async with BaseSynoClient(mock_settings(path), httpx.MockTransport(handler)) as base:
        await base.login()
        assert base.sid == "active" and path.read_bytes() == original
        await base.logout()
        assert base.sid is None and path.read_bytes() == original
    assert original.decode() not in caplog.text
