"""Защита операций удаления в CLI и File Station без соединения с настоящим NAS."""

import json
import os
from collections.abc import Iterator
from pathlib import Path
from secrets import token_urlsafe
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from typer.testing import CliRunner

from syno_cli import (
    ConfigurationError,
    ConnectionProfile,
    ExitCode,
    ProfileStore,
    SynoDSM,
    SynoSettings,
)
from syno_cli.commands.main import app
from tests.dsm import request_params

runner = CliRunner()
_COMMANDS = [
    (["files", "rm", "docs/архив [old]/"], "files.rm", "/docs/архив [old]", False),
    (["docker", "rm", "/worker", "--force"], "docker.rm", "worker", True),
    (["download", "delete", "dbid_1, dbid_2", "-f"], "download.delete", "dbid_1,dbid_2", True),
]
_UNSAFE_PATHS = [
    "",
    " ",
    "/",
    "///",
    "/share",
    "share/",
    "/volume1",
    "/volume1/share/",
    "/volumeUSB1/usbshare",
    "volume2/share",
    "/share/.",
    "/share/folder/..",
    "/share/../other",
    "//share/file",
    "/share//file",
    "/share/ file",
    "/share/file ",
    "/share/a\\b",
    "/share/a\nnext",
    "/share/\u202efile",
]


@pytest.fixture(autouse=True)
def network(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[AsyncMock]:
    """Изолирует конфигурацию, перехватывает HTTP и исключает реальные запросы."""
    for name in os.environ:
        if name.startswith("SYNO_"):
            monkeypatch.delenv(name)
    monkeypatch.setitem(SynoSettings.model_config, "env_file", ())
    monkeypatch.setenv("SYNO_HOST", "nas.invalid")
    monkeypatch.setenv("SYNO_SESSION_FILE", str(tmp_path / "session"))
    monkeypatch.setenv("SYNO_CREDENTIALS_FILE", str(tmp_path / "credentials"))
    with patch("httpx.AsyncHTTPTransport.handle_async_request", side_effect=AssertionError) as send:
        yield send


@pytest.mark.parametrize(("args", "operation", "target", "is_forced"), _COMMANDS)
def test_preview_is_offline(args: list[str], operation: str, target: str, is_forced: bool) -> None:
    """Даже с --yes и --otp просмотр не создаёт клиент и не читает keyring."""
    store = ProfileStore()
    store.add(ConnectionProfile(name="office", host="office.invalid", port=8443, backend="keyring"))
    with (
        patch("syno_cli.commands.connection.SynoDSM") as client,
        patch("syno_cli.credential_storage.get_credentials") as credentials,
        patch("typer.prompt") as otp,
        patch("typer.confirm") as confirm,
    ):
        result = runner.invoke(
            app, ["--profile", "office", "--otp", *args, "--yes", "--dry-run", "-j"]
        )
    assert result.exit_code == 0 and not result.stderr, result.output
    assert json.loads(result.stdout) == {
        "dry_run": True,
        "profile": "office",
        "server": "https://office.invalid:8443",
        "operation": operation,
        "target": target,
        "force": is_forced,
        "insecure": False,
    }
    for mock in (client, credentials, otp, confirm):
        mock.assert_not_called()


def test_preview_plain_text_and_secrets() -> None:
    """Отображает только цель и параметры операции, сохраняя буквальные имена с разметкой."""
    secret = token_urlsafe()
    env = {"SYNO_USER": secret, "SYNO_PASSWORD": secret, "SYNO_OTP_CODE": secret}
    result = runner.invoke(
        app, ["--insecure", "files", "rm", "/docs/[red]name[/red]", "--dry-run"], env=env
    )
    assert result.exit_code == 0 and not result.stderr
    assert secret not in result.output
    assert "default" in result.stdout and "https://nas.invalid:5001" in result.stdout
    assert "/docs/[red]name[/red]" in result.stdout
    assert "отключена" in result.stdout and "Изменения не выполнены" in result.stdout


@pytest.mark.parametrize("path", _UNSAFE_PATHS)
async def test_sdk_refuses_roots_and_ambiguous_paths(network: AsyncMock, path: str) -> None:
    """SDK отклоняет опасные пути ещё до обнаружения API или входа."""
    async with SynoDSM(user="operator", password=token_urlsafe()) as nas:
        with pytest.raises(ConfigurationError):
            await nas.files.delete_path(path)
    network.assert_not_called()


@pytest.mark.parametrize(
    "args",
    [
        ["files", "rm", "/"],
        ["files", "rm", "/volume1/docs", "--dry-run"],
        ["files", "rm", "/docs/../archive"],
        ["docker", "rm", "/"],
        ["docker", "rm", 'worker"'],
        ["download", "delete", "a,,b"],
        ["download", "delete", "id\nnext"],
    ],
)
def test_yes_cannot_bypass_validation(args: list[str]) -> None:
    """Подтверждение и предварительный просмотр используют одинаковую проверку цели."""
    with patch("syno_cli.commands.connection.SynoDSM") as client:
        result = runner.invoke(app, [*args, "-y", "--json"])
    client.assert_not_called()
    assert result.exit_code == ExitCode.VALIDATION_ERROR and not result.stdout
    assert json.loads(result.stderr)["error"] == "ConfigurationError"


@pytest.mark.parametrize("args", [case[0] for case in _COMMANDS])
@pytest.mark.parametrize("flags", [[], ["--json"]])
def test_no_implicit_consent(args: list[str], flags: list[str]) -> None:
    """Строка из канала ввода и --force не заменяют явное согласие."""
    with patch("syno_cli.commands.connection.SynoDSM") as client, patch("typer.confirm") as confirm:
        result = runner.invoke(app, [*args, *flags], input="yes\n")
    confirm.assert_not_called()
    client.assert_not_called()
    assert result.exit_code == ExitCode.VALIDATION_ERROR and not result.stdout
    assert "--yes" in result.stderr and "--dry-run" in result.stderr
    if flags:
        assert json.loads(result.stderr)["error"] == "ConfigurationError"


@pytest.mark.parametrize("answer", ["n\n", "\n", ""])
def test_decline_before_otp(answer: str) -> None:
    """Отказ, Enter и конец ввода отменяют удаление до запроса кода или создания клиента."""
    with (
        patch("syno_cli.commands.confirmation._can_prompt", return_value=True),
        patch("syno_cli.commands.connection.SynoDSM") as client,
        patch("typer.prompt") as otp,
    ):
        result = runner.invoke(app, ["--otp", "docker", "rm", "worker", "--force"], input=answer)
    assert result.exit_code == ExitCode.CANCELLED, result.output
    assert "worker" in result.stderr and "--force" in result.stderr
    assert "отменена" in result.stderr and "Удалено" not in result.output
    otp.assert_not_called()
    client.assert_not_called()


def test_pinned_connection_during_confirmation(tmp_path: Path) -> None:
    """Смена активного NAS и перезапись файла профиля не изменяют показанную цель."""
    store = ProfileStore()
    store.add(ConnectionProfile(name="office", host="first.invalid", port=7443))
    store.select("office")
    ca = tmp_path / "ca.pem"
    code = token_urlsafe()

    def change_selection(message: str, *, default: bool, err: bool) -> bool:
        assert not default and err
        store.select("default")
        updated = ConnectionProfile(name="office", host="other.invalid")
        (store.directory / "nas-office.json").write_text(updated.model_dump_json())
        return True

    with (
        patch("syno_cli.commands.confirmation._can_prompt", return_value=True),
        patch("typer.confirm", side_effect=change_selection),
        patch("typer.prompt", return_value=code),
        patch("syno_cli.commands.connection.SynoDSM") as client,
    ):
        nas = client.return_value.__aenter__.return_value
        nas.files.delete_path = AsyncMock(return_value={})
        result = runner.invoke(app, ["--otp", "--ca-cert", str(ca), "files", "rm", "/share/item"])
    assert result.exit_code == 0, result.output
    assert "office" in result.stderr and "https://first.invalid:7443" in result.stderr
    assert code not in result.output
    settings = client.call_args.kwargs["settings"]
    assert settings.host == "first.invalid" and settings.port == 7443
    assert settings.ca_cert == ca and settings.otp_code == code
    nas.files.delete_path.assert_awaited_once_with("/share/item")
    client.return_value.__aexit__.assert_awaited_once()


@pytest.mark.parametrize(
    ("args", "api", "expected"),
    [
        (_COMMANDS[0][0], "SYNO.FileStation.Delete", {"path": json.dumps(["/docs/архив [old]"])}),
        (_COMMANDS[1][0], "SYNO.Docker.Container", {"name": '"worker"', "force": "true"}),
        (
            _COMMANDS[2][0],
            "SYNO.DownloadStation.Task",
            {"id": "dbid_1,dbid_2", "force_complete": "true"},
        ),
    ],
)
def test_confirmed_request(
    network: AsyncMock, args: list[str], api: str, expected: dict[str, str]
) -> None:
    """Реальный клиент отправляет одну операцию с показанной целью и сохраняет JSON ответа."""
    secret = token_urlsafe()
    network.side_effect = [
        httpx.Response(200, json={"success": True, "data": {}}),
        httpx.Response(200, json={"success": True, "data": {"sid": secret}}),
        httpx.Response(200, json={"success": True, "data": {"done": True}}),
    ]
    env = {"SYNO_USER": "operator", "SYNO_PASSWORD": secret}
    result = runner.invoke(app, [*args, "-y", "--json"], env=env)
    assert result.exit_code == 0 and not result.stderr, result.output
    assert json.loads(result.stdout) == {"done": True}
    assert secret not in result.output
    requests = [call.args[0] for call in network.await_args_list]
    assert [request_params(req)["method"] for req in requests] == ["query", "login", "delete"]
    request = requests[-1]
    assert request.method == "POST" and request.url.host == "nas.invalid"
    params = request_params(request)
    assert params["api"] == api
    assert all(params[key] == value for key, value in expected.items())


@pytest.mark.parametrize("env", [{"SYNO_HOST": ""}, {"SYNO_PROFILE": "missing"}])
def test_unknown_destination_blocks_preview(network: AsyncMock, env: dict[str, str]) -> None:
    """Отсутствие настроек не подменяет цель и не приводит к обращению к NAS."""
    result = runner.invoke(app, ["docker", "rm", "web", "--dry-run", "-j"], env=env)
    assert result.exit_code == ExitCode.VALIDATION_ERROR and not result.stdout
    assert json.loads(result.stderr)["error"] == "ConfigurationError"
    network.assert_not_called()


def test_interactive_yes() -> None:
    """Подтверждение в терминале запускает удаление только показанного контейнера."""
    with (
        patch("syno_cli.commands.confirmation._can_prompt", return_value=True),
        patch("syno_cli.commands.connection.SynoDSM") as client,
    ):
        nas = client.return_value.__aenter__.return_value
        nas.docker.delete_container = AsyncMock(return_value={})
        result = runner.invoke(app, ["docker", "rm", "web"], input="y\n")
    assert result.exit_code == 0 and "Удалено" in result.stdout, result.output
    assert "Подтвердить удаление?" in result.stderr
    nas.docker.delete_container.assert_awaited_once_with("web", force=False)


async def test_sdk_refuses_conflicting_changes(network: AsyncMock) -> None:
    """SDK отклоняет операции с корнем, перенос в себя и совпадающее имя без входа."""
    async with SynoDSM(user="operator", password=token_urlsafe()) as nas:
        with pytest.raises(ConfigurationError):
            await nas.files.copy_or_move("/docs/a", "/volume1/docs/a/b", remove_src=True)
        with pytest.raises(ConfigurationError):
            await nas.files.start_copy_move("/volume1/docs/a", "/docs", overwrite=True)
        with pytest.raises(ConfigurationError):
            await nas.files.rename("/docs/a", "a")
        for root in ("/docs", "/volume1/docs", "/volumeUSB2/usbshare"):
            with pytest.raises(ConfigurationError):
                await nas.files.rename(root, "new")
            with pytest.raises(ConfigurationError):
                await nas.files.start_copy_move(root, "/archive", remove_src=True)
    network.assert_not_called()
