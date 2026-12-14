"""Жизненный цикл пароля и локального кэша одного профиля DSM."""

from typing import Literal

from syno_cli.config import SynoSettings
from syno_cli.credential_storage import (
    clear_profile_password,
    clear_stored_credentials,
    save_credentials_to_file,
    save_credentials_to_keyring,
)
from syno_cli.exceptions import ConfigurationError
from syno_cli.keyring_access import is_keyring_available
from syno_cli.session_storage import EncryptedFileStorage, clear_profile_session

_Backend = Literal["file", "keyring"]


def _storage_target(settings: SynoSettings, backend: str | None) -> _Backend:
    if backend is not None and backend not in {"file", "keyring"}:
        raise ConfigurationError("Выберите хранилище file или keyring.")
    if settings.profile_key and backend is not None and backend != settings.session_backend:
        raise ConfigurationError("Хранилище пароля должно совпадать с настройками профиля.")
    mode = backend or settings.session_backend
    if mode == "keyring" or (mode == "auto" and is_keyring_available(is_strict=True)):
        return "keyring"
    return "file"


def _reset_session(settings: SynoSettings, should_clear_keyring: bool) -> None:
    if should_clear_keyring:
        clear_profile_session(settings.profile_key)
        if settings.profile_key:
            return
    EncryptedFileStorage(settings.session_file).invalidate()


def store_access(
    settings: SynoSettings, username: str, password: str, backend: str | None
) -> _Backend:
    """Сбрасывает прежний SID, сохраняет пароль и возвращает выбранное хранилище.

    Raises:
        ConfigurationError: Несовместимый выбор, чужой кэш или запись не подтверждена.
        OSError: Невозможно изменить файлы профиля.
        KeyringError: Системное хранилище недоступно.
    """
    target = _storage_target(settings, backend)
    should_clear_keyring = target == "keyring" or (
        backend is not None and _storage_target(settings, None) == "keyring"
    )
    _reset_session(settings, should_clear_keyring)
    if target == "keyring":
        save_credentials_to_keyring(username, password, profile_key=settings.profile_key)
    else:
        save_credentials_to_file(
            username, password, settings.credentials_file, profile_key=settings.profile_key
        )
    return target


def clear_access(settings: SynoSettings) -> None:
    """Удаляет локальный SID и пароль. Сбой файла или keyring прерывает операцию."""
    if settings.profile_key:
        if settings.session_backend == "keyring":
            clear_profile_session(settings.profile_key)
            clear_profile_password(settings.profile_key)
            return
        settings.session_file.unlink(missing_ok=True)
        settings.credentials_file.unlink(missing_ok=True)
        return

    # После смены backend у default могут остаться записи в обоих хранилищах.
    should_clear_keyring = settings.session_backend == "keyring" or is_keyring_available(
        is_strict=True
    )
    if should_clear_keyring:
        clear_profile_session(None)
    settings.session_file.unlink(missing_ok=True)
    clear_stored_credentials(settings.credentials_file, should_clear_keyring=should_clear_keyring)
