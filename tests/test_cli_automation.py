"""Контракт ввода и вывода CLI для сценариев автоматизации без реального NAS."""

import json
from pathlib import Path
from secrets import token_urlsafe
from unittest.mock import AsyncMock, patch

import pytest
from typer.testing import CliRunner

from syno_cli.commands.inputs import credentials
from syno_cli.commands.main import app
from syno_cli.constants import DEFAULT_HTTPS_PORT, ExitCode
from syno_cli.credential_storage import get_credentials
from syno_cli.exceptions import ConfigurationError, DsmAuthError
from syno_cli.profiles import ProfileStore

runner = CliRunner()
_AUTOMATION = ["--non-interactive", "--output", "json"]
_STORE = ["auth", "store", "--user", "operator", "--password-stdin"]


def test_output_formats() -> None:
    """Сравнивает JSON и JSONL, включая переносы в данных и пустой ответ."""
    rows = [{"name": "сервис\nweb", "ports": [80, 443]}, {"name": "demo"}]
    with (
        patch("syno_cli.commands.connection.SynoDSM") as client,
        patch("syno_cli.commands.common.console.status") as spinner,
    ):
        docker = client.return_value.__aenter__.return_value.docker
        docker.list_containers = AsyncMock(return_value=rows)
        legacy = runner.invoke(app, ["docker", "ps", "-j"])
        document = runner.invoke(app, ["--output", "json", "docker", "ps"])
        lines = runner.invoke(app, ["--output", "jsonl", "docker", "ps", "--json"])
        docker.list_containers.return_value = []
        empty = runner.invoke(app, ["--output", "jsonl", "docker", "ps"])
    for result in (legacy, document, lines, empty):
        assert result.exit_code == 0 and not result.stderr, result.output
    assert document.stdout == legacy.stdout and json.loads(document.stdout) == rows
    assert [json.loads(row) for row in lines.stdout.splitlines()] == rows
    assert "сервис" in lines.stdout and lines.stdout.endswith("\n")
    assert empty.stdout == ""
    spinner.assert_not_called()


def test_jsonl_error_and_context_reset() -> None:
    """Ошибка DSM остаётся в stderr. Следующая команда возвращается к тексту."""
    with patch("syno_cli.commands.connection.SynoDSM") as client:
        core = client.return_value.__aenter__.return_value.core
        core.get_system_info = AsyncMock(side_effect=DsmAuthError(400, "SYNO.API.Auth"))
        result = runner.invoke(app, ["--output", "jsonl", "status"])
    assert result.exit_code == ExitCode.AUTH_ERROR and not result.stdout
    assert len(result.stderr.splitlines()) == 1
    assert json.loads(result.stderr)["code"] == 400
    assert runner.invoke(app, ["profile", "current"]).stdout == "default\n"


def test_transfer_without_progress_bar(tmp_path: Path) -> None:
    """Глобальный формат отключает индикаторы до начала передачи."""
    path = tmp_path / "report.txt"
    path.touch()
    with (
        patch("syno_cli.commands.files_cmd._create_transfer_progress") as progress,
        patch("syno_cli.commands.connection.SynoDSM") as client,
    ):
        files = client.return_value.__aenter__.return_value.files
        files.upload_file = AsyncMock(return_value={"name": path.name})
        result = runner.invoke(app, ["--output", "jsonl", "files", "upload", str(path), "/docs"])
    assert result.exit_code == 0 and json.loads(result.stdout) == {"name": path.name}
    progress.assert_not_called()


@pytest.mark.parametrize(
    "args",
    [
        ["init"],
        ["auth", "store"],
        ["auth", "store", "-u", "operator"],
        ["--otp", "status"],
        ["--otp", "health"],
        ["files", "share", "create", "/docs/report", "--password", "--yes"],
        ["docker", "rm", "web"],
        ["profile", "remove", "lab"],
    ],
)
@pytest.mark.parametrize("output", [[], ["--output", "jsonl"]])
def test_no_prompts_or_client(args: list[str], output: list[str]) -> None:
    """Даже при подключённом терминале скрипт не читает ответы и не создаёт клиент."""
    with (
        patch("syno_cli.commands.confirmation._can_prompt", return_value=True),
        patch("syno_cli.commands.connection.SynoDSM") as client,
        patch("typer.prompt") as prompt,
        patch("typer.confirm") as confirm,
    ):
        result = runner.invoke(
            app,
            ["--non-interactive", *output, *args],
            env={"SYNO_HOST": "nas.invalid"},
            input="y\n",
        )
    for mock in (prompt, confirm, client):
        mock.assert_not_called()
    assert result.exit_code == ExitCode.VALIDATION_ERROR and not result.stdout, result.output
    if output:
        assert json.loads(result.stderr)["error"] == "ConfigurationError"


def test_jsonl_requires_confirmation_and_preserves_preview() -> None:
    """JSONL не разрешает удаление. Предпросмотр с OTP обходится без ввода."""
    args = ["--output", "jsonl", "docker", "rm", "web"]
    env = {"SYNO_HOST": "nas.invalid"}
    with (
        patch("syno_cli.commands.confirmation._can_prompt", return_value=True),
        patch("syno_cli.commands.connection.SynoDSM") as client,
        patch("typer.confirm") as confirm,
    ):
        denied = runner.invoke(app, args, env=env)
        preview = runner.invoke(app, ["--non-interactive", "--otp", *args, "--dry-run"], env=env)
    confirm.assert_not_called()
    client.assert_not_called()
    assert denied.exit_code == 3 and "--yes" in json.loads(denied.stderr)["detail"]
    assert preview.exit_code == 0 and not preview.stderr
    assert json.loads(preview.stdout)["dry_run"] is True


def test_local_commands_json() -> None:
    """Создание, выбор и удаление профиля возвращают данные без пояснений Rich."""
    for args, expected in [
        (["profile", "add", "lab", "--host", "nas.invalid"], {"created": "lab"}),
        (["profile", "use", "lab"], {"selected": "lab"}),
        (["profile", "current"], {"selected": "lab"}),
        (["profile", "list"], {"selected": "lab", "profiles": ["default", "lab"]}),
        (["profile", "remove", "lab", "-y"], {"removed": "lab"}),
        (["profile", "current"], {"selected": "default"}),
    ]:
        result = runner.invoke(app, [*args, "-j"])
        assert result.exit_code == 0 and not result.stderr, result.output
        assert json.loads(result.stdout) == expected


def test_stdin_password_lifecycle() -> None:
    """Проверяет пробелы, UTF-8, CRLF и отсутствие секретов в результатах команд."""
    flags = [*_AUTOMATION, "--profile", "lab"]
    password = f"  пароль-{token_urlsafe()}  "
    created = runner.invoke(app, [*flags, "init", "--host", "nas.invalid"])
    assert json.loads(created.stdout) == {"created": "lab"}
    config = ProfileStore().settings("lab")
    assert config.port == DEFAULT_HTTPS_PORT
    stored = runner.invoke(app, [*flags, *_STORE], input=password + "\r\n")
    assert json.loads(stored.stdout) == {"profile": "lab", "stored": True}
    assert get_credentials("file", config.credentials_file, profile_key=config.profile_key) == (
        "operator",
        password,
    )
    status = runner.invoke(app, [*flags, "auth", "status"])
    assert json.loads(status.stdout) == {
        "profile": "lab",
        "server": config.base_url,
        "backend": "file",
        "has_credentials": True,
    }
    cleared = runner.invoke(app, [*flags, "auth", "clear"])
    assert json.loads(cleared.stdout) == {"profile": "lab", "cleared": True}
    assert not config.credentials_file.exists()
    for result in (created, stored, status, cleared):
        assert result.exit_code == 0 and not result.stderr
        assert password.strip() not in result.output and "operator" not in result.output


@pytest.mark.parametrize(
    "payload",
    [b"", b"\n", b"secret\nnext", b"secret\x00", b"secret\xff", b"secret" * 11000],
)
def test_invalid_stdin(payload: bytes) -> None:
    """Повреждённые или слишком большие данные не перезаписывают пароль."""
    with patch("syno_cli.profile_access.prepare_credential_write") as save:
        result = runner.invoke(app, [*_AUTOMATION, *_STORE], input=payload)
    save.assert_not_called()
    assert result.exit_code == 3 and not result.stdout, result.output
    assert "secret" not in result.stderr
    assert json.loads(result.stderr)["error"] == "ConfigurationError"


@pytest.mark.parametrize("extra", [["--password", "private"], []])
def test_stdin_requires_unambiguous_input(extra: list[str]) -> None:
    """Без логина или при двух источниках пароля CLI отклоняет ввод до чтения."""
    args = _STORE if extra else ["auth", "store", "--password-stdin"]
    with patch("syno_cli.commands.inputs._stdin_password") as read:
        result = runner.invoke(app, [*args, *extra, "--json"], input="private")
    read.assert_not_called()
    assert result.exit_code == 3 and "private" not in result.output
    assert json.loads(result.stderr)["error"] == "ConfigurationError"


def test_stdin_refuses_terminal() -> None:
    """Исключает видимый ввод пароля в терминале через --password-stdin."""
    with patch("syno_cli.commands.inputs.sys.stdin") as stream:
        stream.isatty.return_value = True
        with pytest.raises(ConfigurationError, match="stdin"):
            credentials("operator", None, True, False)
        stream.buffer.read.assert_not_called()


def test_stdin_default_profile(tmp_path: Path) -> None:
    """Пароль из файла без перевода строки доступен и в стандартном профиле."""
    secret = token_urlsafe()
    path = tmp_path / "credentials.enc"
    env = {
        "SYNO_CREDENTIALS_FILE": str(path),
        "SYNO_SESSION_BACKEND": "file",
        "SYNO_SESSION_FILE": str(tmp_path / "session.enc"),
    }
    result = runner.invoke(app, _STORE, input=secret, env=env)
    assert result.exit_code == 0 and secret not in result.output
    assert get_credentials("file", path) == ("operator", secret)
    status = runner.invoke(app, ["auth", "status", "--json"], env=env)
    assert json.loads(status.stdout)["has_credentials"] is True
    assert secret not in status.output and "operator" not in status.output
