"""Создание config.env для default в изолированных каталогах."""

import json
import os
from pathlib import Path
from secrets import token_urlsafe
from unittest.mock import patch

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from syno_cli import ConfigurationError, ExitCode, SynoSettings
from syno_cli.commands.main import app
from syno_cli.config_file import create_config_file

_INIT = ["--profile", "default", "--non-interactive", "init", "--host", "nas.invalid", "-j"]


@pytest.fixture
def target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Изолирует CLI от пользовательского config.env и текущего каталога."""
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "settings" / "config.env"
    monkeypatch.setitem(SynoSettings.model_config, "env_file", (path, tmp_path / ".env"))
    monkeypatch.setattr("syno_cli.commands.auth_cmd.USER_CONFIG_FILE", path)
    return path


@pytest.mark.parametrize("source", ["environment", "dotenv"])
def test_init_uses_only_explicit_settings(target: Path, source: str) -> None:
    """Некорректные значения в окружении и локальном файле не попадают в новый конфиг."""
    secret = token_urlsafe()
    env = {"SYNO_HOST": "other.invalid", "SYNO_SECURE": "invalid", "SYNO_PASSWORD": secret}
    if source == "dotenv":
        Path(".env").write_bytes(b"\xff")
        env = {}
    result = CliRunner().invoke(app, _INIT, env=env)
    assert result.exit_code == ExitCode.SUCCESS and not result.stderr
    assert json.loads(result.stdout) == {"created": "default"}
    assert target.read_bytes() == b"SYNO_HOST=nas.invalid\nSYNO_PORT=5001\nSYNO_SECURE=true\n"
    assert secret not in result.output


@pytest.mark.parametrize(
    "host, port",
    [("   ", 5001), ("nas\nSYNO_USER=x", 5001), ("nas", 0), ("nas", 65536), ("nas", True)],
)
def test_bad_input_leaves_no_config(target: Path, host: str, port: int) -> None:
    """Ошибочные аргументы отклоняются до создания каталога."""
    with pytest.raises((ConfigurationError, ValidationError)):
        create_config_file(target, host, port)
    assert not target.parent.exists()


def test_failed_publication_allows_retry(target: Path) -> None:
    """Сбой после записи временного файла не оставляет ни его, ни неполного config.env."""
    operation = "rename" if os.name == "nt" else "hardlink_to"
    with patch.object(Path, operation, side_effect=PermissionError(str(target))):
        result = CliRunner().invoke(app, _INIT)
    assert result.exit_code == ExitCode.NETWORK_ERROR and not result.stdout
    assert str(target) not in result.stderr and not list(target.parent.iterdir())
    create_config_file(target, "::1", 8443)
    assert target.read_bytes() == b"SYNO_HOST=[::1]\nSYNO_PORT=8443\nSYNO_SECURE=true\n"
    if os.name == "posix":
        assert target.parent.stat().st_mode & 0o777 == 0o700
        assert target.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("exists", [False, True])
def test_config_symlink_is_preserved(target: Path, exists: bool) -> None:
    """Ссылка, включая висячую, не разрешает создание файла в другом месте."""
    target.parent.mkdir()
    other = target.with_suffix(".other")
    if exists:
        other.write_bytes(b"previous")
    try:
        target.symlink_to(other)
    except OSError:
        pytest.skip("ОС запрещает создание символических ссылок")
    with pytest.raises(ConfigurationError):
        create_config_file(target, "example.invalid", 5001)
    assert target.is_symlink() and other.exists() == exists
    if exists:
        assert other.read_bytes() == b"previous"


def test_invalid_existing_config_is_not_parsed(target: Path) -> None:
    """При повторном init повреждённый конфиг сохраняется и не участвует в валидации."""
    target.parent.mkdir()
    target.write_bytes(b"\xff")
    result = CliRunner().invoke(app, _INIT)
    assert result.exit_code == ExitCode.VALIDATION_ERROR and not result.stdout
    assert "уже существует" in json.loads(result.stderr)["detail"]
    assert target.read_bytes() == b"\xff"


def test_competing_init_preserves_winner(target: Path) -> None:
    """Если другой процесс успел первым, готовый файл остаётся без изменений."""
    from syno_cli.private_files import FileVersion, write_version

    def publish_after_competitor(
        path: Path, content: str, expected: FileVersion | None
    ) -> FileVersion:
        write_version(path, "SYNO_HOST=first.invalid\n", expected=None)
        return write_version(path, content, expected)

    with patch("syno_cli.config_file.write_version", side_effect=publish_after_competitor):
        result = CliRunner().invoke(app, _INIT)
    assert result.exit_code == ExitCode.VALIDATION_ERROR and not result.stdout
    assert target.read_bytes() == b"SYNO_HOST=first.invalid\n"
    assert list(target.parent.iterdir()) == [target]
