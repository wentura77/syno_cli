"""Локальная структурная проверка Compose без подстановки переменных и выполнения YAML."""

import re
from collections.abc import Iterator

import yaml
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode

from syno_cli.deployment import absolute_path, check_text, environment
from syno_cli.exceptions import ConfigurationError
from syno_cli.models.deployment import ComposePlan, ComposeSummary

_PROJECT = re.compile(r"[a-z0-9][a-z0-9_-]*")
_SERVICE = re.compile(r"[a-zA-Z0-9._-]+")
_MAX_DEPTH = 64
_MAX_NODES = 50_000
_TAGS = frozenset(
    f"tag:yaml.org,2002:{tag}"
    for tag in ("str", "int", "float", "bool", "null", "map", "seq", "merge")
)


def _mapping(node: Node) -> dict[str, Node]:
    if not isinstance(node, MappingNode):
        raise ConfigurationError("Ожидается отображение YAML в Compose.")
    fields: dict[str, Node] = {}
    for key, value in node.value:
        if not isinstance(key, ScalarNode) or key.tag not in _TAGS or key.value in fields:
            raise ConfigurationError("Недопустимый или повторный ключ YAML в Compose.")
        fields[key.value] = value
    return fields


def _walk(node: Node, depth: int = 0) -> Iterator[Node]:
    # Ограничиваем и раскрытие повторных ссылок, включая циклические якоря.
    if depth > _MAX_DEPTH or node.tag not in _TAGS:
        raise ConfigurationError("Неподдерживаемый тег или слишком глубокая вложенность YAML.")
    yield node
    if isinstance(node, MappingNode):
        for child in _mapping(node).values():
            yield from _walk(child, depth + 1)
    if isinstance(node, SequenceNode):
        for child in node.value:
            yield from _walk(child, depth + 1)


def _check_service(name: str, service: Node) -> None:
    if not _SERVICE.fullmatch(name) or not isinstance(service, MappingNode):
        raise ConfigurationError("Проверьте имя и структуру сервиса Compose.")
    fields = _mapping(service)
    if not fields:
        raise ConfigurationError("Пустое описание сервиса Compose.")
    image = fields.get("image")
    if image is not None and (not isinstance(image, ScalarNode) or not image.value.strip()):
        raise ConfigurationError("Поле image должно содержать имя образа.")
    for key in ("ports", "volumes"):
        if key in fields and not isinstance(fields[key], SequenceNode):
            raise ConfigurationError(f"Поле {key} должно быть списком.")


def _services(content: str) -> tuple[str, ...]:
    check_text(content)
    try:
        # Разбираем только узлы. Конструкторы YAML и преобразования типов не нужны.
        document = yaml.compose(content, Loader=yaml.BaseLoader)
    except (yaml.YAMLError, RecursionError):
        raise ConfigurationError("Ошибка синтаксиса YAML в файле Compose.") from None
    if document is None:
        raise ConfigurationError("Файл Compose пуст.")
    for count, _ in enumerate(_walk(document), 1):
        if count > _MAX_NODES:
            raise ConfigurationError("Слишком много узлов в файле Compose.")
    section = _mapping(document).get("services")
    if section is None or not (services := _mapping(section)):
        raise ConfigurationError("В Compose требуется непустой раздел services.")
    for name, service in services.items():
        _check_service(name, service)
    return tuple(services)


def validate_compose(compose_content: str, env_content: str | None = None) -> ComposeSummary:
    """Возвращает имена сервисов и ключи окружения. Ошибка структуры даёт ConfigurationError."""
    return ComposeSummary(
        services=_services(compose_content), env_keys=tuple(environment(env_content))
    )


def prepare_project(
    name: str, compose_content: str, env_content: str | None = None, share_path: str | None = None
) -> ComposePlan:
    """Проверяет имя, тексты YAML и .env и путь NAS. Ошибка даёт ConfigurationError.

    Возвращает план со списком сервисов, сохраняя исходные тексты для отправки в DSM.
    """
    if not _PROJECT.fullmatch(name):
        raise ConfigurationError("Имя проекта должно соответствовать [a-z0-9][a-z0-9_-]*.")
    summary = validate_compose(compose_content, env_content)
    return ComposePlan(
        name=name,
        services=summary.services,
        content=compose_content,
        env_content=env_content,
        env_keys=summary.env_keys,
        share_path=absolute_path(share_path) if share_path is not None else None,
    )
