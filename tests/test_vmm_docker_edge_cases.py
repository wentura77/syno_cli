"""Тестирование пограничных сценариев и отказоустойчивости подсистем VMM и Docker."""

import json
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest
from typer.testing import CliRunner

from syno_cli.client.base import BaseSynoClient
from syno_cli.client.docker import (
    SynoDockerClient,
    _parse_env_variables,
    _parse_port_bindings,
    _parse_volume_bindings,
)
from syno_cli.client.vmm import SynoVmmClient
from syno_cli.commands.main import app
from syno_cli.constants import BYTES_IN_KB
from tests.dsm import mock_settings

runner = CliRunner()


# ---------------------------------------------------------------------------
# 1. Юнит-тесты парсинга параметров Docker
# ---------------------------------------------------------------------------


def test_docker_parse_port_bindings() -> None:
    """Проверяет парсинг валидных и игнорирование некорректных портов."""
    raw_ports = [
        "8080:80",
        "invalid_port",
        "443:443",
        "too:many:parts:80",
        "",
    ]
    bindings = _parse_port_bindings(raw_ports)
    assert len(bindings) == 2
    assert bindings[0] == {"host_port": 8080, "container_port": 80, "protocol": "tcp"}
    assert bindings[1] == {"host_port": 443, "container_port": 443, "protocol": "tcp"}


def test_docker_parse_volume_bindings() -> None:
    """Проверяет маппинг томов и отсеивание некорректных строк."""
    raw_volumes = [
        "/volume1/docker/app:/data",
        "/invalid/no/target",
        "/etc/localtime:/etc/localtime",
        "too:many:colons:/path",
    ]
    binds = _parse_volume_bindings(raw_volumes)
    assert len(binds) == 2
    assert binds[0] == {
        "host_volume_file": "/volume1/docker/app",
        "mount_point": "/data",
        "type": "bind",
    }
    assert binds[1] == {
        "host_volume_file": "/etc/localtime",
        "mount_point": "/etc/localtime",
        "type": "bind",
    }


def test_docker_parse_env_variables() -> None:
    """Проверяет парсинг переменных окружения со сложными значениями и без знака равенства."""
    raw_envs = [
        "TZ=Europe/Berlin",
        "EMPTY_VAL=",
        "NO_EQUALS_KEY",
        "CONN_STR=postgresql://user:pass@localhost:5432/db?ssl=true",
    ]
    parsed = _parse_env_variables(raw_envs)
    assert len(parsed) == 4
    assert parsed[0] == {"key": "TZ", "value": "Europe/Berlin"}
    assert parsed[1] == {"key": "EMPTY_VAL", "value": ""}
    assert parsed[2] == {"key": "NO_EQUALS_KEY", "value": ""}
    assert parsed[3] == {
        "key": "CONN_STR",
        "value": "postgresql://user:pass@localhost:5432/db?ssl=true",
    }


# ---------------------------------------------------------------------------
# 2. VMM: Валидация формируемых структур vdisks и vnics
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_vmm_create_guest_structures_validation(tmp_path: Path) -> None:
    """Проверяет формирование параметров дисков и сети (MAC, сеть, веса)."""
    captured_params: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal captured_params

        # Извлекаем параметры как из URL query, так и из тела POST
        params = dict(request.url.params)
        if request.method == "POST" and request.content:
            post_data = {k: v[0] for k, v in parse_qs(request.content.decode("utf-8")).items()}
            params.update(post_data)

        api = params.get("api", "")
        method = params.get("method", "")

        if api == "SYNO.API.Auth" and method == "login":
            return httpx.Response(200, json={"success": True, "data": {"sid": "vmm_sid"}})

        # Ответы автообнаружения кластера
        if api == "SYNO.Virtualization.Host":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": {"hosts": [{"host_id": "h1", "host_name": "Host-01"}]},
                },
            )
        if api == "SYNO.Virtualization.Repo":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": {"repos": [{"repo_id": "r1", "repo_name": "Storage-Pool-1"}]},
                },
            )
        if api == "SYNO.Virtualization.Network":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": {
                        "networks": [
                            {"network_id": "net-default-uuid", "network_name": "Default Network"}
                        ]
                    },
                },
            )

        if api == "SYNO.Virtualization.Guest" and method == "create":
            captured_params = params
            return httpx.Response(200, json={"success": True, "data": {"guest_id": "g-101"}})

        return httpx.Response(404)

    cfg = mock_settings(tmp_path / ".session.json")
    base = BaseSynoClient(config=cfg, transport=httpx.MockTransport(handler))
    vmm = SynoVmmClient(base)

    try:
        await vmm.create_guest(
            name="srv-prod-01",
            vcpu_num=4,
            vram_size_mb=4096,
            disk_size_gb=50,
            network="Default Network",
            mac="02:11:32:2a:73:ac",
            cpu_passthrough=True,
            hyperv=True,
            cpu_weight=512,
            cpu_pin=2,
            autorun=True,
            sync_time=True,
            desc="Prod VM Server",
        )

        assert captured_params.get("name") == '"srv-prod-01"'
        assert captured_params.get("vcpu_num") == "4"
        assert captured_params.get("vram_size") == "4096"
        assert captured_params.get("cpu_weight") == "512"
        assert captured_params.get("cpu_pin_num") == "2"
        assert captured_params.get("cpu_passthru") == "true"
        assert captured_params.get("hyperv_enlighten") == "true"
        assert captured_params.get("autorun") == "1"
        assert captured_params.get("auto_sync_guest_time") == "true"

        # Десериализация vdisks
        vdisks = json.loads(captured_params["vdisks"])
        assert len(vdisks) == 1
        assert vdisks[0]["vdisk_size"] == 50
        assert vdisks[0]["fua"] is True

        # Десериализация vnics
        vnics = json.loads(captured_params["vnics"])
        assert len(vnics) == 1
        assert vnics[0]["network_id"] == "net-default-uuid"
        assert vnics[0]["mac"] == "02:11:32:2a:73:ac"
        assert vnics[0]["vnic_type"] == 1
    finally:
        await base.close()


# ---------------------------------------------------------------------------
# 3. VMM: Проверка Fallback с SYNO.Virtualization.Guest на API.Guest
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_vmm_fallback_to_legacy_api_guest(tmp_path: Path) -> None:
    """Проверяет вызов SYNO.Virtualization.API.Guest при недоступности основного эндпоинта."""
    primary_called = False
    legacy_payload: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal primary_called, legacy_payload

        # Извлекаем параметры как из URL query, так и из тела POST
        params = dict(request.url.params)
        if request.method == "POST" and request.content:
            post_data = {k: v[0] for k, v in parse_qs(request.content.decode("utf-8")).items()}
            params.update(post_data)

        api = params.get("api", "")
        method = params.get("method", "")

        if api == "SYNO.API.Auth" and method == "login":
            return httpx.Response(200, json={"success": True, "data": {"sid": "vmm_sid"}})

        # Кластер возвращает пустые списки
        if api in (
            "SYNO.Virtualization.Host",
            "SYNO.Virtualization.Repo",
            "SYNO.Virtualization.Network",
        ):
            return httpx.Response(200, json={"success": True, "data": {}})

        # Сбой основного эндпоинта (например, 102 API Not Found)
        if api == "SYNO.Virtualization.Guest" and method == "create":
            primary_called = True
            return httpx.Response(200, json={"success": False, "error": {"code": 102}})

        # Фолбэк-эндпоинт
        if api == "SYNO.Virtualization.API.Guest" and method == "create":
            legacy_payload = params
            return httpx.Response(
                200, json={"success": True, "data": {"guest_id": "legacy_vmm_01"}}
            )

        return httpx.Response(404)

    cfg = mock_settings(tmp_path / ".session.json")
    base = BaseSynoClient(config=cfg, transport=httpx.MockTransport(handler))
    vmm = SynoVmmClient(base)

    try:
        res = await vmm.create_guest(
            name="legacy-vm",
            vcpu_num=2,
            vram_size_mb=2048,
            disk_size_gb=30,
            storage_name="vol1_repo",
            iso_image_name="debian.iso",
        )

        assert primary_called is True
        assert res.get("guest_id") == "legacy_vmm_01"
        assert legacy_payload.get("guest_name") == "legacy-vm"
        assert legacy_payload.get("vcpu_num") == "2"
        assert legacy_payload.get("storage_name") == "vol1_repo"

        # В legacy API размер диска передается в байтах
        expected_bytes = 30 * int(BYTES_IN_KB**3)
        vdisks = json.loads(legacy_payload.get("vdisks", "[]"))
        assert vdisks[0]["vdisk_size"] == expected_bytes

        iso_images = json.loads(legacy_payload.get("iso_images", "[]"))
        assert iso_images == ["debian.iso", "unmounted"]
    finally:
        await base.close()


# ---------------------------------------------------------------------------
# 4. Docker Compose: Обработка отсутствующего файла docker-compose.yml
# ---------------------------------------------------------------------------


def test_compose_up_missing_file_raises_error(tmp_path: Path) -> None:
    """Проверяет выброс FileNotFoundError и завершение процесса при отсутствии compose-файла."""
    missing_file = tmp_path / "non_existent_docker_compose.yml"

    result = runner.invoke(app, ["docker", "compose", "up", "test-stack", str(missing_file)])

    assert result.exit_code != 0
    assert "Файл compose не найден" in result.stderr or "FileNotFoundError" in result.stderr


@pytest.mark.asyncio
async def test_docker_inspect_container(tmp_path: Path) -> None:
    """Проверяет отправку запроса get для инспекции контейнера."""
    captured_name = ""

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal captured_name
        if request.method == "POST":
            params = {k: v[0] for k, v in parse_qs(request.content.decode("utf-8")).items()}
        else:
            params = dict(request.url.params)

        api = params.get("api", "")
        method = params.get("method", "")

        if api == "SYNO.API.Auth":
            return httpx.Response(200, json={"success": True, "data": {"sid": "test_sid"}})

        if api == "SYNO.Docker.Container" and method == "get":
            captured_name = params.get("name", "")
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": {
                        "name": "redis-app",
                        "image": "redis:alpine",
                        "memory_limit": 536870912,
                    },
                },
            )
        return httpx.Response(404)

    cfg = mock_settings(tmp_path / ".session.json")
    base = BaseSynoClient(config=cfg, transport=httpx.MockTransport(handler))
    docker_client = SynoDockerClient(base)

    try:
        data = await docker_client.inspect_container("redis-app")
        assert captured_name == '"redis-app"'
        assert data.get("image") == "redis:alpine"
        assert data.get("memory_limit") == 536870912
    finally:
        await base.close()


@pytest.mark.asyncio
async def test_docker_create_container_full_payload(tmp_path: Path) -> None:
    """Проверяет создание контейнера с портами, томами, ENV-переменными и автозапуском."""
    captured_payload: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal captured_payload
        params = dict(request.url.params)
        if request.method == "POST" and request.content:
            post_data = {k: v[0] for k, v in parse_qs(request.content.decode("utf-8")).items()}
            params.update(post_data)

        api = params.get("api", "")
        method = params.get("method", "")

        if api == "SYNO.API.Auth" and method == "login":
            return httpx.Response(200, json={"success": True, "data": {"sid": "test_docker_sid"}})

        if api == "SYNO.Docker.Container" and method == "create":
            captured_payload = params
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": {"name": "app-worker", "status": "created"},
                },
            )

        return httpx.Response(404)

    cfg = mock_settings(tmp_path / ".session.json")
    base = BaseSynoClient(config=cfg, transport=httpx.MockTransport(handler))
    docker = SynoDockerClient(base)

    try:
        result = await docker.create_container(
            name="app-worker",
            image="python:3.12-slim",
            ports=["8080:80", "9000:9000"],
            volumes=["/volume1/docker/app:/app", "/volume1/logs:/var/log/app"],
            env_vars=["APP_ENV=production", "DEBUG=false", "SECRET_KEY=syno-secret"],
            auto_start=True,
        )

        assert result.get("name") == "app-worker"
        assert result.get("status") == "created"

        assert captured_payload.get("api") == "SYNO.Docker.Container"
        assert captured_payload.get("method") == "create"
        assert captured_payload.get("name") == "app-worker"
        assert captured_payload.get("image") == "python:3.12-slim"
        assert captured_payload.get("is_auto_start") in ("True", "true", True)

        raw_ports = captured_payload.get("port_bindings", "[]")
        ports_data: Any = json.loads(str(raw_ports)) if isinstance(raw_ports, str) else raw_ports
        assert isinstance(ports_data, list)
        assert len(ports_data) == 2
        assert ports_data[0] == {"host_port": 8080, "container_port": 80, "protocol": "tcp"}
        assert ports_data[1] == {"host_port": 9000, "container_port": 9000, "protocol": "tcp"}

        raw_vols = captured_payload.get("volume_bindings", "[]")
        vols_data: Any = json.loads(str(raw_vols)) if isinstance(raw_vols, str) else raw_vols
        assert isinstance(vols_data, list)
        assert len(vols_data) == 2
        assert vols_data[0] == {
            "host_volume_file": "/volume1/docker/app",
            "mount_point": "/app",
            "type": "bind",
        }

        raw_envs = captured_payload.get("env_variables", "[]")
        envs_data: Any = json.loads(str(raw_envs)) if isinstance(raw_envs, str) else raw_envs
        assert isinstance(envs_data, list)
        assert len(envs_data) == 3
        assert {"key": "APP_ENV", "value": "production"} in envs_data
        assert {"key": "DEBUG", "value": "false"} in envs_data
        assert {"key": "SECRET_KEY", "value": "syno-secret"} in envs_data
    finally:
        await base.close()
