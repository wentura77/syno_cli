"""Ожидаемые свойства файла до атомарной замены локальной копии."""

import re
from dataclasses import dataclass

from syno_cli.exceptions import ConfigurationError, TransferIntegrityError


@dataclass(frozen=True, slots=True)
class FileIntegrity:
    """Ожидаемый SHA-256 в hex и размер в байтах. Неверный формат вызывает ConfigurationError."""

    sha256: str | None = None
    size: int | None = None

    def __post_init__(self) -> None:
        if self.sha256 is not None and not re.fullmatch(r"[a-fA-F0-9]{64}", self.sha256):
            raise ConfigurationError("Укажите SHA-256 из 64 шестнадцатеричных символов.")
        if self.size is not None and self.size < 0:
            raise ConfigurationError("Размер файла не может быть отрицательным.")

    def check(self, size: int, digest: str | None) -> None:
        """Сверяет размер в байтах и SHA-256. Расхождение вызывает TransferIntegrityError."""
        if self.size is not None and self.size != size:
            raise TransferIntegrityError("Размер файла не совпадает с ожидаемым.")
        if self.sha256 is not None and self.sha256.lower() != digest:
            raise TransferIntegrityError("SHA-256 файла не совпадает с ожидаемым.")
