"""Совместимость файлового шифрования и сохранность записей при ошибке ключа."""

import os
from pathlib import Path
from secrets import token_bytes, token_urlsafe

import pytest
from cryptography.fernet import InvalidToken

from syno_cli import ConfigurationError
from syno_cli.credential_storage import load_credentials_from_file, save_credentials_to_file
from syno_cli.file_cipher import file_cipher
from syno_cli.session_storage import EncryptedFileStorage, get_host_cipher, get_machine_fingerprint


@pytest.fixture
def key_path(tmp_path: Path) -> Path:
    """Создаёт временный закрытый файл со случайным 256-битным ключом."""
    path = tmp_path / "master"
    path.touch(mode=0o600)
    path.write_bytes(token_bytes(32))
    return path


def test_upgrade_only_on_write(key_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Старые записи доступны без перезаписи до следующего штатного сохранения."""
    auth, cache = key_path.parent / "auth", key_path.parent / "cache"
    password, sid = token_urlsafe(), token_urlsafe()
    save_credentials_to_file("user", password, auth)
    storage = EncryptedFileStorage(cache)
    storage.save({"sid": sid})
    originals = {path: path.read_bytes() for path in (auth, cache)}
    monkeypatch.setenv("SYNO_FILE_KEY_PATH", str(key_path))
    assert load_credentials_from_file(auth) == ("user", password)
    assert storage.load() == {"sid": sid}
    for path, content in originals.items():
        assert not content.startswith(b"syno-v2:")
        assert path.read_bytes() == content
    save_credentials_to_file("user", password, auth)
    storage.save({"sid": sid})
    assert all(path.read_bytes().startswith(b"syno-v2:") for path in originals)
    assert load_credentials_from_file(auth) == ("user", password)
    assert EncryptedFileStorage(cache).load() == {"sid": sid}


@pytest.mark.parametrize(
    "failure", ["unset", "missing", "wrong", "short", "long", "relative", "empty"]
)
def test_failed_key_preserves_files(
    key_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    """Ошибка ключа не разрешает перезапись, удаление или переход на старый формат."""
    auth, cache = key_path.parent / "auth", key_path.parent / "cache"
    monkeypatch.setenv("SYNO_FILE_KEY_PATH", str(key_path))
    save_credentials_to_file("user", token_urlsafe(), auth)
    storage = EncryptedFileStorage(cache)
    storage.save({"sid": token_urlsafe()})
    originals = {path: path.read_bytes() for path in (auth, cache)}
    if failure == "unset":
        monkeypatch.delenv("SYNO_FILE_KEY_PATH")
    elif failure == "missing":
        key_path.unlink()
    elif failure in {"relative", "empty"}:
        monkeypatch.setenv("SYNO_FILE_KEY_PATH", "master" if failure == "relative" else "")
    else:
        key_path.write_bytes(token_bytes({"wrong": 32, "short": 31, "long": 33}[failure]))
    assert load_credentials_from_file(auth) is None
    with pytest.raises(ConfigurationError):
        save_credentials_to_file("user", token_urlsafe(), auth)
    assert storage.load() == {}
    storage.save({"sid": token_urlsafe()})
    storage.clear()
    assert all(path.read_bytes() == content for path, content in originals.items())


def test_separate_record_keys(key_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Ключи разных назначений, машин и версий не подменяют друг друга."""
    monkeypatch.setenv("SYNO_FILE_KEY_PATH", str(key_path))
    legacy = get_host_cipher()
    writer = file_cipher(legacy, get_machine_fingerprint, "credentials")
    token = writer.encrypt(token_bytes(16))
    readers = (
        file_cipher(legacy, get_machine_fingerprint, "session"),
        file_cipher(legacy, lambda: b"another-host", "credentials"),
    )
    for reader in readers:
        with pytest.raises(InvalidToken):
            reader.decrypt(token)
    for invalid in (
        token.removeprefix(b"syno-v2:"),
        token + b"\n",
        b"syno-v2:" + legacy.encrypt(b"x"),
    ):
        with pytest.raises(InvalidToken):
            writer.decrypt(invalid)


@pytest.mark.skipif(os.name != "posix", reason="Права POSIX")
def test_shared_key_rejected(key_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Открытый группе ключ блокирует даже первую запись."""
    key_path.chmod(0o640)
    monkeypatch.setenv("SYNO_FILE_KEY_PATH", str(key_path))
    auth = key_path.parent / "auth"
    with pytest.raises(ConfigurationError):
        save_credentials_to_file("user", token_urlsafe(), auth)
    assert not auth.exists()
