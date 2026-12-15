"""Модуль безопасного хранения сессии DSM (sid и api_map) с привязкой к ID хоста или Keyring.

Предоставляет два защищенных бэкенда хранения сессионных данных Synology DSM:
1. `EncryptedFileStorage` — локальный файл в кэш-директории пользователя (`platformdirs.user_cache_dir`),
   зашифрованный симметричным алгоритмом Fernet (AES-128-CBC + HMAC-SHA256). Ключ шифрования
   динамически вычисляется на лету через `PBKDF2HMAC` (SHA-256, 100 000 итераций) на основе
   уникального идентификатора машины (`/etc/machine-id` в Linux или `IOPlatformUUID` в macOS)
   и имени текущего пользователя ОС. При копировании файла на другой компьютер расшифровать
   его невозможно.
2. `KeyringStorage` — системная связка ключей операционной системы (Secret Service / GNOME Keyring,
   macOS Keychain, Windows Credential Locker).
"""

import base64
import getpass
import json
import logging
import platform
import subprocess
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Final, TypeGuard

import keyring
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from keyring.errors import KeyringError

from syno_cli.constants import (
    PBKDF2_ITERATIONS,
    PBKDF2_KEY_LENGTH,
)
from syno_cli.exceptions import ConfigurationError
from syno_cli.keyring_access import delete_entry, is_keyring_available
from syno_cli.private_files import FileVersion, read_private, remove_version, write_version

logger = logging.getLogger(__name__)

# Карта API занимает до 4 МиБ до форматирования JSON и кодирования Fernet.
_MAX_SESSION_BYTES: Final = 32 * 1024 * 1024
_IOREG_TIMEOUT_SECONDS: Final = 5
_STATIC_SALT: Final[bytes] = b"syno-dsm-webapi-node-unique-salt-v1"
_LINUX_MACHINE_ID_PATHS: Final[tuple[str, ...]] = (
    "/etc/machine-id",
    "/var/lib/dbus/machine-id",
)


def _read_linux_machine_id() -> str:
    """Читает уникальный идентификатор машины в ОС Linux.

    Returns:
        str: Содержимое machine-id или пустая строка.
    """
    for raw_path in _LINUX_MACHINE_ID_PATHS:
        path = Path(raw_path)
        if not path.exists():
            continue
        try:
            machine_id = path.read_text(encoding="utf-8").strip()
            if machine_id:
                return machine_id
        except OSError:
            continue
    return ""


def _read_darwin_platform_uuid() -> str:
    """Извлекает аппаратный IOPlatformUUID в macOS.

    Returns:
        str: Строка UUID или пустая строка.
    """
    try:
        output = subprocess.check_output(
            ["/usr/sbin/ioreg", "-rd1", "-c", "IOPlatformExpertDevice"],
            stderr=subprocess.DEVNULL,
            timeout=_IOREG_TIMEOUT_SECONDS,
        ).decode("utf-8")
    except (OSError, subprocess.SubprocessError):
        return ""

    for line in output.splitlines():
        if "IOPlatformUUID" in line:
            return line.split("=")[-1].replace('"', "").strip()
    return ""


def get_machine_fingerprint() -> bytes:
    """Формирует уникальный аппаратно-программный отпечаток текущей машины и пользователя.

    Returns:
        bytes: Байтовая строка уникального отпечатка вида `b"<machine_id>:<username>:<system>"`.

    Raises:
        ConfigurationError: Не удалось определить пользователя ОС.
    """
    system = platform.system()
    machine_id = ""

    if system == "Linux":
        machine_id = _read_linux_machine_id()
    elif system == "Darwin":
        machine_id = _read_darwin_platform_uuid()

    if not machine_id:
        machine_id = f"{platform.node()}-{platform.machine()}"

    try:
        user = getpass.getuser()
    except (KeyError, OSError, ImportError):
        raise ConfigurationError("Не удалось определить пользователя ОС для шифрования.") from None
    return f"{machine_id}:{user}:{system}".encode("utf-8")


def get_host_cipher() -> Fernet:
    """Генерирует экземпляр шифратора Fernet с ключом, привязанным к текущему компьютеру.

    Returns:
        Fernet: Инициализированный объект для шифрования и дешифрования.

    Raises:
        ConfigurationError: Не удалось определить пользователя ОС.
    """
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=PBKDF2_KEY_LENGTH,
        salt=_STATIC_SALT,
        iterations=PBKDF2_ITERATIONS,
    )
    key = base64.urlsafe_b64encode(kdf.derive(get_machine_fingerprint()))
    return Fernet(key)


class BaseSessionStorage(ABC):
    """Абстрактный базовый класс бэкенда хранения сессии."""

    @abstractmethod
    def load(self) -> dict[str, Any]:
        """Загружает и возвращает словарь сессии (`sid` и `api_map`) из хранилища.

        Returns:
            dict[str, Any]: Словарь с данными сессии или пустой словарь.
        """

    @abstractmethod
    def save(self, session_data: dict[str, Any]) -> None:
        """Сохраняет переданный словарь сессии в защищенное хранилище.

        Args:
            session_data: Словарь с ключами `sid` и `api_map`.
        """

    @abstractmethod
    def clear(self) -> None:
        """Полностью удаляет сохраненные сессионные данные из хранилища."""


def _has_session_id(data: object) -> TypeGuard[dict[str, object]]:
    """Проверяет наличие непустого строкового SID в записи кэша."""
    if not isinstance(data, dict):
        return False
    sid = data.get("sid")
    return isinstance(sid, str) and bool(sid.strip())


class EncryptedFileStorage(BaseSessionStorage):
    """Файловое хранилище сессии с шифрованием Fernet и привязкой к хосту."""

    def __init__(self, file_path: Path) -> None:
        """Инициализирует файловое хранилище сессии.

        Args:
            file_path: Путь к файлу хранения сессии.
        """
        self.file_path: Path = file_path
        self._has_snapshot = False
        self._version: FileVersion | None = None

    def _read_session(
        self, cipher: Fernet | None = None
    ) -> tuple[dict[str, object], FileVersion | None]:
        """Читает данные и версию вместе. Отсутствие файла отличается от отказа чтения."""
        try:
            snapshot = read_private(self.file_path, _MAX_SESSION_BYTES)
        except FileNotFoundError:
            return {}, None

        if cipher is None:
            cipher = get_host_cipher()
        try:
            token = snapshot.content
            # Fernet допускает лишние байты в Base64. Для изменения файла важна вся запись.
            if base64.urlsafe_b64encode(base64.urlsafe_b64decode(token)) != token:
                raise ValueError
            data: object = json.loads(cipher.decrypt(token))
            if not _has_session_id(data):
                raise ValueError
        except (InvalidToken, ValueError, RecursionError):
            raise ConfigurationError("Файл кэша не распознан. Проверьте путь к сессии.") from None
        return data, snapshot.version

    def _checked_version(self, cipher: Fernet | None = None) -> FileVersion | None:
        _, current = self._read_session(cipher)
        if self._has_snapshot and current != self._version:
            raise ConfigurationError("Кэш сессии уже изменён другим клиентом.")
        return current

    def invalidate(self) -> None:
        """Сбрасывает SID перед сменой пароля. Чужой файл вызывает ConfigurationError, сбой ОС — OSError."""
        current = self._checked_version()
        if current is not None:
            remove_version(self.file_path, current)
        self._version = None
        self._has_snapshot = True

    def load(self) -> dict[str, Any]:
        """Возвращает сессию или пустой словарь при сбое, сохраняя исходный файл."""
        try:
            data, self._version = self._read_session()
            self._has_snapshot = True
            return data
        except (OSError, ConfigurationError) as exc:
            # Разовый отказ чтения не даёт права менять файл после восстановления доступа.
            self._has_snapshot = True
            self._version = None
            logger.warning("Не удалось прочитать кэш сессии (%s)", type(exc).__name__)
            return {}

    def save(self, session_data: dict[str, Any]) -> None:
        """Записывает сессию с правами 0600. При отказе сохраняет прежний файл и сообщает о сбое."""
        if not _has_session_id(session_data):
            return
        try:
            raw_json = json.dumps(session_data, separators=(",", ":"), ensure_ascii=False)
            cipher = get_host_cipher()
            encrypted = cipher.encrypt(raw_json.encode("utf-8"))
            if len(encrypted) > _MAX_SESSION_BYTES:
                raise ConfigurationError("Превышен размер файла кэша сессии.")
            self._version = write_version(
                self.file_path, encrypted.decode("ascii"), self._checked_version(cipher)
            )
            self._has_snapshot = True
        except (OSError, ValueError, TypeError, RecursionError, OverflowError) as exc:
            logger.warning(
                "Не удалось сохранить зашифрованный файл сессии (%s)", type(exc).__name__
            )

    def clear(self) -> None:
        """Удаляет распознанную сессию. При отказе записывает предупреждение без данных файла."""
        try:
            self.invalidate()
        except (OSError, ConfigurationError) as exc:
            logger.warning("Не удалось удалить файл сессии (%s)", type(exc).__name__)


class KeyringStorage(BaseSessionStorage):
    """Хранилище сессии в системной связке ключей ОС."""

    def __init__(self, service_name: str = "syno_cli", session_key: str = "dsm_session") -> None:
        """Инициализирует хранилище в системном keyring.

        Args:
            service_name: Имя сервиса в связке ключей.
            session_key: Ключ записи сессии.
        """
        self.service_name = service_name
        self.session_key = session_key

    def load(self) -> dict[str, Any]:
        """Извлекает JSON с данными сессии из системного хранилища паролей.

        Returns:
            dict[str, Any]: Словарь сессии или пустой словарь.
        """
        try:
            data = keyring.get_password(self.service_name, self.session_key)
            if not data:
                return {}
            parsed = json.loads(data)
            return dict(parsed) if isinstance(parsed, dict) else {}
        except Exception as exc:
            logger.debug("Не удалось загрузить сессию из keyring (%s)", type(exc).__name__)
            return {}

    def save(self, session_data: dict[str, Any]) -> None:
        """Сохраняет данные сессии в системную связку ключей.

        Args:
            session_data: Словарь с данными сессии.

        Raises:
            KeyringError: Если системная служба ключей недоступна.
        """
        if not session_data:
            return
        try:
            raw_json = json.dumps(session_data)
            keyring.set_password(self.service_name, self.session_key, raw_json)
        except Exception as exc:
            logger.warning("Ошибка записи сессии в системный keyring (%s)", type(exc).__name__)
            raise KeyringError("Не удалось сохранить сессию в keyring.") from None

    def clear(self) -> None:
        """Удаляет запись сессии из системной связки ключей."""
        try:
            keyring.delete_password(self.service_name, self.session_key)
        except Exception as exc:
            logger.debug("Запись сессии в keyring не удалена (%s)", type(exc).__name__)


def profile_session(key: str) -> KeyringStorage:
    """Возвращает отдельное хранилище SID по ключу именованного профиля."""
    return KeyringStorage(service_name=f"syno_cli.{key}")


def clear_profile_session(key: str | None) -> None:
    """Удаляет SID из keyring и проверяет результат. Ошибки службы передаются вызывающему."""
    storage = profile_session(key) if key else KeyringStorage()
    delete_entry(storage.service_name, storage.session_key)


def get_session_storage(
    backend: str,
    file_path: Path,
    service_name: str = "syno_cli",
) -> BaseSessionStorage:
    """Фабричная функция выбора и инициализации бэкенда хранения сессии.

    Args:
        backend: Выбранный режим хранения (`'auto'`, `'file'` или `'keyring'`).
        file_path: Путь к файлу кэша для файлового бэкенда.
        service_name: Имя сервиса для системной связки ключей.

    Returns:
        BaseSessionStorage: Экземпляр `KeyringStorage` или `EncryptedFileStorage`.
    """
    backend_norm = backend.strip().lower()
    if backend_norm == "keyring":
        return KeyringStorage(service_name=service_name)
    if backend_norm == "file":
        return EncryptedFileStorage(file_path)

    if is_keyring_available():
        return KeyringStorage(service_name=service_name)
    return EncryptedFileStorage(file_path)
