"""Подготовка локального файла и проверка конфликтов при завершении скачивания."""

import stat
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import IO

from syno_cli.exceptions import ConfigurationError


@dataclass(frozen=True, slots=True)
class _Version:
    """Признаки замены файла или изменения содержимого без чтения локальной копии."""

    device: int
    inode: int
    size: int
    modified_ns: int
    changed_ns: int


def _version(path: Path) -> _Version | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise ConfigurationError("Для скачивания укажите обычный файл без символической ссылки.")
    return _Version(info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


@dataclass(frozen=True, slots=True)
class DownloadTarget:
    """Один снимок назначения для всех попыток скачивания, включая повтор после входа."""

    path: Path
    original: _Version | None

    @classmethod
    def capture(cls, path: Path) -> "DownloadTarget":
        """Запоминает состояние пути. Небезопасный тип вызывает ConfigurationError, сбой ОС — OSError."""
        return cls(path, _version(path))

    def _publish(self, temporary: Path) -> None:
        if self.original is None:
            # В POSIX rename может затереть файл, появившийся во время передачи.
            if sys.platform == "win32":
                temporary.rename(self.path)
            else:
                self.path.hardlink_to(temporary)
            return
        if _version(self.path) != self.original:
            raise FileExistsError("Файл назначения изменился во время скачивания.")
        temporary.replace(self.path)

    @contextmanager
    def stage(self) -> Iterator[IO[bytes]]:
        """Даёт временный поток. При конфликте или ошибке записи вызывает OSError или ConfigurationError."""
        stream = NamedTemporaryFile(dir=self.path.parent, suffix=".part", delete=False)
        temporary = Path(stream.name)
        try:
            with stream:
                yield stream
            self._publish(temporary)
        finally:
            temporary.unlink(missing_ok=True)
