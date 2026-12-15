"""Защита ссылок и реквизитов Download Station на границе CLI."""

import json
import logging
from pathlib import Path
from secrets import token_urlsafe
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from typer.testing import CliRunner

from syno_cli import ExitCode, SynoDSM
from syno_cli.commands.main import app
from syno_cli.models.base import ApiData
from syno_cli.views.downloads import download_report
from tests.dsm import mock_settings, request_params

runner = CliRunner()


@pytest.mark.parametrize("output", ["text", "json", "jsonl"])
@pytest.mark.parametrize("prefix", ["https://nas.invalid/file?signature=", "magnet:?xt=urn:btih:"])
def test_add_hides_source(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, output: str, prefix: str
) -> None:
    """Ссылка передаётся серверу целиком, в консоль и журнал её копии не попадают."""
    caplog.set_level(logging.DEBUG)
    secret = token_urlsafe()
    source = prefix + secret
    received: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        received.append(request_params(request)["uri"])
        data = {"task_id": "dbid_1", "uri": source, "headers": {"Cookie": secret}, "done": True}
        return httpx.Response(200, json={"success": True, "data": data})

    nas = SynoDSM(settings=mock_settings(tmp_path / "sid"), transport=httpx.MockTransport(respond))
    nas.base.sid = token_urlsafe()
    nas.base.api_map = {"SYNO.DownloadStation.Task": {}}
    with patch("syno_cli.commands.download_cmd.create_client", return_value=nas):
        result = runner.invoke(app, ["--output", output, "download", "add", source])
    assert result.exit_code == ExitCode.SUCCESS and received == [source]
    assert secret not in result.output + caplog.text
    if output != "text":
        assert json.loads(result.stdout) == {"task_id": "dbid_1", "done": True}


@pytest.mark.parametrize("output", ["text", "json", "jsonl"])
def test_list_hides_links_and_nested_fields(output: str) -> None:
    """Таблица и JSON скрывают ссылки в заголовках и служебные поля обоих уровней."""
    secret = token_urlsafe()
    title = f"Loading MAGNET:?xt={secret}"
    detail = {"destination": "data", "uri": f"https://user:{secret}@nas.invalid/"}
    transfer = {"size_downloaded": "2", "speed_download": 0, "token": secret}
    task = {
        "id": 0,
        "title": title,
        "size": 4,
        "username": secret,
        "additional": {"detail": detail, "transfer": transfer},
    }
    with patch("syno_cli.commands.connection.SynoDSM") as client:
        downloads = client.return_value.__aenter__.return_value.downloads
        downloads.list_tasks = AsyncMock(return_value=[task])
        downloads.get_statistic = AsyncMock(return_value={"speed_upload": 0, "sid": secret})
        result = runner.invoke(app, ["--output", output, "download", "list"])
    assert result.exit_code == ExitCode.SUCCESS and secret not in result.output
    assert "***" in result.stdout and task["title"] == title
    if output != "text":
        report = json.loads(result.stdout)
        assert report["stats"] == {"speed_upload": 0}
        assert report["tasks"][0]["additional"] == {
            "detail": {"destination": "data"},
            "transfer": {"size_downloaded": "2", "speed_download": 0},
        }


@pytest.mark.parametrize("action", ["pause", "resume", "delete"])
def test_batch_preserves_ids_and_codes_only(action: str) -> None:
    """Проверка ошибок предшествует очистке одиночных строк пакетного результата."""
    secret = token_urlsafe()
    rows = [{"id": "a", "error": 0, "password": secret}, {"id": "b", "error": 0, "cookie": secret}]
    args = ["--output", "jsonl", "download", action, "a,b"]
    if action == "delete":
        args.append("--yes")
    with patch("syno_cli.commands.connection.SynoDSM") as client:
        downloads = client.return_value.__aenter__.return_value.downloads
        setattr(downloads, f"{action}_task", AsyncMock(return_value=rows))
        result = runner.invoke(app, args, env={"SYNO_HOST": "nas.invalid"})
    assert result.exit_code == ExitCode.SUCCESS and secret not in result.output
    assert [json.loads(line) for line in result.stdout.splitlines()] == [
        {"id": "a", "error": 0},
        {"id": "b", "error": 0},
    ]


def test_projection_keeps_sdk_data() -> None:
    """Фильтрация для CLI не меняет словари SDK и имена обычных файлов."""
    source = f"https://nas.invalid/{token_urlsafe()}"
    task: ApiData = {"id": "a", "title": "linux.iso", "additional": {"detail": {"uri": source}}}
    report = download_report([task], {})
    assert report["tasks"][0]["title"] == "linux.iso"
    assert source in json.dumps(task) and source not in json.dumps(report)
