"""Версии зашифрованных записей и разделение ключей пароля и сессии."""

import base64
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final, Literal

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from syno_cli.exceptions import ConfigurationError
from syno_cli.private_files import read_private

_KEY_BYTES: Final = 32
_PREFIX: Final = b"syno-v2:"
_KEY_VARIABLE: Final = "SYNO_FILE_KEY_PATH"
Purpose = Literal["credentials", "session"]


def _read_key(path: Path) -> bytes:
    if not path.is_absolute():
        raise ConfigurationError("Укажите абсолютный путь в SYNO_FILE_KEY_PATH.")
    try:
        key = read_private(path, _KEY_BYTES, is_secret=True).content
    except (OSError, ConfigurationError, ValueError):
        raise ConfigurationError(
            "Проверьте доступ и права файла ключа SYNO_FILE_KEY_PATH."
        ) from None
    if len(key) != _KEY_BYTES:
        raise ConfigurationError("Файл ключа должен содержать 32 байта.")
    return key


def _derive_cipher(key: bytes, fingerprint: bytes, purpose: Purpose) -> Fernet:
    kdf = HKDF(
        algorithm=hashes.SHA256(),
        length=_KEY_BYTES,
        salt=fingerprint,
        info=_PREFIX + purpose.encode("ascii"),
    )
    return Fernet(base64.urlsafe_b64encode(kdf.derive(key)))


@dataclass(frozen=True, slots=True)
class FileCipher:
    """Снимок ключей одной операции чтения или обновления файла."""

    legacy: Fernet = field(repr=False)
    protected: Fernet | None = field(repr=False)

    def encrypt(self, data: bytes) -> bytes:
        """Возвращает токен Fernet с маркером версии при наличии внешнего ключа."""
        if self.protected is None:
            return self.legacy.encrypt(data)
        return _PREFIX + self.protected.encrypt(data)

    def decrypt(self, token: bytes) -> bytes:
        """Возвращает байты записи. Неверный формат, ключ или подпись вызывают InvalidToken."""
        cipher = self.legacy
        if token.startswith(_PREFIX):
            if self.protected is None:
                raise InvalidToken
            cipher = self.protected
            token = token.removeprefix(_PREFIX)
        # Декодер Fernet может пропустить посторонние байты вокруг корректной записи.
        try:
            if base64.urlsafe_b64encode(base64.urlsafe_b64decode(token)) != token:
                raise InvalidToken
        except ValueError:
            raise InvalidToken from None
        return cipher.decrypt(token)


def file_cipher(legacy: Fernet, fingerprint: Callable[[], bytes], purpose: Purpose) -> FileCipher:
    """Создаёт шифратор для типа записи. Ошибка параметров ключа вызывает ConfigurationError."""
    path = os.environ.get(_KEY_VARIABLE)
    if path is None:
        return FileCipher(legacy, None)
    return FileCipher(legacy, _derive_cipher(_read_key(Path(path)), fingerprint(), purpose))
