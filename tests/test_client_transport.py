"""Проверки сериализации, отказов транспорта и границ повторной отправки."""

import io
from pathlib import Path

import httpx
import pytest

from syno_cli import BaseSynoClient, DsmApiError, DsmAuthError, SynoDSM
from syno_cli.client.protocol import records
from syno_cli.constants import DSM_ERR_UNKNOWN
from tests.dsm import mock_settings, request_params


@pytest.mark.parametrize("verb", ["GET", "POST"])
async def test_parameter_encoding_and_version(tmp_path: Path, verb: str) -> None:
    """Сохраняет приоритет явной версии, таймаут, JSON-параметры и служебные поля."""

    def handler(request: httpx.Request) -> httpx.Response:
        fields = request_params(request)
        assert request.url.path == "/webapi/custom.cgi"
        assert request.method == verb and request.extensions["timeout"]["read"] == 15
        assert request.headers["cookie"] == "id=active"
        assert "_sid" not in request.url.params
        assert fields.get("_sid") == ("active" if verb == "POST" else None)
        assert fields["api"] == "test" and fields["method"] == "read"
        assert fields["version"] == "2"
        assert fields["flag"] == "false" and fields["items"] == '["a", "b"]'
        assert "unused" not in fields
        return httpx.Response(200, json={"success": True, "data": {"result": 1}})

    async with BaseSynoClient(
        mock_settings(tmp_path / "sid"), httpx.MockTransport(handler)
    ) as base:
        base.api_map = {"test": {"path": "custom.cgi", "maxVersion": 7}}
        base.sid = "active"
        result = await base.request(
            "test",
            "read",
            version=2,
            http_method=verb,
            timeout=httpx.Timeout(15),
            params={
                "api": "other",
                "_sid": "other",
                "flag": False,
                "items": ["a", "b"],
                "unused": None,
            },
        )
        assert result == {"result": 1}


async def test_invalid_method_fails_before_network(tmp_path: Path) -> None:
    """Неподдерживаемый метод не превращается в запрос GET."""

    def handler(request: httpx.Request) -> httpx.Response:
        pytest.fail("Соединение не ожидалось")

    async with BaseSynoClient(
        mock_settings(tmp_path / "sid"), httpx.MockTransport(handler)
    ) as base:
        with pytest.raises(ValueError):
            await base.request("test", "create", http_method="BAD")


@pytest.mark.parametrize("code", [105, 402, None])
async def test_mutation_is_not_resent(tmp_path: Path, code: int | None) -> None:
    """Проверяет отсутствие повторного POST и резервного вызова при неопределённом результате."""
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request_params(request)["api"])
        if code is None:
            raise OSError("connection lost")
        return httpx.Response(200, json={"success": False, "error": {"code": code}})

    async with SynoDSM(
        settings=mock_settings(tmp_path / "sid"), transport=httpx.MockTransport(handler)
    ) as nas:
        nas.base.sid = "active"
        nas.base.api_map = {"SYNO.Virtualization.Snapshot": {}}
        with pytest.raises(OSError if code is None else DsmAuthError):
            await nas.vmm.create_snapshot("test")
        assert nas.base.sid == "active"
    assert calls == ["SYNO.Virtualization.Snapshot"]


@pytest.mark.parametrize("can_seek", [False, True])
async def test_multipart_reauth_requires_replayable_input(tmp_path: Path, can_seek: bool) -> None:
    """Повтор после явного отказа DSM допустим только с полным содержимым файла."""
    payload = b"multipart payload"
    uploads: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/webapi/auth.cgi":
            return httpx.Response(200, json={"success": True, "data": {"sid": "second"}})
        assert payload in request.content
        uploads.append(request.headers["cookie"])
        if len(uploads) == 1:
            return httpx.Response(200, json={"success": False, "error": {"code": 119}})
        return httpx.Response(200, json={"success": True, "data": {"uploaded": True}})

    async with BaseSynoClient(
        mock_settings(tmp_path / "sid"), httpx.MockTransport(handler)
    ) as base:
        base.sid = "first"
        base.api_map = {"test": {}}
        with _Upload(payload, can_seek) as stream:
            operation = base.request("test", "upload", http_method="POST", files={"file": stream})
            if can_seek:
                assert await operation == {"uploaded": True}
            else:
                with pytest.raises(DsmApiError):
                    await operation
    assert uploads == (["id=first", "id=second"] if can_seek else ["id=first"])


class _Upload(io.BytesIO):
    """Файловый поток с управляемой возможностью повторного чтения."""

    def __init__(self, content: bytes, can_seek: bool) -> None:
        super().__init__(content)
        self._can_seek = can_seek

    def seekable(self) -> bool:
        """Возвращает возможность перемотки тела запроса."""
        return self._can_seek


@pytest.mark.parametrize("body", [b"private-data", b'{"success":"true","data":"private-data"}'])
async def test_bad_reply_is_sanitized(tmp_path: Path, body: bytes) -> None:
    """Сырые данные некорректного ответа не раскрываются в исключении."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=body)

    async with BaseSynoClient(
        mock_settings(tmp_path / "sid"), httpx.MockTransport(handler)
    ) as base:
        base.sid = "active"
        base.api_map = {"test": {}}
        with pytest.raises(DsmApiError) as error:
            await base.request("test", "read")
        assert "private-data" not in str(error.value)


def test_invalid_record_containers() -> None:
    """Отклоняет строки и массивы примитивов вместо записей DSM."""
    with pytest.raises(DsmApiError):
        records("not a list")
    with pytest.raises(DsmApiError):
        records([1])


@pytest.mark.parametrize("code", ["119", 106.0, "107", "102", 103.0, "104", True])
async def test_invalid_dsm_code_never_replays_post(
    tmp_path: Path, code: str | float | bool
) -> None:
    """Нецелочисленный код не разрешает повторную авторизацию или запасной API."""
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        api = request_params(request)["api"]
        calls.append(api)
        if api == "SYNO.API.Auth":
            return httpx.Response(200, json={"success": True, "data": {"sid": "next"}})
        return httpx.Response(200, json={"success": False, "error": {"code": code}})

    async with SynoDSM(
        settings=mock_settings(tmp_path / "sid"), transport=httpx.MockTransport(handler)
    ) as nas:
        nas.base.sid = "active"
        nas.base.api_map = {"SYNO.Virtualization.Snapshot": {}}
        with pytest.raises(DsmApiError) as error:
            await nas.vmm.create_snapshot("test")
        assert calls == ["SYNO.Virtualization.Snapshot"]
        assert error.value.code == DSM_ERR_UNKNOWN
        assert nas.base.sid == "active"
