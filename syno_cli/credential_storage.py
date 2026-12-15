"""Модуль безопасного хранения логина и пароля пользователя Synology DSM.

Позволяет отказаться от хранения пароля открытым текстом в `.env`.
Поддерживает хранение:
1. В зашифрованном файле `credentials.enc` внутри пользовательской директории конфигурации
   (`platformdirs.user_config_dir`) с привязкой к аппаратному отпечатку ПК (Fernet AES-128-CBC).
2. В системной связке ключей ОС (`keyring`).
"""

import logging
from pathlib import Path
from typing import Final, Literal, Optional

from cryptography.fernet import InvalidToken
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from syno_cli.exceptions import ConfigurationError
from syno_cli.keyring_access import delete_entry, is_keyring_available, read_entry, write_entry
from syno_cli.private_files import read_private, replace_private
from syno_cli.session_storage import get_host_cipher

logger = logging.getLogger(__name__)

_MAX_CREDENTIAL_BYTES: Final = 1024 * 1024
KEYRING_AUTH_SERVICE: Final[str] = "syno_cli_auth"
KEYRING_AUTH_ACCOUNT: Final[str] = "dsm_credentials"


class _Credentials(BaseModel):
    """Проверенные реквизиты с привязкой к именованному профилю."""

    model_config = ConfigDict(strict=True, hide_input_in_errors=True)
    user: str = Field(min_length=1, repr=False)
    password: str = Field(min_length=1, repr=False)
    profile_key: str | None = None


def _service(key: str | None) -> str:
    return f"{KEYRING_AUTH_SERVICE}.{key}" if key else KEYRING_AUTH_SERVICE


def _decode(raw: bytes | str, key: str | None) -> tuple[str, str]:
    data = _Credentials.model_validate_json(raw)
    if data.profile_key != key:
        raise ConfigurationError("Запись не соответствует профилю.")
    return data.user, data.password


def save_credentials_to_file(
    username: str, password: str, file_path: Path, *, profile_key: str | None = None
) -> None:
    """Шифрует логин и пароль ключом текущей машины и сохраняет в файл конфигурации.

    Args:
        username: Имя пользователя Synology DSM.
        password: Пароль пользователя DSM.
        file_path: Путь к зашифрованному файлу учетных данных.
        profile_key: Ключ профиля или None для общего хранилища.
    """
    record = _Credentials(user=username, password=password, profile_key=profile_key)
    payload = record.model_dump_json(exclude_none=True).encode("utf-8")
    encrypted = get_host_cipher().encrypt(payload)
    if len(encrypted) > _MAX_CREDENTIAL_BYTES:
        raise ConfigurationError("Слишком большой объём учётных данных для файлового хранилища.")
    replace_private(file_path, encrypted.decode("ascii"))


def load_credentials_from_file(
    file_path: Path, *, profile_key: str | None = None
) -> Optional[tuple[str, str]]:
    """Читает и расшифровывает логин и пароль из локального зашифрованного файла.

    Args:
        file_path: Путь к зашифрованному файлу учетных данных.
        profile_key: Ключ профиля или None для общего хранилища.

    Returns:
        Optional[tuple[str, str]]: Кортеж `(username, password)` или `None`.
    """
    try:
        content = read_private(file_path, _MAX_CREDENTIAL_BYTES).content.strip()
        return _decode(get_host_cipher().decrypt(content), profile_key)
    except FileNotFoundError:
        return None
    except Exception as exc:
        logger.debug("Не удалось расшифровать файл учетных данных (%s)", type(exc).__name__)
    return None


def save_credentials_to_keyring(
    username: str, password: str, *, profile_key: str | None = None
) -> None:
    """Сохраняет логин и пароль в отдельной записи keyring для указанного профиля.

    Raises:
        ConfigurationError: Хранилище не подтвердило запись.
        KeyringError: Системное хранилище недоступно.
    """
    data = _Credentials(user=username, password=password, profile_key=profile_key)
    payload = data.model_dump_json(exclude_none=True)
    write_entry(_service(profile_key), KEYRING_AUTH_ACCOUNT, payload)


def load_credentials_from_keyring(*, profile_key: str | None = None) -> Optional[tuple[str, str]]:
    """Возвращает реквизиты из keyring указанного профиля или None при недоступности."""
    try:
        raw = read_entry(_service(profile_key), KEYRING_AUTH_ACCOUNT)
        return _decode(raw, profile_key) if raw else None
    except Exception as exc:
        logger.debug("Ошибка чтения учетных данных из keyring (%s)", type(exc).__name__)
        return None


def clear_profile_password(profile_key: str | None) -> None:
    """Удаляет пароль из keyring с проверкой результата. Ошибки службы передаются вызывающему."""
    delete_entry(_service(profile_key), KEYRING_AUTH_ACCOUNT)


def clear_stored_credentials(file_path: Path, *, should_clear_keyring: bool | None = None) -> None:
    """Удаляет пароль default из доступного keyring и файла. Ошибки удаления передаются выше."""
    if should_clear_keyring is None:
        should_clear_keyring = is_keyring_available(is_strict=True)
    if should_clear_keyring:
        clear_profile_password(None)
    file_path.unlink(missing_ok=True)


def has_stored_credentials(
    backend: Literal["auto", "file", "keyring"], path: Path, profile_key: str | None
) -> bool:
    """Проверяет доступность пароля для auth status без подавления ошибок чтения.

    Raises:
        ConfigurationError: Запись повреждена или принадлежит другому профилю.
        KeyringError: Системная служба недоступна.
        OSError: Невозможно прочитать файл.
    """
    raw: bytes | str | None = None
    if backend == "keyring" or (backend == "auto" and is_keyring_available(is_strict=True)):
        raw = read_entry(_service(profile_key), KEYRING_AUTH_ACCOUNT)
        if raw is None and backend == "keyring":
            return False
    try:
        if raw is None:
            content = read_private(path, _MAX_CREDENTIAL_BYTES).content.strip()
            raw = get_host_cipher().decrypt(content)
        _decode(raw, profile_key)
        return True
    except FileNotFoundError:
        return False
    except (InvalidToken, ValidationError):
        raise ConfigurationError("Не удалось проверить сохранённые учётные данные.") from None


def get_credentials(
    backend: str, file_path: Path, *, profile_key: str | None = None
) -> Optional[tuple[str, str]]:
    """Извлекает сохраненные учетные данные из выбранного защищенного бэкенда.

    Args:
        backend: Имя бэкенда хранения (`'auto'`, `'file'` или `'keyring'`).
        file_path: Путь к зашифрованному файлу учетных данных.
        profile_key: Ключ профиля или None для общего хранилища.

    Returns:
        Optional[tuple[str, str]]: Кортеж `(username, password)` или `None`.
    """
    mode = backend.strip().lower()
    if mode == "keyring":
        return load_credentials_from_keyring(profile_key=profile_key)
    if mode == "file":
        return load_credentials_from_file(file_path, profile_key=profile_key)

    if is_keyring_available():
        try:
            creds = load_credentials_from_keyring(profile_key=profile_key)
            if creds and creds[1]:
                return creds
        except Exception as exc:
            logger.debug(
                "Сбой keyring в режиме auto, переключение на файл (%s)", type(exc).__name__
            )

    return load_credentials_from_file(file_path, profile_key=profile_key)
