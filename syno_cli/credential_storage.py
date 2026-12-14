"""Модуль безопасного хранения логина и пароля пользователя Synology DSM.

Позволяет отказаться от хранения пароля открытым текстом в `.env`.
Поддерживает хранение:
1. В зашифрованном файле `credentials.enc` внутри пользовательской директории конфигурации
   (`platformdirs.user_config_dir`) с привязкой к аппаратному отпечатку ПК (Fernet AES-128-CBC).
2. В системной связке ключей ОС (`keyring`).
"""

import logging
from pathlib import Path
from typing import Final, Optional

import keyring
from pydantic import BaseModel, ConfigDict, Field

from syno_cli.exceptions import ConfigurationError
from syno_cli.private_files import replace_private
from syno_cli.session_storage import get_host_cipher, is_keyring_available

logger = logging.getLogger(__name__)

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


def _decode(raw: bytes | str, key: str | None) -> tuple[str, str] | None:
    data = _Credentials.model_validate_json(raw)
    if data.profile_key != key:
        return None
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
    replace_private(file_path, get_host_cipher().encrypt(payload).decode("ascii"))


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
    if not file_path.exists():
        return None
    try:
        content = file_path.read_text(encoding="utf-8").strip()
        if not content:
            return None
        return _decode(get_host_cipher().decrypt(content.encode("utf-8")), profile_key)
    except Exception as exc:
        logger.debug("Не удалось расшифровать файл учетных данных (%s)", type(exc).__name__)
    return None


def save_credentials_to_keyring(
    username: str, password: str, *, profile_key: str | None = None
) -> None:
    """Сохраняет логин и пароль в отдельной записи keyring для указанного профиля.

    Raises:
        ConfigurationError: Хранилище не подтвердило запись профиля.
    """
    data = _Credentials(user=username, password=password, profile_key=profile_key)
    payload = data.model_dump_json(exclude_none=True)
    service = _service(profile_key)
    keyring.set_password(service, KEYRING_AUTH_ACCOUNT, payload)
    if profile_key and keyring.get_password(service, KEYRING_AUTH_ACCOUNT) != payload:
        raise ConfigurationError("Связка ключей не подтвердила сохранение пароля.")


def load_credentials_from_keyring(*, profile_key: str | None = None) -> Optional[tuple[str, str]]:
    """Возвращает реквизиты из keyring указанного профиля или None при недоступности."""
    try:
        raw = keyring.get_password(_service(profile_key), KEYRING_AUTH_ACCOUNT)
        return _decode(raw, profile_key) if raw else None
    except Exception as exc:
        logger.debug("Ошибка чтения учетных данных из keyring (%s)", type(exc).__name__)
        return None


def clear_profile_password(profile_key: str) -> None:
    """Удаляет пароль профиля из keyring. Ошибки хранилища передаются вызывающему."""
    service = _service(profile_key)
    if keyring.get_password(service, KEYRING_AUTH_ACCOUNT) is not None:
        keyring.delete_password(service, KEYRING_AUTH_ACCOUNT)


def clear_stored_credentials(file_path: Path) -> None:
    """Удаляет сохраненные учетные данные как из системного `keyring`, так и из файла на диске.

    Args:
        file_path: Путь к зашифрованному файлу учетных данных для удаления.
    """
    try:
        keyring.delete_password(KEYRING_AUTH_SERVICE, KEYRING_AUTH_ACCOUNT)
    except Exception as exc:
        logger.debug("Запись учётных данных в keyring не удалена (%s)", type(exc).__name__)

    try:
        file_path.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("Не удалось удалить файл учётных данных (%s)", type(exc).__name__)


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
