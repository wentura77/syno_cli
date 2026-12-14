"""Проверка смены реквизитов и отказов локальных хранилищ без реального NAS."""

import json
from pathlib import Path
from secrets import token_urlsafe
from unittest.mock import Mock, patch

import keyring
import pytest
from keyring.backends.null import Keyring as NullKeyring
from keyring.errors import KeyringError
from typer.testing import CliRunner

from syno_cli import ExitCode, ProfileStore, SynoSettings
from syno_cli.commands.main import app
from syno_cli.credential_storage import KEYRING_AUTH_ACCOUNT, KEYRING_AUTH_SERVICE, get_credentials
from syno_cli.session_storage import EncryptedFileStorage, KeyringStorage

runner = CliRunner()
_STORE = ["auth", "store", "-u", "operator", "--password-stdin", "-j"]
_CLEAR = ["auth", "clear", "-j"]
_STATUS = ["auth", "status", "-j"]
_PASSWORD = (KEYRING_AUTH_SERVICE, KEYRING_AUTH_ACCOUNT)
_SID = ("syno_cli", "dsm_session")


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SynoSettings:
    """Изолирует оба стандартных пути и отключает чтение внешних конфигов."""
    monkeypatch.setitem(SynoSettings.model_config, "env_file", ())
    config = SynoSettings(
        credentials_file=tmp_path / "password.enc",
        session_file=tmp_path / "session.enc",
        session_backend="file",
    )
    monkeypatch.setattr("syno_cli.commands.auth_cmd.SynoSettings", lambda: config)
    return config


@pytest.mark.parametrize("backend", ["keyring", "auto"])
def test_default_uses_configured_keyring(
    settings: SynoSettings, ring: dict[tuple[str, str], str], backend: str
) -> None:
    """При сохранении без --backend CLI учитывает настройки и сбрасывает старый SID."""
    settings.session_backend = "auto" if backend == "auto" else "keyring"
    KeyringStorage().save({"sid": token_urlsafe()})
    secret = token_urlsafe()
    stored = runner.invoke(app, _STORE, input=secret)
    assert stored.exit_code == 0 and not stored.stderr and secret not in stored.output
    assert set(ring) == {_PASSWORD}
    assert not settings.credentials_file.exists()
    assert get_credentials(backend, settings.credentials_file) == ("operator", secret)
    assert json.loads(runner.invoke(app, _STATUS).stdout)["has_credentials"] is True
    KeyringStorage().save({"sid": token_urlsafe()})
    for _ in range(2):
        cleared = runner.invoke(app, _CLEAR)
        assert cleared.exit_code == 0 and json.loads(cleared.stdout)["cleared"]
        assert not ring


def test_file_rotation(settings: SynoSettings) -> None:
    """Смена пароля без смены имени пользователя исключает повторное использование SID."""
    EncryptedFileStorage(settings.session_file).save({"sid": token_urlsafe()})
    stored = runner.invoke(app, _STORE, input=token_urlsafe())
    assert stored.exit_code == 0 and settings.credentials_file.exists()
    assert not settings.session_file.exists()


def test_refuse_unrelated_session_path(settings: SynoSettings) -> None:
    """Ошибочное указание файла в конфигурации не должно уничтожить его при смене пароля."""
    settings.session_file.write_bytes(b"unrelated")
    result = runner.invoke(app, _STORE, input=token_urlsafe())
    assert result.exit_code == ExitCode.VALIDATION_ERROR and not result.stdout
    assert settings.session_file.read_bytes() == b"unrelated"
    assert not settings.credentials_file.exists()


def test_auto_without_keyring(settings: SynoSettings) -> None:
    """Отключённое хранилище в режиме auto оставляет рабочим файловый вариант."""
    settings.session_backend = "auto"
    with patch.object(keyring, "get_keyring", return_value=Mock(spec=NullKeyring)):
        result = runner.invoke(app, _STORE, input=token_urlsafe())
        assert result.exit_code == 0 and settings.credentials_file.exists()
        assert runner.invoke(app, _CLEAR).exit_code == 0
    assert not settings.credentials_file.exists()


@pytest.mark.parametrize("args", [_STORE, _CLEAR, _STATUS])
def test_unavailable_keyring(
    settings: SynoSettings, args: list[str], ring: dict[tuple[str, str], str]
) -> None:
    """Сбой службы не подменяется успешным ответом или незаметным переходом к файлу."""
    settings.session_backend = "keyring"
    secret = token_urlsafe()
    with patch.object(keyring, "get_password", side_effect=KeyringError(secret)):
        result = runner.invoke(app, args, input=secret)
    assert result.exit_code == ExitCode.VALIDATION_ERROR and not result.stdout
    assert json.loads(result.stderr)["error"] == "ConfigurationError"
    assert secret not in result.output and not settings.credentials_file.exists()


def test_silent_write(settings: SynoSettings, ring: dict[tuple[str, str], str]) -> None:
    """Неподтверждённая запись в системное хранилище должна завершиться ошибкой."""
    settings.session_backend = "keyring"
    with patch.object(keyring, "set_password"):
        result = runner.invoke(app, [*_STORE, "--backend", "keyring"], input=token_urlsafe())
    assert result.exit_code == 3 and not result.stdout
    assert not ring and not settings.credentials_file.exists()


@pytest.mark.parametrize("entry", [_PASSWORD, _SID])
def test_silent_delete(
    settings: SynoSettings, ring: dict[tuple[str, str], str], entry: tuple[str, str]
) -> None:
    """Молчаливый отказ удаления пароля или SID обнаруживается повторным чтением."""
    settings.session_backend = "keyring"
    secret = token_urlsafe()
    ring[entry] = secret
    with patch.object(keyring, "delete_password"):
        result = runner.invoke(app, _CLEAR)
    assert result.exit_code == 3 and not result.stdout and secret not in result.stderr
    assert json.loads(result.stderr)["error"] == "ConfigurationError"
    assert runner.invoke(app, _CLEAR).exit_code == 0 and not ring


def test_file_delete_error(settings: SynoSettings, ring: dict[tuple[str, str], str]) -> None:
    """Ошибку удаления файла получает вызывающий скрипт без раскрытия пути."""
    settings.credentials_file.mkdir()
    result = runner.invoke(app, _CLEAR)
    assert result.exit_code == ExitCode.NETWORK_ERROR and not result.stdout
    assert json.loads(result.stderr)["error"] == "NetworkError"
    assert str(settings.credentials_file) not in result.output


def test_bad_password_status(settings: SynoSettings) -> None:
    """Отсутствие файла отличается от невозможности прочитать существующую запись."""
    assert json.loads(runner.invoke(app, _STATUS).stdout)["has_credentials"] is False
    secret = token_urlsafe()
    settings.credentials_file.write_text(secret, encoding="utf-8")
    result = runner.invoke(app, _STATUS)
    assert result.exit_code == 3 and not result.stdout and secret not in result.output
    assert json.loads(result.stderr)["error"] == "ConfigurationError"


def test_failed_profile_removal_preserves_selection(ring: dict[tuple[str, str], str]) -> None:
    """При неподтверждённом удалении имя и конфигурация остаются для повтора."""
    store = ProfileStore()
    store.create("lab", "lab.invalid", 5001, "keyring", None)
    store.select("lab")
    assert runner.invoke(app, _STORE, input=token_urlsafe()).exit_code == 0
    with patch.object(keyring, "delete_password"):
        result = runner.invoke(app, ["profile", "remove", "lab", "-y", "-j"])
    assert result.exit_code == 3 and not result.stdout and ring
    assert store.active() == "lab" and store.names() == ["lab"]


@pytest.mark.parametrize("args", [_STORE, _CLEAR, _STATUS])
def test_keyring_init_error_is_not_an_empty_store(settings: SynoSettings, args: list[str]) -> None:
    """Неожиданная ошибка инициализации в auto не разрешает скрытое сохранение в файл."""
    settings.session_backend = "auto"
    secret = token_urlsafe()
    with patch.object(keyring, "get_keyring", side_effect=RuntimeError(secret)):
        result = runner.invoke(app, args, input=secret)
    assert result.exit_code == 3 and not result.stdout
    assert secret not in result.stderr and not settings.credentials_file.exists()


def test_clear_after_switch_to_file(
    settings: SynoSettings, ring: dict[tuple[str, str], str]
) -> None:
    """Очистка default удаляет и прежнюю пару ключей после смены хранилища."""
    ring[_PASSWORD] = token_urlsafe()
    ring[_SID] = token_urlsafe()
    settings.session_file.touch()
    settings.credentials_file.touch()
    result = runner.invoke(app, _CLEAR)
    assert result.exit_code == 0 and not ring
    assert not settings.credentials_file.exists() and not settings.session_file.exists()


def test_explicit_disabled_keyring(settings: SynoSettings) -> None:
    """Явный выбор отключённого keyring не допускает сохранения в файл."""
    settings.session_backend = "keyring"
    with patch.object(keyring, "get_keyring", return_value=Mock(spec=NullKeyring)):
        result = runner.invoke(app, _STORE, input=token_urlsafe())
    assert result.exit_code == 3 and not settings.credentials_file.exists()


def test_write_error_is_sanitized(settings: SynoSettings, ring: dict[tuple[str, str], str]) -> None:
    """Ошибка плагина с секретом не должна попасть в JSON или журнал."""
    settings.session_backend = "keyring"
    secret = token_urlsafe()
    with patch.object(keyring, "set_password", side_effect=RuntimeError(secret)):
        result = runner.invoke(app, _STORE, input=secret)
    assert result.exit_code == 3 and not result.stdout and not ring
    assert (
        secret not in result.stderr and json.loads(result.stderr)["error"] == "ConfigurationError"
    )


def test_invalid_backend_preserves_session(settings: SynoSettings) -> None:
    """Проверка имени хранилища выполняется раньше сброса кэша."""
    EncryptedFileStorage(settings.session_file).save({"sid": token_urlsafe()})
    result = runner.invoke(app, [*_STORE, "--backend", "invalid"], input=token_urlsafe())
    assert result.exit_code == 3 and settings.session_file.exists()


def test_oversized_password_file(settings: SynoSettings) -> None:
    """Проверка статуса ограничивает размер входных данных до расшифровки."""
    with settings.credentials_file.open("wb") as stream:
        stream.truncate(2 * 1024 * 1024)
    result = runner.invoke(app, _STATUS)
    assert result.exit_code == 3 and not result.stdout
    assert "размер" in json.loads(result.stderr)["detail"]
