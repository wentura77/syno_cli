"""Определение версии SDK и CLI для исходного дерева и установленных пакетов."""

import tomllib
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

_DISTRIBUTION = "syno-cli"


def _source_version(path: Path) -> str | None:
    try:
        with path.open("rb") as stream:
            project = tomllib.load(stream).get("project")
    except (OSError, ValueError):
        return None
    if not isinstance(project, dict) or project.get("name") != _DISTRIBUTION:
        return None
    value = project.get("version")
    if not isinstance(value, str) or not value or not value.isprintable():
        return None
    return value


def _resolve_version(root: Path) -> str:
    # После переключения ветки метаданные editable-установки могут отставать от исходников.
    source = _source_version(root / "pyproject.toml")
    if source is not None:
        return source
    try:
        return version(_DISTRIBUTION)
    except PackageNotFoundError:
        return "unknown"


__version__ = _resolve_version(Path(__file__).resolve().parents[1])
