"""Закрытые файлы локальных настроек и зашифрованных данных."""

import os
import stat
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import NamedTemporaryFile

from syno_cli.constants import SECURE_FILE_PERMISSIONS
from syno_cli.exceptions import ConfigurationError

if sys.platform != "win32":
    import fcntl


@dataclass(frozen=True, slots=True)
class FileVersion:
    """Идентификатор файла и признаки изменения его содержимого."""

    device: int
    inode: int
    size: int
    modified_ns: int
    owner: int
    mode: int


@dataclass(frozen=True, slots=True)
class PrivateFile:
    """Байты файла и версия того же открытого дескриптора."""

    content: bytes = field(repr=False)
    version: FileVersion


def _version(info: os.stat_result) -> FileVersion:
    if not stat.S_ISREG(info.st_mode):
        raise ConfigurationError("Проверьте тип файла локального хранилища.")
    return FileVersion(
        info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_uid, info.st_mode
    )


def _require_version(info: os.stat_result, expected: FileVersion) -> None:
    if _version(info) != expected:
        raise ConfigurationError("Файл локального хранилища изменился. Повторите операцию.")


def private_opener(path: str, flags: int) -> int:
    """Открывает путь с флагами open и режимом 0600. Ошибки ОС передаются вызывающему."""
    return os.open(path, flags, SECURE_FILE_PERMISSIONS)


def _read_opener(path: str, flags: int) -> int:
    # Между lstat и открытием вместо файла может появиться ссылка или именованный канал.
    if sys.platform != "win32":
        flags |= os.O_NOFOLLOW | os.O_NONBLOCK
    return os.open(path, flags)


def _require_secret_access(version: FileVersion) -> None:
    if sys.platform == "win32":
        return
    if version.owner != os.geteuid() or version.mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise ConfigurationError("Проверьте владельца файла секретов и установите права 0600.")


def read_private(path: Path, limit: int, *, is_secret: bool = False) -> PrivateFile:
    """Возвращает до limit байт и версию обычного файла без перехода по ссылке.

    Для is_secret на POSIX требуется владелец с эффективным UID процесса
    и отсутствие прав группы и остальных пользователей.

    Raises:
        ConfigurationError: Неверный тип или права, превышение лимита или смена файла.
        OSError: Невозможно получить доступ к файлу.
    """
    expected = _version(path.lstat())
    if is_secret:
        _require_secret_access(expected)
    if expected.size > limit:
        raise ConfigurationError("Превышен размер файла локального хранилища.")
    try:
        with open(path, "rb", opener=_read_opener) as stream:
            _require_version(os.fstat(stream.fileno()), expected)
            data = stream.read(limit + 1)
            _require_version(os.fstat(stream.fileno()), expected)
        _require_version(path.lstat(), expected)
    except FileNotFoundError:
        # Только отсутствие при первом lstat разрешает переход к настройкам по умолчанию.
        raise ConfigurationError("Файл локального хранилища исчез при чтении.") from None
    if len(data) > limit or len(data) != expected.size:
        raise ConfigurationError("Изменился размер файла локального хранилища.")
    return PrivateFile(data, expected)


@contextmanager
def _staged_file(path: Path, content: str) -> Iterator[Path]:
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = NamedTemporaryFile(
        mode="w", encoding="utf-8", newline="\n", dir=path.parent, delete=False
    )
    temporary = Path(stream.name)
    try:
        with stream:
            stream.write(content)
        yield temporary
    finally:
        temporary.unlink(missing_ok=True)


def replace_private(path: Path, content: str) -> None:
    """Атомарно заменяет файл UTF-8 по указанному пути. При сбое передаёт OSError."""
    with _staged_file(path, content) as temporary:
        temporary.replace(path)


@contextmanager
def locked_version(path: Path, expected: FileVersion) -> Iterator[None]:
    """Блокирует указанную версию без ожидания и освобождает её при выходе.

    Raises:
        ConfigurationError: Путь указывает на другую версию.
        OSError: Невозможно получить блокировку или открыть файл.
    """
    if sys.platform == "win32":
        # Windows запрещает замену открытого файла. Система удаляет блокировку при закрытии.
        lock = path.with_name(path.name + ".lock")
        with open(lock, "xb", opener=_temporary_opener):
            _require_version(path.lstat(), expected)
            yield
    else:
        with open(path, "rb", opener=_read_opener) as stream:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            _require_version(os.fstat(stream.fileno()), expected)
            _require_version(path.lstat(), expected)
            yield


if sys.platform == "win32":

    def _temporary_opener(path: str, flags: int) -> int:
        return private_opener(path, flags | os.O_TEMPORARY)


def write_version(path: Path, content: str, expected: FileVersion | None) -> FileVersion:
    """Публикует UTF-8 и возвращает версию. При expected=None разрешено только создание.

    Raises:
        ConfigurationError: Содержимое или тип файла изменились.
        OSError: Файл занят, уже появился или недоступен для записи.
    """
    with _staged_file(path, content) as temporary:
        version = _version(temporary.stat())
        if expected is not None:
            with locked_version(path, expected):
                temporary.replace(path)
        elif sys.platform == "win32":
            temporary.rename(path)
        else:
            # В отличие от rename на POSIX создание ссылки не затирает занятый путь.
            path.hardlink_to(temporary)
        return version


def unlink_locked(path: Path, expected: FileVersion) -> None:
    """Повторно сверяет версию под блокировкой и удаляет файл.

    Raises:
        ConfigurationError: После получения блокировки файл изменился.
        OSError: Невозможно проверить или удалить файл.
    """
    _require_version(path.lstat(), expected)
    path.unlink()


def remove_version(path: Path, expected: FileVersion) -> None:
    """Удаляет только указанную версию. При конфликте вызывает ConfigurationError или OSError."""
    with locked_version(path, expected):
        unlink_locked(path, expected)
