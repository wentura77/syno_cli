"""Жизненный цикл пароля и кэша одного профиля DSM."""

from syno_cli.config import ProfileSettings
from syno_cli.credential_storage import (
    clear_profile_password,
    save_credentials_to_file,
    save_credentials_to_keyring,
)
from syno_cli.exceptions import ConfigurationError
from syno_cli.session_storage import clear_profile_session


def _clear_session(settings: ProfileSettings) -> None:
    if settings.session_backend == "keyring":
        clear_profile_session(settings.profile_key)
        return
    settings.session_file.unlink(missing_ok=True)


def store_access(
    settings: ProfileSettings, username: str, password: str, backend: str | None
) -> None:
    """Сохраняет пароль выбранного NAS и сбрасывает предыдущую локальную сессию.

    Raises:
        ConfigurationError: Выбранное хранилище отличается от заданного в профиле.
        OSError: Невозможно изменить файлы профиля.
        KeyringError: Системное хранилище недоступно.
    """
    if backend is not None and backend != settings.session_backend:
        raise ConfigurationError("Хранилище пароля должно совпадать с настройками профиля.")
    _clear_session(settings)
    if settings.session_backend == "keyring":
        save_credentials_to_keyring(username, password, profile_key=settings.profile_key)
        return
    save_credentials_to_file(
        username, password, settings.credentials_file, profile_key=settings.profile_key
    )


def clear_access(settings: ProfileSettings) -> None:
    """Удаляет только пароль и SID профиля. Ошибки файловой системы и keyring передаются выше."""
    _clear_session(settings)
    if settings.session_backend == "keyring":
        clear_profile_password(settings.profile_key)
        return
    settings.credentials_file.unlink(missing_ok=True)
