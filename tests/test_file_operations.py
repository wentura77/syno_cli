"""Команды File Station с настоящим SDK и автономным транспортом HTTPX."""

import json
import os
from collections import deque
from functools import partial
from hashlib import sha256
from pathlib import Path
from secrets import token_urlsafe
from unittest.mock import patch

import httpx
import pytest
from typer.testing import CliRunner

from syno_cli import ConfigurationError, ExitCode, SynoDSM, SynoSettings
from syno_cli.commands.main import app
from syno_cli.file_tree import upload_directory
from syno_cli.models.base import ApiData
from tests.dsm import request_params

runner = CliRunner()


class Station:
    """Сценарий ответов для тестовых запросов, кроме discovery и входа."""

    def __init__(self) -> None:
        self.replies: deque[httpx.Response] = deque()
        self.requests: list[httpx.Request] = []

    def queue(self, data: ApiData) -> None:
        """Добавляет успешный ответ DSM с переданными полями."""
        self.replies.append(httpx.Response(200, json={"success": True, "data": data}))

    def handle(self, request: httpx.Request) -> httpx.Response:
        """Возвращает очередной ответ после автоматического входа."""
        api = request_params(request).get("api")
        if api == "SYNO.API.Info":
            return httpx.Response(200, json={"success": True, "data": {}})
        if api == "SYNO.API.Auth":
            return httpx.Response(200, json={"success": True, "data": {"sid": token_urlsafe()}})
        self.requests.append(request)
        return self.replies.popleft()


@pytest.fixture
def station(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Station:
    """Изолирует настройки подключения, кэш и сеть для CLI."""
    for name in os.environ:
        if name.startswith("SYNO_"):
            monkeypatch.delenv(name)
    monkeypatch.setitem(SynoSettings.model_config, "env_file", ())
    monkeypatch.setenv("SYNO_HOST", "nas.invalid")
    monkeypatch.setenv("SYNO_USER", "operator")
    monkeypatch.setenv("SYNO_PASSWORD", token_urlsafe())
    monkeypatch.setenv("SYNO_SESSION_FILE", str(tmp_path / "session"))
    fixture = Station()
    factory = partial(SynoDSM, transport=httpx.MockTransport(fixture.handle))
    monkeypatch.setattr("syno_cli.commands.connection.SynoDSM", factory)
    return fixture


@pytest.mark.parametrize(
    "args",
    [
        ["mv", "/docs/a", "/archive"],
        ["cp", "/docs/a", "/archive", "--overwrite"],
        ["rename", "/docs/a", "b"],
        ["share", "create", "/docs/a", "--password"],
        ["share", "revoke", "link123"],
    ],
)
def test_confirmation_and_preview(station: Station, args: list[str]) -> None:
    """Без согласия изменения блокируются, просмотр не открывает клиент и не спрашивает пароль."""
    with patch("syno_cli.commands.connection.SynoDSM") as factory, patch("typer.prompt") as prompt:
        blocked = runner.invoke(app, ["files", *args, "--json"])
        preview = runner.invoke(app, ["--otp", "files", *args, "--dry-run", "-y", "--json"])
    assert blocked.exit_code == ExitCode.VALIDATION_ERROR and "--yes" in blocked.stderr
    assert preview.exit_code == 0 and not preview.stderr, preview.output
    assert json.loads(preview.stdout)["dry_run"] is True
    assert "nas.invalid" in preview.stdout
    factory.assert_not_called()
    prompt.assert_not_called()


@pytest.mark.parametrize(
    "args",
    [
        ["mv", "/volume1/docs", "/archive"],
        ["cp", "/docs/a", "/docs/a/b"],
        ["cp", "/docs/a", "/docs"],
        ["cp", "/docs/a", "/archive", "--timeout", "nan"],
        ["rename", "/docs", "b"],
        ["rename", "/docs/a", "../outside"],
        ["rename", "/docs/a", "x/y"],
        ["share", "create", "/docs/a", "--expires", "2000-01-01"],
        ["share", "create", "/docs/a", "--expires", "not-a-date"],
        ["share", "revoke", "id1,id2"],
    ],
)
def test_invalid_operation(station: Station, args: list[str]) -> None:
    """Некорректные цели и параметры отклоняются до отправки."""
    result = runner.invoke(app, ["files", *args, "--yes", "-j"])
    assert result.exit_code == ExitCode.VALIDATION_ERROR and not result.stdout, result.output
    assert not station.requests


def test_copy_and_rename(station: Station) -> None:
    """Проверяет массивы путей, запрет перезаписи и опрос задачи."""
    station.queue({"taskid": "task1"})
    station.queue({"finished": True})
    station.queue({"files": [{"name": "Новый.txt"}]})
    copy = runner.invoke(app, ["files", "cp", "docs/one", "/archive", "-j"])
    assert copy.exit_code == 0, copy.output
    assert json.loads(copy.stdout) == {"taskid": "task1", "finished": True}
    rename = runner.invoke(app, ["files", "rename", "/archive/one", "Новый.txt", "-y"])
    assert rename.exit_code == 0 and "Новый.txt" in rename.stdout, rename.output
    start, status, rename_request = station.requests
    params = request_params(start)
    assert start.method == "POST" and json.loads(params["path"]) == ["/docs/one"]
    assert (
        params["dest_folder_path"] == "/archive"
        and params["overwrite"] == params["remove_src"] == "false"
    )
    assert json.loads(request_params(status)["taskid"]) == "task1"
    assert rename_request.method == "POST"
    assert json.loads(request_params(rename_request)["name"]) == ["Новый.txt"]


def test_move_background_and_task(station: Station) -> None:
    """Фоновое перемещение возвращает ID, отдельная проверка не запускает его повторно."""
    station.queue({"taskid": "move-42"})
    station.queue({"finished": False, "progress": 0.4})
    move = runner.invoke(
        app, ["files", "mv", "/docs/a", "/new", "--overwrite", "--no-wait", "-y", "-j"]
    )
    assert move.exit_code == 0, move.output
    assert json.loads(move.stdout) == {"taskid": "move-42"}
    (start,) = station.requests
    params = request_params(start)
    assert params["remove_src"] == params["overwrite"] == "true"
    status = runner.invoke(app, ["files", "task", "move-42", "-j"])
    assert status.exit_code == 0 and not json.loads(status.stdout)["finished"]


@pytest.mark.parametrize(
    "data",
    [
        {"finished": True, "error": 408},
        {"finished": True, "errors": [{"code": 408}]},
        {"finished": "true"},
        {"finished": True, "success": False},
        {"finished": True, "taskid": "different"},
    ],
)
def test_task_failure(station: Station, data: ApiData) -> None:
    """Флаг завершения не скрывает ошибку в результате задачи."""
    station.queue(data)
    result = runner.invoke(app, ["files", "task", "copy-id", "-j"])
    assert result.exit_code == ExitCode.API_ERROR and not result.stdout


def test_copy_timeout(station: Station) -> None:
    """Таймаут возвращает ID для проверки и не отправляет повторный start."""
    station.queue({"taskid": "job42"})
    station.queue({"finished": False})
    result = runner.invoke(
        app, ["files", "cp", "/docs/item", "/archive", "--timeout", "0.05", "-j"]
    )
    assert result.exit_code == ExitCode.NETWORK_ERROR and not result.stdout, result.output
    assert "files task job42" in json.loads(result.stderr)["detail"]
    assert len(station.requests) == 2


def test_link_lifecycle(station: Station) -> None:
    """Пароль передаётся только в POST. Список скрывает URL, пароль и дополнительные данные."""
    password = token_urlsafe()
    url = "https://nas.invalid/share/abc"
    record: ApiData = {
        "id": "abc",
        "path": "/docs/report",
        "url": url,
        "password": password,
        "has_password": True,
    }
    station.queue({"links": [record]})
    station.queue({"links": [record]})
    station.queue({})
    with patch("typer.prompt", return_value=password) as prompt:
        create = runner.invoke(
            app,
            [
                "files",
                "share",
                "create",
                "/docs/report",
                "--expires",
                "2099-12-31",
                "--password",
                "-y",
                "-j",
            ],
        )
    assert create.exit_code == 0 and password not in create.output, create.output
    assert prompt.call_args.kwargs["hide_input"]
    assert json.loads(create.stdout)["links"][0]["url"] == url
    listing = runner.invoke(app, ["files", "share", "list", "--limit", "5", "-j"])
    assert listing.exit_code == 0 and url not in listing.output and password not in listing.output
    assert json.loads(listing.stdout)[0]["id"] == "abc"
    revoke = runner.invoke(app, ["files", "share", "revoke", "abc", "-y", "-j"])
    assert revoke.exit_code == 0 and json.loads(revoke.stdout) == {"revoked": "abc"}
    first, second, third = station.requests
    assert first.method == third.method == "POST" and password not in str(first.url)
    assert request_params(first)["password"] == password and request_params(second)["limit"] == "5"
    assert request_params(third)["id"] == "abc" and request_params(third)["method"] == "delete"


def test_search_pagination(station: Station) -> None:
    """Поиск по маске останавливается после лимита и строит пути из проверенных имён."""
    station.queue({"files": [{"name": "folder", "isdir": True}], "offset": 0, "total": 3})
    station.queue({"files": [{"name": "a.pdf", "isdir": False, "path": "/elsewhere"}]})
    station.queue({"files": [{"name": "b.pdf", "isdir": False}], "offset": 1, "total": 3})
    result = runner.invoke(app, ["files", "search", "/docs", "*.pdf", "--limit", "2", "-j"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == ["/docs/folder/a.pdf", "/docs/b.pdf"]
    assert [request_params(req)["offset"] for req in station.requests] == ["0", "0", "1"]


@pytest.mark.parametrize(
    "data",
    [{"files": [], "total": 2}, {"files": [], "offset": 5}, {"files": [{"name": "unknown"}]}],
)
def test_bad_pages(station: Station, data: ApiData) -> None:
    """Повреждённая страница не считается полным результатом."""
    station.queue(data)
    result = runner.invoke(app, ["files", "search", "/docs", "*", "-j"])
    assert result.exit_code == ExitCode.API_ERROR and not result.stdout


def test_download_tree(station: Station, tmp_path: Path) -> None:
    """Сохраняет структуру каталогов и сверяет длину из метаданных NAS."""
    station.queue({"files": [{"name": "empty", "isdir": True}, {"name": "folder", "isdir": True}]})
    station.queue({"files": []})
    station.queue({"files": [{"name": "file", "isdir": False, "additional": {"size": "3"}}]})
    station.replies.append(httpx.Response(200, content=b"abc"))
    args = ["files", "download", "/docs/backup", "-r", "-d", str(tmp_path), "-j"]
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    root = tmp_path / "backup"
    assert (root / "empty").is_dir() and (root / "folder/file").read_bytes() == b"abc"
    assert json.loads(result.stdout) == {
        "destination": str(root.resolve()),
        "files": 1,
        "directories": 3,
    }
    assert runner.invoke(app, args).exit_code != 0
    assert (root / "folder/file").read_bytes() == b"abc"


@pytest.mark.parametrize(
    "name",
    ["..", "../outside", "/absolute", "C:evil", "NUL", "folder\\evil", "file.", "line\nbreak"],
)
def test_unsafe_download_path(station: Station, tmp_path: Path, name: str) -> None:
    """Имя от сервера не меняет путь назначения и не вызывает скачивание."""
    station.queue({"files": [{"name": name, "isdir": False}]})
    result = runner.invoke(
        app, ["files", "download", "/docs/folder", "-r", "-d", str(tmp_path), "-j"]
    )
    assert result.exit_code == ExitCode.VALIDATION_ERROR and not result.stdout
    assert len(station.requests) == 1 and not (tmp_path / "outside").exists()


def test_size_mismatch(station: Station, tmp_path: Path) -> None:
    """Отличие от размера в списке останавливает передачу до публикации файла."""
    station.queue({"files": [{"name": "item", "isdir": False, "additional": {"size": 9}}]})
    station.replies.append(httpx.Response(200, content=b"abc"))
    result = runner.invoke(
        app, ["files", "download", "/docs/folder", "-r", "-d", str(tmp_path), "-j"]
    )
    assert result.exit_code == ExitCode.NETWORK_ERROR and "Размер" in result.stderr
    assert not list((tmp_path / "folder").iterdir())


def test_upload_tree(station: Station, tmp_path: Path) -> None:
    """Каталоги создаются до загрузки файлов, перезапись отключена."""
    source = tmp_path / "tree"
    (source / "empty").mkdir(parents=True)
    (source / "data.bin").write_bytes(b"file-data")
    for _ in range(3):
        station.queue({})
    result = runner.invoke(app, ["files", "upload", str(source), "/backup", "-r", "-j"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {
        "destination": "/backup/tree",
        "directories": 2,
        "files": 1,
    }
    (request,) = [req for req in station.requests if request_params(req)["method"] == "upload"]
    assert b"file-data" in request.content and b"/backup/tree" in request.content
    assert b'name="overwrite"\r\n\r\nfalse' in request.content


@pytest.mark.skipif(os.name == "nt", reason="Символические ссылки могут требовать прав Windows")
async def test_symlinks(station: Station, tmp_path: Path) -> None:
    """Обход локального каталога не следует ссылкам на сторонние файлы."""
    root = tmp_path / "folder"
    root.mkdir()
    (root / "link").symlink_to(tmp_path / "private")
    station.queue({})
    async with SynoDSM(transport=httpx.MockTransport(station.handle)) as nas:
        with pytest.raises(ConfigurationError):
            await upload_directory(nas.files, root, "/backup")
    assert len(station.requests) == 1


@pytest.mark.parametrize("is_valid", [False, True])
def test_download_checksum(station: Station, tmp_path: Path, is_valid: bool) -> None:
    """Неверная сумма не заменяет существующий файл и не оставляет временные данные."""
    content = b"data" * 40000
    checksum = sha256(content if is_valid else b"other").hexdigest().upper()
    target = tmp_path / "file.bin"
    target.write_bytes(b"old")
    station.replies.append(httpx.Response(200, content=content))
    result = runner.invoke(
        app, ["files", "download", "/data/file.bin", "-d", str(target), "--sha256", checksum, "-j"]
    )
    assert result.exit_code == (0 if is_valid else ExitCode.NETWORK_ERROR), result.output
    assert target.read_bytes() == (content if is_valid else b"old")
    assert not list(tmp_path.glob("*.part"))


@pytest.mark.parametrize("is_valid", [False, True])
def test_verified_upload(station: Station, tmp_path: Path, is_valid: bool) -> None:
    """Обратное чтение с NAS выявляет изменение содержимого при равной длине."""
    source = tmp_path / "data.bin"
    source.write_bytes(b"abc")
    station.queue({})
    station.replies.append(httpx.Response(200, content=b"abc" if is_valid else b"xyz"))
    result = runner.invoke(app, ["files", "upload", str(source), "/backup", "--verify", "-j"])
    assert result.exit_code == (0 if is_valid else ExitCode.NETWORK_ERROR), result.output
    if is_valid:
        assert json.loads(result.stdout)["sha256"] == sha256(b"abc").hexdigest()
    else:
        assert "SHA-256" in result.stderr and not result.stdout
    assert len(station.requests) == 2


@pytest.mark.parametrize(
    "args",
    [
        ["download", "/docs/file", "--sha256", "bad"],
        ["download", "/docs", "-r", "--sha256", "bad"],
        ["upload", "folder", "/docs", "-r", "--overwrite"],
        ["upload", "folder", "/docs", "-r", "--verify"],
    ],
)
def test_reject_incompatible_options(station: Station, args: list[str]) -> None:
    """Ошибочные параметры передачи блокируются локально."""
    result = runner.invoke(app, ["files", *args, "-j"])
    assert result.exit_code == ExitCode.VALIDATION_ERROR and not station.requests


def test_copy_missing_id(station: Station) -> None:
    """Отсутствие ID не выводит ложное подтверждение и не приводит к повторному запуску."""
    station.queue({})
    result = runner.invoke(app, ["files", "cp", "/reports/a", "/archive", "--no-wait", "-j"])
    assert result.exit_code == ExitCode.API_ERROR and not result.stdout
    assert len(station.requests) == 1


def test_full_page_without_total(station: Station) -> None:
    """Полная страница без total не подтверждает, что просмотр завершён."""
    station.queue({"files": [{"name": "a", "isdir": False}]})
    with patch("syno_cli.client.file_station._PAGE_SIZE", 1):
        result = runner.invoke(app, ["files", "search", "/docs", "*", "-j"])
    assert result.exit_code == ExitCode.API_ERROR and not result.stdout


def test_untrusted_link_output(station: Station) -> None:
    """Отказ от произвольной схемы URL и управляющих символов в списке."""
    station.queue({"links": [{"url": "file:///private-value"}]})
    station.queue({"links": [{"id": "abc", "path": "private-value\nline"}]})
    for args in [["create", "/docs/a", "-y"], ["list"]]:
        result = runner.invoke(app, ["files", "share", *args, "-j"])
        assert result.exit_code == ExitCode.API_ERROR and "private-value" not in result.output


def test_search_depth_limit(station: Station) -> None:
    """Ограничение глубины прекращает обход циклического дерева."""
    station.queue({"files": [{"name": "sub", "isdir": True}]})
    with patch("syno_cli.file_tree._MAX_DEPTH", 0):
        result = runner.invoke(app, ["files", "search", "/docs", "*.pdf", "-j"])
    assert result.exit_code == ExitCode.VALIDATION_ERROR and len(station.requests) == 1


@pytest.mark.parametrize(
    "args",
    [
        ["cp", "/volume1/docs/a", "/docs/A/child", "--overwrite"],
        ["mv", "/docs/a", "/volume1/docs", "--overwrite"],
        ["mv", "/volumeUSB1/usbshare/A", "/usbshare/a"],
        ["cp", "/docs/a/nested/a", "/docs", "--overwrite"],
        ["rename", "/docs/a", "a"],
    ],
)
@pytest.mark.parametrize("flags", [["--dry-run"], ["--yes"]])
def test_conflicting_targets_are_offline(
    station: Station, args: list[str], flags: list[str]
) -> None:
    """Конфликт путей блокирует даже подтверждённую операцию до открытия клиента."""
    with patch("syno_cli.commands.connection.SynoDSM") as factory:
        result = runner.invoke(app, ["files", *args, *flags, "--json"])
    assert result.exit_code == ExitCode.VALIDATION_ERROR, result.output
    factory.assert_not_called()


@pytest.mark.parametrize(
    ("source", "folder"),
    [
        ("/volume1/Docs/A", "/volume2/Docs"),
        ("/volume1/Docs/A", "/docs/Archive"),
        ("/docs/a", "/volume1/docs/ab"),
    ],
)
def test_safe_transfer_preserves_paths(station: Station, source: str, folder: str) -> None:
    """Сравнение путей сохраняет исходные имена и номера томов в запросе DSM."""
    station.queue({"taskid": "copy-id"})
    result = runner.invoke(app, ["files", "cp", source, folder, "--no-wait", "--json"])
    assert result.exit_code == 0, result.output
    params = request_params(station.requests[0])
    assert json.loads(params["path"]) == [source]
    assert params["dest_folder_path"] == folder
