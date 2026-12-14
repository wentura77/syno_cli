"""Ограниченное чтение локальных файлов для развёртывания на NAS."""

from pathlib import Path

from syno_cli.exceptions import ComposeFileNotFoundError, ConfigurationError
from syno_cli.models.deployment import MAX_FILE_BYTES


def _read(path: Path, label: str) -> str:
    location = path.expanduser()
    if not location.is_file():
        if label == "compose":
            raise ComposeFileNotFoundError("Файл compose не найден.")
        raise ConfigurationError("Файл окружения не найден.")
    try:
        with location.open("rb") as stream:
            data = stream.read(MAX_FILE_BYTES + 1)
        if len(data) > MAX_FILE_BYTES:
            raise ConfigurationError(f"Файл {label} превышает 1 МиБ.")
        return data.decode("utf-8-sig")
    except (OSError, UnicodeDecodeError):
        raise ConfigurationError(f"Не удалось прочитать файл {label} в UTF-8.") from None


def read_compose(path: Path) -> str:
    """Читает YAML в UTF-8. Ошибки дают ComposeFileNotFoundError или ConfigurationError."""
    return _read(path, "compose")


def read_environment(path: Path | None) -> str | None:
    """Читает явно заданный файл переменных или вызывает ConfigurationError при ошибке."""
    return _read(path, ".env") if path is not None else None
