"""Проверка передачи данных через CLI с имитацией File Station."""

import json
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from typer.testing import CliRunner

from syno_cli import SynoDSM
from syno_cli.commands.main import app
from tests.dsm import mock_settings, request_params


@pytest.mark.parametrize("is_json", [True, False])
def test_file_round_trip(tmp_path: Path, is_json: bool) -> None:
    """Проверяет передачу байтов, вывод прогресса и машинно-читаемый результат."""
    payload = b"binary\x00data" * 8192
    source = tmp_path / "source.bin"
    source.write_bytes(payload)
    target = tmp_path / "saved.bin"

    def handler(request: httpx.Request) -> httpx.Response:
        api = request_params(request).get("api")
        if api == "SYNO.API.Info":
            return httpx.Response(200, json={"success": True, "data": {}})
        if api == "SYNO.API.Auth":
            return httpx.Response(200, json={"success": True, "data": {"sid": "fixture"}})
        if api == "SYNO.FileStation.Upload":
            assert payload in request.content
            return httpx.Response(200, json={"success": True, "data": {"file": source.name}})
        assert api == "SYNO.FileStation.Download"
        return httpx.Response(200, content=payload)

    flags = ["--json"] if is_json else []
    runner = CliRunner()
    settings = mock_settings(tmp_path / "cache")
    with patch("syno_cli.commands.files_cmd.create_client") as factory:
        factory.side_effect = lambda: SynoDSM(
            settings=settings, transport=httpx.MockTransport(handler)
        )
        upload = runner.invoke(app, ["files", "upload", str(source), "/share", *flags])
        download = runner.invoke(
            app, ["files", "download", "/share/source.bin", "--dest", str(target), *flags]
        )
    assert upload.exit_code == 0, upload.output
    assert download.exit_code == 0, download.output
    assert target.read_bytes() == payload
    if is_json:
        assert json.loads(upload.stdout)["file"] == source.name
        assert json.loads(download.stdout)["saved_path"] == str(target.resolve())
    else:
        assert source.name in upload.stdout
        assert target.name in download.stdout
