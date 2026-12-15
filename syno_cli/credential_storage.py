"""Модуль безопасного хранения логина и пароля пользователя Synology DSM.

Позволяет отказаться от хранения пароля открытым текстом в `.env`.
Поддерживает хранение:
1. В зашифрованном файле `credentials.enc` внутри пользовательской директории конфигурации
   (`platformdirs.user_config_dir`) с привязкой к аппаратному отпечатку ПК (Fernet AES-128-CBC).
2. В системной связке ключей ОС (`keyring`).
"""

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final, Literal, Optional

from cryptography.fernet import Fernet, InvalidToken
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from syno_cli.exceptions import ConfigurationError
from syno_cli.keyring_access import delete_entry, is_keyring_available, read_entry, write_entry
from syno_cli.private_files import FileVersion, read_private, remove_version, write_version
from syno_cli.session_storage import decrypt_record, get_host_cipher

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


@dataclass(frozen=True, slots=True)
class _CredentialSnapshot:
    """Реквизиты и версия файла, из которого они прочитаны."""

    credentials: tuple[str, str] = field(repr=False)
    version: FileVersion


def _read_file(
    path: Path, key: str | None, cipher: Fernet | None = None
) -> _CredentialSnapshot | None:
    try:
        snapshot = read_private(path, _MAX_CREDENTIAL_BYTES, is_secret=True)
    except FileNotFoundError:
        return None
    try:
        raw = decrypt_record(cipher or get_host_cipher(), snapshot.content)
        return _CredentialSnapshot(_decode(raw, key), snapshot.version)
    except (InvalidToken, ValidationError):
        raise ConfigurationError("Файл учётных данных не распознан. Проверьте путь.") from None


@dataclass(frozen=True, slots=True)
class CredentialFileChange:
    """Проверенное изменение файла без хранения пароля в открытом виде."""

    path: Path
    version: FileVersion | None
    encrypted: str | None = field(repr=False)

    def apply(self) -> None:
        """Применяет изменение. При конфликте или сбое вызывает ConfigurationError или OSError."""
        if self.encrypted is not None:
            write_version(self.path, self.encrypted, self.version)
        elif self.version is not None:
            remove_version(self.path, self.version)


def prepare_credential_write(
    username: str, password: str, file_path: Path, *, profile_key: str | None = None
) -> CredentialFileChange:
    """Шифрует реквизиты и проверяет прежний файл до сброса сессии.

    Raises:
        ConfigurationError: Чужая запись, ошибка формата или превышение лимита.
        OSError: Невозможно прочитать файл.
    """
    try:
        record = _Credentials(user=username, password=password, profile_key=profile_key)
    except ValidationError:
        raise ConfigurationError("Проверьте имя пользователя и пароль.") from None
    cipher = get_host_cipher()
    encrypted = cipher.encrypt(record.model_dump_json(exclude_none=True).encode("utf-8"))
    if len(encrypted) > _MAX_CREDENTIAL_BYTES:
        raise ConfigurationError("Слишком большой объём учётных данных для файлового хранилища.")
    previous = _read_file(file_path, profile_key, cipher)
    version = previous.version if previous is not None else None
    return CredentialFileChange(file_path, version, encrypted.decode("ascii"))


def prepare_credential_removal(path: Path, profile_key: str | None) -> CredentialFileChange:
    """Проверяет файл перед удалением. При отказе вызывает ConfigurationError или OSError."""
    previous = _read_file(path, profile_key)
    return CredentialFileChange(path, previous.version if previous is not None else None, None)


def save_credentials_to_file(
    username: str, password: str, file_path: Path, *, profile_key: str | None = None
) -> None:
    """Записывает зашифрованные реквизиты профиля. При отказе вызывает ConfigurationError или OSError."""
    prepare_credential_write(username, password, file_path, profile_key=profile_key).apply()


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
        record = _read_file(file_path, profile_key)
        return record.credentials if record is not None else None
    except (OSError, ConfigurationError) as exc:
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
    change = prepare_credential_removal(file_path, None)
    if should_clear_keyring is None:
        should_clear_keyring = is_keyring_available(is_strict=True)
    if should_clear_keyring:
        clear_profile_password(None)
    change.apply()


def has_stored_credentials(
    backend: Literal["auto", "file", "keyring"], path: Path, profile_key: str | None
) -> bool:
    """Проверяет доступность пароля для auth status без подавления ошибок чтения.

    Raises:
        ConfigurationError: Запись повреждена или принадлежит другому профилю.
        KeyringError: Системная служба недоступна.
        OSError: Невозможно прочитать файл.
    """
    if backend == "file" or (backend == "auto" and not is_keyring_available(is_strict=True)):
        return _read_file(path, profile_key) is not None
    raw = read_entry(_service(profile_key), KEYRING_AUTH_ACCOUNT)
    if raw is None:
        return backend == "auto" and _read_file(path, profile_key) is not None
    try:
        _decode(raw, profile_key)
        return True
    except ValidationError:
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
