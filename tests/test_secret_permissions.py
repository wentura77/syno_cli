"""Проверки доступа к файлам паролей и SID на POSIX."""

import os
import stat
from pathlib import Path
from secrets import token_urlsafe
from unittest.mock import patch

import pytest

from syno_cli import ConfigurationError
from syno_cli import credential_storage as credentials
from syno_cli.session_storage import EncryptedFileStorage

pytestmark = pytest.mark.skipif(os.name != "posix", reason="Проверка прав POSIX")


@pytest.mark.parametrize("mode", [0o640, 0o602, 0o601])
def test_shared_secrets_are_preserved(tmp_path: Path, mode: int) -> None:
    """Расширенные права блокируют чтение, перезапись и удаление до исправления владельцем."""
    password, sid = token_urlsafe(), token_urlsafe()
    auth, cache = tmp_path / "auth", tmp_path / "cache"
    credentials.save_credentials_to_file("user", password, auth)
    storage = EncryptedFileStorage(cache)
    storage.save({"sid": sid})
    originals = {path: path.read_bytes() for path in (auth, cache)}
    for path in originals:
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        path.chmod(mode)
    assert credentials.load_credentials_from_file(auth) is None
    assert storage.load() == {}
    with pytest.raises(ConfigurationError):
        credentials.save_credentials_to_file("user", token_urlsafe(), auth)
    with pytest.raises(ConfigurationError):
        credentials.prepare_credential_removal(auth, None)
    storage.save({"sid": token_urlsafe()})
    storage.clear()
    for path, content in originals.items():
        assert path.read_bytes() == content
        assert stat.S_IMODE(path.stat().st_mode) == mode
        path.chmod(0o600)
    assert credentials.load_credentials_from_file(auth) == ("user", password)
    assert storage.load() == {"sid": sid}


def test_wrong_owner_rejected_before_open(tmp_path: Path) -> None:
    """Даже при правах 0600 чужой файл не открывается."""
    path = tmp_path / "auth"
    credentials.save_credentials_to_file("user", token_urlsafe(), path)
    with patch("os.geteuid", return_value=path.stat().st_uid + 1), patch("builtins.open") as opener:
        with pytest.raises(ConfigurationError, match="владельца"):
            credentials.prepare_credential_removal(path, None)
        opener.assert_not_called()


def test_mode_change_invalidates_prepared_removal(tmp_path: Path) -> None:
    """Смена прав после проверки отменяет уже подготовленное удаление."""
    path = tmp_path / "auth"
    credentials.save_credentials_to_file("user", token_urlsafe(), path)
    removal = credentials.prepare_credential_removal(path, None)
    path.chmod(0o644)
    with pytest.raises(ConfigurationError):
        removal.apply()
    assert path.exists()
