"""Локальная очистка профилей со старым числовым адресом без подключения к NAS."""

import json
from hashlib import sha256
from pathlib import Path
from secrets import token_urlsafe
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from syno_cli import ConfigurationError, ExitCode, ProfileStore, credential_storage
from syno_cli.commands.main import app
from syno_cli.session_storage import EncryptedFileStorage, profile_session

_REMOVE = ["profile", "remove", "lab", "--legacy-address"]


def _write_profile(store: ProfileStore, host: str, backend: str = "file") -> tuple[Path, str]:
    """Воспроизводит формат и ключ старой версии независимо от текущей модели."""
    data = {"name": "lab", "host": host, "port": 5001, "backend": backend, "ca_cert": None}
    store.directory.mkdir(parents=True, exist_ok=True)
    path = store.directory / "nas-lab.json"
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return path, sha256(json.dumps(data, separators=(",", ":")).encode()).hexdigest()


def test_remove_old_files_offline() -> None:
    """Удаляет зашифрованные файлы по прежнему ключу и сбрасывает активный профиль."""
    store = ProfileStore()
    path, key = _write_profile(store, "010.0.0.1")
    (store.directory / "active").write_text("lab\n", encoding="utf-8")
    password = store.directory / f"credentials-{key}.enc"
    session = store.cache / f"session-{key}.enc"
    credential_storage.save_credentials_to_file(
        "operator", token_urlsafe(), password, profile_key=key
    )
    scope = ["https://010.0.0.1:5001", "operator", False, "", key]
    EncryptedFileStorage(session).save({"sid": token_urlsafe(), "scope": scope})
    assert session.exists() and password.exists()
    with patch("syno_cli.client.base.httpx.AsyncClient") as transport:
        result = CliRunner().invoke(app, [*_REMOVE, "-y", "-j"])
    transport.assert_not_called()
    assert result.exit_code == ExitCode.SUCCESS, result.output
    assert json.loads(result.stdout) == {"removed": "lab"}
    assert not any(file.exists() for file in (session, password, path))
    assert store.active() == "default"


def test_remove_old_keyring(ring: dict[tuple[str, str], str]) -> None:
    """Сбой связки позволяет повторить очистку, сохраняя выбор другого NAS."""
    store = ProfileStore()
    store.create("home", "home.invalid", 5001, "keyring", None)
    store.select("home")
    profile_session(store.load("home").storage_key).save({"sid": token_urlsafe()})
    other = ring.copy()
    path, key = _write_profile(store, "0x7f.1", "keyring")
    credential_storage.save_credentials_to_keyring("operator", token_urlsafe(), profile_key=key)
    profile_session(key).save({"sid": token_urlsafe()})
    with patch("keyring.delete_password"):
        result = CliRunner().invoke(app, [*_REMOVE, "-y"])
    assert result.exit_code == ExitCode.VALIDATION_ERROR and path.exists()
    result = CliRunner().invoke(app, _REMOVE, input="y\n")
    assert result.exit_code == ExitCode.SUCCESS and "0x7f.1:5001" in result.output
    assert not path.exists() and ring == other and store.active() == "home"


@pytest.mark.parametrize(
    "host", ["home.invalid", "127.0.0.1", "https://127.1", " 127.1", "１２７.１", "..", ""]
)
def test_legacy_flag_requires_old_numeric_address(host: str) -> None:
    """Флаг не разрешает удаление обычного или повреждённого профиля."""
    path, _ = _write_profile(ProfileStore(), host)
    with patch("syno_cli.profiles.clear_access") as clear:
        result = CliRunner().invoke(app, [*_REMOVE, "-y"])
    assert result.exit_code == ExitCode.VALIDATION_ERROR and path.exists()
    clear.assert_not_called()


def test_legacy_confirmation_and_replacement() -> None:
    """Без согласия или после подмены файла секреты остаются на месте."""
    store = ProfileStore()
    path, _ = _write_profile(store, "127.1")
    with pytest.raises(ConfigurationError):
        store.settings("lab")
    with pytest.raises(ConfigurationError):
        store.select("lab")
    with patch("syno_cli.profiles.clear_access") as clear:
        assert CliRunner().invoke(app, _REMOVE, input="n\n").exit_code == ExitCode.SUCCESS
        assert CliRunner().invoke(app, [*_REMOVE, "-j"]).exit_code == ExitCode.VALIDATION_ERROR
        assert path.exists()
        expected = store.removal_snapshot("lab", has_legacy_address=True)
        _write_profile(store, "127.2")
        with pytest.raises(ConfigurationError, match="изменился"):
            store.remove("lab", expected=expected, has_legacy_address=True)
    clear.assert_not_called()
    assert path.exists()
