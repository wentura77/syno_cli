"""Проверки изоляции и отказов хранилищ без обращения к системному keyring."""

import json
import logging
from pathlib import Path
from secrets import token_urlsafe
from unittest.mock import patch

import pytest
from keyring.errors import KeyringError
from typer.testing import CliRunner

from syno_cli import credential_storage as credentials
from syno_cli import session_storage as sessions
from syno_cli.commands.main import app


def test_keyring_credentials(tmp_path: Path, ring: dict[tuple[str, str], str]) -> None:
    """CLI записывает секрет в выбранное хранилище, SDK читает его без файла."""
    secret = token_urlsafe()
    path = tmp_path / "creds.enc"
    result = CliRunner().invoke(
        app,
        ["auth", "store", "-u", "tester", "--backend", "keyring"],
        input=f"{secret}\n{secret}\n",
        env={
            "SYNO_SESSION_FILE": str(tmp_path / "session.enc"),
            "SYNO_CREDENTIALS_FILE": str(path),
        },
    )
    assert result.exit_code == 0
    assert secret not in result.output
    assert set(ring) == {(credentials.KEYRING_AUTH_SERVICE, credentials.KEYRING_AUTH_ACCOUNT)}
    for mode in ("keyring", "auto"):
        assert credentials.get_credentials(mode, path) == ("tester", secret)
    assert not path.exists()


@pytest.mark.parametrize("value", [None, "invalid", "[]"])
def test_unusable_keyring_data(value: str | None) -> None:
    """Отсутствующие или повреждённые записи не становятся учетными данными."""
    with patch("syno_cli.session_storage.keyring.get_password", return_value=value):
        assert credentials.load_credentials_from_keyring() is None
        assert sessions.KeyringStorage().load() == {}


def test_keyring_session(tmp_path: Path) -> None:
    """Проверяет ключ записи сессии, сериализацию и удаление."""
    storage = sessions.get_session_storage("keyring", tmp_path / "cache", service_name="test")
    data = {"sid": token_urlsafe()}
    with patch("syno_cli.session_storage.keyring.set_password") as save:
        storage.save({})
        save.assert_not_called()
        storage.save(data)
        save.assert_called_once_with("test", "dsm_session", json.dumps(data))
    with patch(
        "syno_cli.session_storage.keyring.get_password", return_value=json.dumps(data)
    ) as load:
        assert storage.load() == data
        load.assert_called_once_with("test", "dsm_session")
    with patch("syno_cli.session_storage.keyring.delete_password") as clear:
        storage.clear()
        clear.assert_called_once_with("test", "dsm_session")


def test_keyring_failures_hide_sensitive_details(caplog: pytest.LogCaptureFixture) -> None:
    """Исключения системной связки не раскрывают секреты при чтении и записи."""
    secret = token_urlsafe()
    storage = sessions.KeyringStorage()
    caplog.set_level(logging.DEBUG)
    with (
        patch("syno_cli.session_storage.keyring.get_password", side_effect=KeyringError(secret)),
        patch("syno_cli.session_storage.keyring.set_password", side_effect=KeyringError(secret)),
    ):
        assert storage.load() == {}
        assert credentials.load_credentials_from_keyring() is None
        with pytest.raises(KeyringError) as caught:
            storage.save({"sid": secret})
    assert secret not in str(caught.value) + caplog.text


def test_auto_backend_selection(tmp_path: Path) -> None:
    """При отказе keyring режим auto может использовать локальный файл."""
    path = tmp_path / "cache"
    with patch("syno_cli.session_storage.keyring.get_keyring", side_effect=KeyringError()):
        assert isinstance(sessions.get_session_storage("auto", path), sessions.EncryptedFileStorage)
    with patch(
        "syno_cli.session_storage.keyring.get_keyring", return_value=sessions.KeyringStorage()
    ):
        assert isinstance(sessions.get_session_storage("auto", path), sessions.KeyringStorage)


@pytest.mark.parametrize("content", ["", "damaged"])
def test_invalid_credential_file(tmp_path: Path, content: str) -> None:
    """Повреждённый или пустой файл не даёт действующих реквизитов."""
    path = tmp_path / "credentials.enc"
    path.write_text(content, encoding="utf-8")
    assert credentials.get_credentials("file", path) is None


def test_invalid_session_file(tmp_path: Path) -> None:
    """Проверяет отсутствие записи для пустой сессии и обработку испорченного JSON."""
    path = tmp_path / "session"
    storage = sessions.EncryptedFileStorage(path)
    storage.save({})
    assert not path.exists()
    path.touch()
    assert storage.load() == {}
    damaged = sessions.get_host_cipher().encrypt(b"invalid")
    path.write_bytes(damaged)
    assert storage.load() == {}
    assert path.read_bytes() == damaged


@pytest.mark.parametrize("output", [b' "IOPlatformUUID" = "uuid"', b"", None])
def test_macos_fingerprint(output: bytes | None) -> None:
    """Проверяет получение UUID и резервный идентификатор при недоступном ioreg."""
    with (
        patch("syno_cli.session_storage.platform.system", return_value="Darwin"),
        patch("syno_cli.session_storage.platform.node", return_value="host"),
        patch("syno_cli.session_storage.platform.machine", return_value="arm"),
        patch("syno_cli.session_storage.getpass.getuser", return_value="tester"),
        patch(
            "syno_cli.session_storage.subprocess.check_output",
            return_value=output,
            side_effect=OSError() if output is None else None,
        ),
    ):
        expected = b"uuid" if output else b"host-arm"
        assert sessions.get_machine_fingerprint() == expected + b":tester:Darwin"


def test_linux_fingerprint(tmp_path: Path) -> None:
    """Проверяет переход к следующему machine-id для пустых и недоступных файлов."""
    empty = tmp_path / "empty"
    empty.touch()
    valid = tmp_path / "valid"
    valid.write_text("test-id\n")
    paths = (tmp_path / "missing", empty, tmp_path, valid)
    with (
        patch.object(sessions, "_LINUX_MACHINE_ID_PATHS", paths),
        patch("syno_cli.session_storage.platform.system", return_value="Linux"),
        patch("syno_cli.session_storage.getpass.getuser", return_value="tester"),
    ):
        assert sessions.get_machine_fingerprint() == b"test-id:tester:Linux"


def test_session_access_denied(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Временный отказ доступа не уничтожает сессию и не раскрывает детали ОС."""
    path = tmp_path / "session"
    storage = sessions.EncryptedFileStorage(path)
    storage.save({"sid": "original"})
    detail = token_urlsafe()
    with patch.object(sessions, "read_private", side_effect=PermissionError(detail)):
        assert storage.load() == {}
        storage.save({"sid": "replacement"})
        storage.clear()
    assert detail not in caplog.text
    assert storage.load() == {"sid": "original"}


def test_session_file_limits(tmp_path: Path) -> None:
    """Лимит учитывает шифрование, пропускает точную границу и защищает старый файл."""
    path = tmp_path / "session"
    storage = sessions.EncryptedFileStorage(path)
    storage.save({"sid": "original"})
    original = path.read_bytes()
    with patch.object(sessions, "_MAX_SESSION_BYTES", len(original)):
        assert storage.load() == {"sid": "original"}
        storage.save({"sid": token_urlsafe(len(original))})
        assert path.read_bytes() == original
    with (
        patch.object(sessions, "_MAX_SESSION_BYTES", len(original) - 1),
        patch.object(sessions, "get_host_cipher") as cipher,
    ):
        assert storage.load() == {}
        storage.clear()
        cipher.assert_not_called()
    assert path.read_bytes() == original


def test_session_link_is_preserved(tmp_path: Path) -> None:
    """Ссылка на действующий кэш не даёт прочитать SID или заменить ссылку."""
    target = tmp_path / "real"
    sessions.EncryptedFileStorage(target).save({"sid": token_urlsafe()})
    original = target.read_bytes()
    link = tmp_path / "link"
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("ОС запрещает создание символических ссылок")
    storage = sessions.EncryptedFileStorage(link)
    assert storage.load() == {}
    storage.save({"sid": "new"})
    storage.clear()
    assert link.is_symlink() and target.read_bytes() == original


def test_session_rechecks_before_mutation(tmp_path: Path) -> None:
    """После загрузки путь может занять другой зашифрованный файл того же пользователя."""
    path = tmp_path / "session"
    storage = sessions.EncryptedFileStorage(path)
    storage.save({"sid": "first"})
    assert storage.load() == {"sid": "first"}
    original = sessions.get_host_cipher().encrypt(b'{"user": "example"}')
    path.write_bytes(original)
    storage.save({"sid": "second"})
    storage.clear()
    assert path.read_bytes() == original
