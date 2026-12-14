"""Неизменяемые планы запуска Docker. Секреты исключены из repr и сериализации."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

MAX_FILE_BYTES = 1024 * 1024


class _Model(BaseModel):
    """Проверенные поля плана без неизвестных параметров DSM."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)


class ImageReference(_Model):
    """Репозиторий с необязательным портом реестра и отдельным тегом."""

    repository: str
    tag: str


class PortBinding(_Model):
    """Публикация порта контейнера на NAS."""

    host_port: int = Field(ge=1, le=65535)
    container_port: int = Field(ge=1, le=65535)
    protocol: Literal["tcp", "udp"]


class VolumeBinding(_Model):
    """Привязка пути на NAS к каталогу или файлу контейнера."""

    host_volume_file: str
    mount_point: str
    type: Literal["bind"] = "bind"


class Variable(_Model):
    """Переменная окружения с закрытым значением."""

    key: str
    value: str = Field(exclude=True, repr=False)


class ContainerPlan(_Model):
    """План создания контейнера с именами переменных для предпросмотра."""

    name: str
    image: str
    is_auto_start: bool
    port_bindings: tuple[PortBinding, ...]
    volume_bindings: tuple[VolumeBinding, ...]
    env_variables: tuple[Variable, ...]


class ComposeSummary(_Model):
    """Результат структурной проверки YAML и .env без исходного текста."""

    services: tuple[str, ...]
    env_keys: tuple[str, ...]


class ComposePlan(ComposeSummary):
    """План развёртывания проекта с исходным текстом только для отправки в DSM."""

    name: str
    share_path: str | None
    content: str = Field(exclude=True, repr=False)
    env_content: str | None = Field(exclude=True, repr=False)
