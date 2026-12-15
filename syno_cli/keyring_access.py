"""Проверяемые операции с отдельными записями системной связки ключей."""

from collections.abc import Callable

import keyring
from keyring.backends import fail, null
from keyring.errors import KeyringError

from syno_cli.exceptions import ConfigurationError


def is_keyring_available(*, is_strict: bool = False) -> bool:
    """Проверяет доступность keyring. В строгом режиме сбой инициализации вызывает KeyringError."""
    try:
        backend = keyring.get_keyring()
    except Exception:
        if is_strict:
            raise KeyringError("Не удалось определить хранилище keyring.") from None
        return False
    # Встроенные null и fail имеют одинаковое имя класса Keyring.
    return (
        not isinstance(backend, (fail.Keyring, null.Keyring))
        and "chainer" not in type(backend).__name__.lower()
    )


def read_entry(service: str, account: str) -> str | None:
    """Читает запись или возвращает None при её отсутствии. Отказ службы вызывает KeyringError."""
    try:
        if isinstance(keyring.get_keyring(), null.Keyring):
            raise KeyringError("Отключено системное хранилище.")
        value = keyring.get_password(service, account)
        if value is not None and not isinstance(value, str):
            raise KeyringError("Неизвестный формат записи.")
        return value
    except Exception:
        raise KeyringError("Не удалось прочитать запись keyring.") from None


def write_entry(service: str, account: str, value: str) -> None:
    """Сохраняет запись. При сбое или несовпадении вызывает KeyringError или ConfigurationError."""
    try:
        keyring.set_password(service, account, value)
    except Exception:
        raise KeyringError("Не удалось записать данные в keyring.") from None
    if read_entry(service, account) != value:
        raise ConfigurationError("Хранилище keyring не подтвердило запись.")


def delete_entry(
    service: str, account: str, *, check_current: Callable[[str | None], None] | None = None
) -> None:
    """Удаляет запись после проверки текущего значения и подтверждает отсутствие.

    Raises:
        ConfigurationError: Проверка отклонила запись или удаление не подтверждено.
        KeyringError: Системная служба недоступна.
    """
    current = read_entry(service, account)
    if check_current is not None:
        check_current(current)
    if current is None:
        return
    try:
        keyring.delete_password(service, account)
    except Exception:
        raise KeyringError("Не удалось удалить запись keyring.") from None
    if read_entry(service, account) is not None:
        raise ConfigurationError("Хранилище keyring не подтвердило удаление записи.")
