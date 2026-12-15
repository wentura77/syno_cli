"""Жизненный цикл пароля и локального кэша одного профиля DSM."""

from os.path import realpath
from typing import Literal

from syno_cli.config import SynoSettings
from syno_cli.credential_storage import (
    clear_profile_password,
    prepare_credential_removal,
    prepare_credential_write,
    save_credentials_to_keyring,
)
from syno_cli.exceptions import ConfigurationError
from syno_cli.keyring_access import is_keyring_available
from syno_cli.private_files import remove_version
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
    if settings.profile_key and should_clear_keyring:
        clear_profile_session(settings.profile_key)
        return
    version = EncryptedFileStorage(settings.session_file).profile_version(settings.profile_key)
    if should_clear_keyring:
        clear_profile_session(None)
    if version is not None:
        remove_version(settings.session_file, version)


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
    if target == "keyring":
        _reset_session(settings, should_clear_keyring)
        save_credentials_to_keyring(username, password, profile_key=settings.profile_key)
        return target

    if realpath(settings.credentials_file) == realpath(settings.session_file):
        raise ConfigurationError("Укажите разные пути для пароля и кэша сессии.")
    change = prepare_credential_write(
        username, password, settings.credentials_file, profile_key=settings.profile_key
    )
    _reset_session(settings, should_clear_keyring)
    change.apply()
    return target


def clear_access(settings: SynoSettings) -> None:
    """Проверяет локальные файлы до очистки SID, пароля и связки ключей.

    Raises:
        ConfigurationError: Чужая запись или изменение не подтверждено.
        OSError: Невозможно прочитать или удалить файл.
        KeyringError: Системное хранилище недоступно.
    """
    if settings.profile_key and settings.session_backend == "keyring":
        clear_profile_session(settings.profile_key)
        clear_profile_password(settings.profile_key)
        return

    change = prepare_credential_removal(settings.credentials_file, settings.profile_key)
    # После смены backend у default могут остаться записи в обоих хранилищах.
    should_clear_keyring = settings.profile_key is None and (
        settings.session_backend == "keyring" or is_keyring_available(is_strict=True)
    )
    _reset_session(settings, should_clear_keyring)
    if should_clear_keyring:
        clear_profile_password(None)
    change.apply()
