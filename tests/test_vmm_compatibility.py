"""Контракт VMM для основного и резервного интерфейсов DSM."""

from pathlib import Path

import httpx
import pytest

from syno_cli import SynoDSM
from tests.dsm import mock_settings, request_params


@pytest.mark.parametrize("is_legacy", [False, True])
async def test_vmm_inventory(tmp_path: Path, is_legacy: bool) -> None:
    """Проверяет переход на резервные списки ВМ и образов при недоступном API."""
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        api = request_params(request)["api"]
        calls.append(api)
        if is_legacy and ".API." not in api:
            return httpx.Response(200, json={"success": False, "error": {"code": 102}})
        key = "images" if api.endswith(".Image") else "guests"
        return httpx.Response(200, json={"success": True, "data": {key: [{"id": key}]}})

    async with SynoDSM(
        settings=mock_settings(tmp_path / "cache"), transport=httpx.MockTransport(handler)
    ) as nas:
        nas.base.sid = "fixture"
        nas.base.api_map = {"SYNO.Virtualization.Guest": {"maxVersion": 1}}
        assert await nas.vmm.list_guests() == [{"id": "guests"}]
        assert await nas.vmm.list_images() == [{"id": "images"}]
    expected = ["SYNO.Virtualization.Guest", "SYNO.Virtualization.Guest.Image"]
    if is_legacy:
        expected = [name for api in expected for name in (api, api.replace(".Guest", ".API.Guest"))]
    assert calls == expected


@pytest.mark.parametrize("is_legacy", [False, True])
async def test_vmm_actions(tmp_path: Path, is_legacy: bool) -> None:
    """Проверяет метод POST, формат аргументов и результаты команд VMM."""
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        form = request_params(request)
        api = form["api"]
        if is_legacy and ".API." not in api:
            return httpx.Response(200, json={"success": False, "error": {"code": 102}})
        calls.append((api, form["method"]))
        if api.endswith(".Image"):
            assert form["image_name"] == ("install" if is_legacy else '"install"')
        else:
            assert form["guest_name"] == ("vm01" if is_legacy else '"vm01"')
        return httpx.Response(200, json={"success": True, "data": {"task": len(calls)}})

    async with SynoDSM(
        settings=mock_settings(tmp_path / "cache"), transport=httpx.MockTransport(handler)
    ) as nas:
        nas.base.sid = "fixture"
        nas.base.api_map = {"SYNO.Virtualization.Guest": {"maxVersion": 1}}
        assert await nas.vmm.guest_power_action("vm01", "shutdown") == {"task": 1}
        assert await nas.vmm.create_snapshot("vm01", "before") == {"task": 2}
        assert await nas.vmm.import_image("install", "/iso/setup.iso") == {"task": 3}
    prefix = "SYNO.Virtualization.API" if is_legacy else "SYNO.Virtualization"
    assert calls == [
        (f"{prefix}.Guest.Action", "shutdown"),
        (f"{prefix}.Snapshot", "create"),
        (f"{prefix}.Guest.Image", "create"),
    ]
