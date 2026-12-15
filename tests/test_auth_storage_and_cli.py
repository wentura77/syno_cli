"""Тесты фолбэка хранилищ учетных данных и CLI-команд управления аутентификацией."""

from pathlib import Path
from secrets import token_urlsafe
from unittest.mock import patch

import keyring
import pytest
from keyring.errors import KeyringError
from typer.testing import CliRunner

from syno_cli.commands.main import app
from syno_cli.config import SynoSettings
from syno_cli.constants import ExitCode
from syno_cli.credential_storage import (
    KEYRING_AUTH_ACCOUNT,
    KEYRING_AUTH_SERVICE,
    get_credentials,
    load_credentials_from_file,
    save_credentials_to_file,
)
from syno_cli.session_storage import EncryptedFileStorage

runner = CliRunner()


# ---------------------------------------------------------------------------
# 1. Тестирование Keyring Fallback на EncryptedFileStorage
# ---------------------------------------------------------------------------


def test_keyring_fallback_on_headless_environment(tmp_path: Path) -> None:
    """Проверяет переход на EncryptedFileStorage, если keyring недоступен в системе."""
    cred_file = tmp_path / "credentials.enc"
    save_credentials_to_file("backup_user", "SecurePass2026!", cred_file)

    # Эмулируем окружение без SecretService / D-Bus (is_keyring_available -> False)
    with patch("syno_cli.credential_storage.is_keyring_available", return_value=False):
        creds = get_credentials(backend="auto", file_path=cred_file)
        assert creds is not None
        assert creds == ("backup_user", "SecurePass2026!")


@pytest.mark.parametrize("operation", ["get_keyring", "get_password"])
def test_keyring_failure_blocks_file(
    tmp_path: Path,
    ring: dict[tuple[str, str], str],
    operation: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Сбой службы не разрешает читать старый пароль из файла или выводить детали ошибки."""
    secret = token_urlsafe()
    caplog.set_level("DEBUG")
    with (
        patch.object(keyring, operation, side_effect=KeyringError(secret)),
        patch("syno_cli.credential_storage.read_private") as read_file,
    ):
        assert get_credentials("auto", tmp_path / "credentials") is None
        read_file.assert_not_called()
    assert secret not in caplog.text


@pytest.mark.parametrize(
    "raw", ["", "invalid", '{"user":"u","password":"p","profile_key":"other"}']
)
def test_invalid_keyring_blocks_file(
    tmp_path: Path, ring: dict[tuple[str, str], str], raw: str
) -> None:
    """Повреждённая или чужая запись не разрешает подмену пароля локальной копией."""
    path = tmp_path / "credentials"
    save_credentials_to_file("previous", token_urlsafe(), path)
    ring[KEYRING_AUTH_SERVICE, KEYRING_AUTH_ACCOUNT] = raw
    assert get_credentials("auto", path) is None
    assert get_credentials("file", path) is not None


def test_keyring_fallback_when_absent(tmp_path: Path, ring: dict[tuple[str, str], str]) -> None:
    """Если запись отсутствует, режим auto по-прежнему использует файл."""
    path = tmp_path / "credentials"
    secret = token_urlsafe()
    save_credentials_to_file("operator", secret, path)
    assert get_credentials("auto", path) == ("operator", secret)
    assert get_credentials("keyring", path) is None
    assert get_credentials("unknown", path) is None


# ---------------------------------------------------------------------------
# 2. Тестирование CLI-команд syno auth (store, status, clear)
# ---------------------------------------------------------------------------


def test_cli_auth_store_file_backend(tmp_path: Path) -> None:
    """Проверяет команду 'syno auth store --backend file' и создание зашифрованного файла."""
    cred_file = tmp_path / "cli_creds.enc"

    with patch("syno_cli.commands.auth_cmd.SynoSettings") as settings_factory:
        settings_factory.return_value = SynoSettings(
            credentials_file=cred_file,
            session_file=tmp_path / "session.enc",
            session_backend="file",
        )

        result = runner.invoke(
            app,
            [
                "auth",
                "store",
                "--user",
                "syno_admin",
                "--password",
                "CmdPassword!2026",
                "--backend",
                "file",
            ],
        )

        assert result.exit_code == ExitCode.SUCCESS
        assert "Учетные данные зашифрованы" in result.stdout
        assert cred_file.exists()

        # Проверка расшифровки сохраненного файла
        loaded = load_credentials_from_file(cred_file)
        assert loaded == ("syno_admin", "CmdPassword!2026")


def test_cli_auth_status_display(tmp_path: Path) -> None:
    """Проверяет вывод путей конфигурации и кэша в команде 'syno auth status'."""
    cred_file = tmp_path / "status_creds.enc"
    session_file = tmp_path / "session.json"
    save_credentials_to_file("status_user", "StatusPass!1", cred_file)

    with patch("syno_cli.commands.auth_cmd.SynoSettings") as settings_factory:
        mock_settings = settings_factory.return_value
        mock_settings.profile_key = None
        mock_settings.base_url = "https://192.168.1.50:5001"
        mock_settings.user = "status_user"
        mock_settings.session_backend = "file"
        mock_settings.credentials_file = cred_file
        mock_settings.session_file = session_file

        result = runner.invoke(app, ["auth", "status"])
        assert result.exit_code == ExitCode.SUCCESS
        assert "Адрес NAS:" in result.stdout
        assert "192.168.1.50:5001" in result.stdout
        assert "Загружен из защищенного хранилища" in result.stdout


def test_cli_auth_clear_removes_artifacts(tmp_path: Path, ring: dict[tuple[str, str], str]) -> None:
    """Проверяет удаление зашифрованных файлов учетных данных и кэша сессии через 'syno auth clear'."""
    cred_file = tmp_path / "to_delete.enc"
    session_file = tmp_path / "session_to_delete.json"
    save_credentials_to_file("cleanup_user", "Pass!999", cred_file)
    EncryptedFileStorage(session_file).save({"sid": "old_sid"})

    assert cred_file.exists()
    assert session_file.exists()

    with (
        patch("syno_cli.commands.auth_cmd.SynoSettings") as settings_factory,
        patch("keyring.delete_password", wraps=keyring.delete_password) as delete,
    ):
        ring[KEYRING_AUTH_SERVICE, KEYRING_AUTH_ACCOUNT] = "existing"
        mock_settings = settings_factory.return_value
        mock_settings.profile_key = None
        mock_settings.credentials_file = cred_file
        mock_settings.session_file = session_file
        mock_settings.session_backend = "file"

        result = runner.invoke(app, ["auth", "clear"])
        assert result.exit_code == ExitCode.SUCCESS
        assert "полностью удалены" in result.stdout
        delete.assert_called_once()
        assert not cred_file.exists()
        assert not session_file.exists()
