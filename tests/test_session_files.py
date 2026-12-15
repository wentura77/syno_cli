"""Проверки повреждений и конкурентных изменений файлового кэша DSM."""

import getpass
from pathlib import Path
from secrets import token_urlsafe
from unittest.mock import patch

import httpx
import pytest

from syno_cli import BaseSynoClient, ConfigurationError, private_files
from syno_cli import session_storage as sessions
from tests.dsm import mock_settings, request_params


@pytest.mark.parametrize("suffix", [b"\xff", b"\x00", b"\nnotes", b"\n", b"="])
def test_extra_bytes_are_rejected(tmp_path: Path, suffix: bytes) -> None:
    """Даже при верной подписи части файла SDK оставляет всю запись нетронутой."""
    path = tmp_path / "session"
    storage = sessions.EncryptedFileStorage(path)
    original = sessions.get_host_cipher().encrypt(b'{"sid":"ok"}') + suffix
    path.write_bytes(original)
    path.chmod(0o600)
    assert storage.load() == {}
    storage.save({"sid": "next"})
    storage.clear()
    with pytest.raises(ConfigurationError):
        storage.invalidate()
    assert path.read_bytes() == original


@pytest.mark.parametrize("error", [KeyError, OSError])
async def test_missing_os_user(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, error: type[Exception]
) -> None:
    """Без имени пользователя ОС клиент работает в памяти и не раскрывает детали ошибки."""
    path = tmp_path / "session"
    storage = sessions.EncryptedFileStorage(path)
    storage.save({"sid": "previous"})
    original = path.read_bytes()
    detail = token_urlsafe()

    def handler(request: httpx.Request) -> httpx.Response:
        data = {"sid": "active"} if request_params(request)["method"] == "login" else {}
        return httpx.Response(200, json={"success": True, "data": data})

    with patch.object(getpass, "getuser", side_effect=error(detail)):
        async with BaseSynoClient(mock_settings(path), httpx.MockTransport(handler)) as client:
            assert client.sid is None
            assert await client.login() == "active"
            await client.logout()
        with pytest.raises(ConfigurationError):
            storage.invalidate()
    assert detail not in caplog.text
    assert path.read_bytes() == original


@pytest.mark.parametrize("operation", ["save", "clear", "invalidate"])
def test_file_replaced_during_validation(tmp_path: Path, operation: str) -> None:
    """Замена между чтением и проверкой подписи не удаляет подставленный файл."""
    path = tmp_path / "session"
    sessions.EncryptedFileStorage(path).save({"sid": "original"})
    storage = sessions.EncryptedFileStorage(path)
    replacement = tmp_path / "document"
    original = token_urlsafe().encode()
    replacement.write_bytes(original)
    cipher = sessions.get_host_cipher()
    decrypt = cipher.decrypt

    def decrypt_and_replace(content: bytes) -> bytes:
        result = decrypt(content)
        replacement.replace(path)
        return result

    with (
        patch.object(sessions, "get_host_cipher", return_value=cipher),
        patch.object(cipher, "decrypt", side_effect=decrypt_and_replace),
    ):
        if operation == "save":
            storage.save({"sid": "new"})
        elif operation == "clear":
            storage.clear()
        else:
            with pytest.raises(ConfigurationError):
                storage.invalidate()
    assert path.read_bytes() == original


@pytest.mark.parametrize("has_cache", [True, False])
def test_stale_client_preserves_newer_session(tmp_path: Path, has_cache: bool) -> None:
    """Устаревший клиент не должен менять сессию, сохранённую другим процессом."""
    path = tmp_path / "session"
    first = sessions.EncryptedFileStorage(path)
    second = sessions.EncryptedFileStorage(path)
    if has_cache:
        first.save({"sid": "previous"})
    first.load()
    second.save({"sid": "current"})
    assert second.load() == {"sid": "current"}
    first.save({"sid": "stale"})
    first.clear()
    assert second.load() == {"sid": "current"}


def test_creation_never_replaces_existing_file(tmp_path: Path) -> None:
    """Если путь заняли после проверки отсутствия, публикация оставляет чужой файл."""
    path = tmp_path / "session"
    path.write_bytes(b"document")
    with pytest.raises(FileExistsError):
        private_files.write_version(path, "new", None)
    assert path.read_bytes() == b"document"
    assert list(tmp_path.iterdir()) == [path]


def test_busy_session_preserves_file_and_releases_lock(tmp_path: Path) -> None:
    """При занятой блокировке мутации пропускаются, затем снова работают."""
    path = tmp_path / "session"
    storage = sessions.EncryptedFileStorage(path)
    storage.save({"sid": "original"})
    original = path.read_bytes()
    snapshot = private_files.read_private(path, len(original))
    with private_files.locked_version(path, snapshot.version):
        storage.save({"sid": "replacement"})
        storage.clear()
        assert path.read_bytes() == original
    storage.save({"sid": "new"})
    assert storage.load() == {"sid": "new"}
    storage.clear()
    assert not list(tmp_path.iterdir())


def test_read_failure_does_not_grant_ownership(tmp_path: Path) -> None:
    """Клиент после разового отказа чтения не меняет сессию другого процесса."""
    path = tmp_path / "session"
    sessions.EncryptedFileStorage(path).save({"sid": "original"})
    original = path.read_bytes()
    storage = sessions.EncryptedFileStorage(path)
    with patch.object(sessions, "read_private", side_effect=PermissionError):
        assert storage.load() == {}
    storage.save({"sid": "replacement"})
    storage.clear()
    assert path.read_bytes() == original
    assert storage.load() == {"sid": "original"}
    storage.clear()
    assert not path.exists()
