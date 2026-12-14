"""Контракты подсистем DSM, совместимость словарей SDK и ошибок CLI."""

import json
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from pydantic import JsonValue
from typer.testing import CliRunner

from syno_cli import DsmApiError, ExitCode, SynoDSM
from syno_cli.commands.main import app
from syno_cli.models.base import ApiData, DsmModel
from syno_cli.models.core import StorageInfo, Utilization
from syno_cli.models.docker import ContainerInspection, DockerImage
from syno_cli.models.downloads import DownloadTask, TaskResult
from syno_cli.models.files import CopyStatus, FileEntry
from syno_cli.models.logs import LogEntry
from syno_cli.models.vmm import Guest
from tests.dsm import mock_settings, request_params


def _nas(tmp_path: Path, payload: JsonValue) -> SynoDSM:
    """Создаёт автономный SDK с заданным полем data и активной сессией."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"success": True, "data": payload})

    nas = SynoDSM(settings=mock_settings(tmp_path / "sid"), transport=httpx.MockTransport(handler))
    nas.base.sid = "active"
    nas.base.api_map = {"SYNO.DownloadStation.Task": {}}
    return nas


@pytest.mark.parametrize(
    ("model", "data"),
    [
        (StorageInfo, {"disks": [{"size_total": -1}]}),
        (StorageInfo, {"disks": [{"size_total": True}]}),
        (StorageInfo, {"storagePools": [{"size": {"total": "1 TB"}}]}),
        (Utilization, {"cpu": {"system_load": "invalid"}}),
        (FileEntry, {"name": "report", "isdir": "false"}),
        (CopyStatus, {"finished": "false"}),
        (CopyStatus, {"progress": 0}),
        (DockerImage, {"tags": "latest"}),
        (ContainerInspection, {"details": {"NetworkSettings": {"Ports": []}}}),
        (ContainerInspection, {"details": {"Config": {"Cmd": [12, "invalid"]}}}),
        (DownloadTask, {"additional": {"transfer": {"speed_upload": "NaN"}}}),
        (TaskResult, {"id": "test", "error": False}),
        (LogEntry, {"descr": ["invalid"]}),
        (Guest, {"vram_size": {}}),
    ],
)
def test_malformed_record_is_sanitized(model: type[DsmModel], data: ApiData) -> None:
    """Неверные поля вызывают доменную ошибку без фрагментов ответа DSM."""
    with pytest.raises(DsmApiError) as error:
        model.read({**data, "secret": "sensitive-value"})
    assert model.__name__ in str(error.value)
    assert "sensitive-value" not in str(error.value)


async def test_storage_round_trip(tmp_path: Path) -> None:
    """Алиасы, счётчики-строки и поля расширений DSM сохраняются в словарях SDK."""
    data: ApiData = {
        "disks": [{"name": "Drive 1", "size_total": "4000787030016", "extra": False}],
        "storagePools": [{"size": {"total": "12000000000000"}}],
        "custom": {"optional": [None, 2]},
    }
    async with _nas(tmp_path, data) as nas:
        storage = await nas.core.storage_info()
        assert storage.disks[0].size_total == "4000787030016"
        assert len(storage.storage_pools) == 1
        assert storage.as_data() == data
        assert await nas.core.get_storage_info() == data


async def test_system_and_utilization(tmp_path: Path) -> None:
    """Типизированные метрики не меняют форму старого ответа или числовые строки."""
    data: ApiData = {"model": "DS920+", "cpu": {"user_load": "7", "system_load": 5}}
    async with _nas(tmp_path, data) as nas:
        assert (await nas.core.system_info()).model == "DS920+"
        assert (await nas.core.utilization()).cpu.load_percent == 12
        assert await nas.core.get_system_status() == data
        assert await nas.core.get_utilization() == data


async def test_file_entries_and_aliases(tmp_path: Path) -> None:
    """Сохраняет isdir и метаданные для файлов и общих папок."""
    file: ApiData = {"name": "example", "isdir": False, "additional": {"size": "20"}}
    share: ApiData = {"name": "public"}
    async with _nas(tmp_path, {"files": [file], "shares": [share]}) as nas:
        assert (await nas.files.entries("/public"))[0].is_dir is False
        assert (await nas.files.entries("/"))[0].is_dir is True
        assert await nas.files.list_dir("/public") == [file]
        assert await nas.files.list_shares() == [share]


async def test_docker_models(tmp_path: Path) -> None:
    """Поддерживает одиночные метрики и версии Container Manager с разными полями."""
    data: ApiData = {
        "containers": [{"name": "web"}],
        "images": [{"repository": "nginx", "tags": ["stable"]}],
        "resources": {"cpu_percent": 1.5},
        "projects": [{"name": "site", "services": ["web"]}],
    }
    async with _nas(tmp_path, data) as nas:
        assert (await nas.docker.containers())[0].name == "web"
        assert (await nas.docker.images())[0].tags == ["stable"]
        assert (await nas.docker.projects())[0].name == "site"
        assert await nas.docker.list_containers() == data["containers"]
        assert await nas.docker.list_images() == data["images"]
        assert await nas.docker.get_container_stats("web") == [{"name": "web", "cpu_percent": 1.5}]


async def test_old_log_and_vmm_formats(tmp_path: Path) -> None:
    """Модели понимают альтернативные поля журнала и числовые строки VMM."""
    data: ApiData = {
        "logs": [{"msg": "started", "who": "SYSTEM"}],
        "guests": [{"guest_name": "demo", "vcpu_num": "2"}],
        "images": [{"name": "linux.iso", "size": "4096"}],
    }
    async with _nas(tmp_path, data) as nas:
        assert (await nas.logs.entries())[0].msg == "started"
        assert (await nas.vmm.guests())[0].vcpu_num == "2"
        assert (await nas.vmm.images())[0].size == "4096"


@pytest.mark.parametrize("payload", [[], "malformed", 12, {"items": "invalid"}])
async def test_malformed_response_never_looks_empty(tmp_path: Path, payload: JsonValue) -> None:
    """Неверное поле data или список событий не превращается в пустой результат."""
    async with _nas(tmp_path, payload) as nas:
        with pytest.raises(DsmApiError):
            await nas.logs.list_logs()


async def test_invalid_copy_status_is_not_success(tmp_path: Path) -> None:
    """Строка false не может преждевременно завершить ожидание копирования."""
    async with _nas(tmp_path, {"finished": "false"}) as nas:
        with pytest.raises(DsmApiError):
            await nas.files.wait_copy_move("task")


async def test_download_station_v2(tmp_path: Path) -> None:
    """Принимает массив task от Download Station 2 и общий ответ на команду."""
    data: ApiData = {"task": [{"id": "a", "additional": {"transfer": {"speed_upload": "3"}}}]}
    async with _nas(tmp_path, data) as nas:
        nas.base.api_map = {"SYNO.DownloadStation2.Task": {}}
        assert (await nas.downloads.tasks())[0].additional.transfer.speed_upload == "3"
        assert await nas.downloads.list_tasks() == data["task"]
        assert await nas.downloads.pause_task("a") == data


@pytest.mark.parametrize("action", ["delete", "pause", "resume"])
def test_cli_batch_failure(tmp_path: Path, action: str) -> None:
    """Отказ одной задачи не повторяет POST и не выводит подтверждение успеха."""
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request_params(request)["method"])
        results = [{"id": "first", "error": 0}, {"id": "second", "error": 119}]
        return httpx.Response(200, json={"success": True, "data": results})

    nas = SynoDSM(settings=mock_settings(tmp_path / "sid"), transport=httpx.MockTransport(handler))
    nas.base.sid = "active"
    nas.base.api_map = {"SYNO.DownloadStation.Task": {}}
    args = ["download", action, "first,second", "--json"]
    if action == "delete":
        args.append("--yes")
    with patch("syno_cli.commands.connection.SynoDSM", return_value=nas):
        result = CliRunner().invoke(app, args, env={"SYNO_HOST": "mock-nas"})
    assert calls == [action]
    assert result.exit_code == ExitCode.API_ERROR
    assert result.stdout == ""
    error = json.loads(result.stderr)
    assert error["code"] == 119
    assert "Download Station" in error["detail"]


def test_cli_invalid_dsm_record(tmp_path: Path) -> None:
    """CLI не раскрывает ответ NAS и возвращает ошибку API до печати JSON."""
    nas = _nas(tmp_path, {"disks": [{"size_total": "sensitive-value"}]})
    with patch("syno_cli.commands.system_cmd.create_client", return_value=nas):
        result = CliRunner().invoke(app, ["storage", "--json"])
    assert result.exit_code == ExitCode.API_ERROR
    assert result.stdout == ""
    assert "sensitive-value" not in result.stderr
    assert json.loads(result.stderr)["error"] == "DsmApiError"


@pytest.mark.parametrize("data", [[{"id": "a", "error": 0}], {"id": "a", "error": 0}])
def test_cli_batch_success(tmp_path: Path, data: JsonValue) -> None:
    """JSON-режим сохраняет одиночный и пакетный ответ DSM без добавления полей."""
    nas = _nas(tmp_path, data)
    with patch("syno_cli.commands.download_cmd.create_client", return_value=nas):
        result = CliRunner().invoke(app, ["download", "resume", "a", "--json"])
    assert result.exit_code == ExitCode.SUCCESS
    assert json.loads(result.stdout) == data


async def test_empty_action_response(tmp_path: Path) -> None:
    """Операция без возвращаемых данных по-прежнему даёт пустой словарь."""
    async with _nas(tmp_path, None) as nas:
        assert await nas.docker.start_container("demo") == {}


async def test_copy_status_compatible_result(tmp_path: Path) -> None:
    """Пустые метрики копирования не добавляются в ответ старого метода."""
    async with _nas(tmp_path, {"finished": False}) as nas:
        assert not (await nas.files.copy_status("job")).finished
        assert await nas.files.get_copy_move_status("job") == {"finished": False}


async def test_docker_inspection_nested_fields(tmp_path: Path) -> None:
    """Проверяет типы вложенных данных Docker и исходный регистр полей в словаре."""
    data: ApiData = {
        "details": {
            "Config": {"Cmd": ["server"], "Env": None},
            "HostConfig": {"Memory": "1024"},
            "NetworkSettings": {"Ports": {"80/tcp": None}},
        }
    }
    async with _nas(tmp_path, data) as nas:
        info = await nas.docker.inspection("web")
        assert info.details.config.cmd == ["server"]
        assert info.details.host_config.memory == "1024"
        assert await nas.docker.inspect_container("web") == data


async def test_facade_respects_settings_precedence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Фасад учитывает окружение и приоритет явного параметра над ним."""
    monkeypatch.setenv("SYNO_USER", "tester")
    monkeypatch.setenv("SYNO_PASSWORD", mock_settings(tmp_path / "sid").password)
    monkeypatch.setenv("SYNO_HOST", "environment.invalid")
    async with SynoDSM(host="explicit.invalid", session_file=tmp_path / "other") as nas:
        assert nas.base.config.user == "tester"
        assert nas.base.config.host == "explicit.invalid"
