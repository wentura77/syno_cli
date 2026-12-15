"""Данные Container Manager и проектов Docker Compose."""

from pydantic import Field

from syno_cli.models.base import ApiData, Count, DsmModel


class Container(DsmModel):
    """Имя, образ и состояние контейнера."""

    name: str | None = None
    image: str | None = None
    status: str | None = None
    cpu_priority: int | str | None = None
    memory: Count = 0


class DockerImage(DsmModel):
    """Репозиторий, теги и размер образа в байтах."""

    repository: str | None = None
    tags: list[str] = Field(default_factory=list)
    size: Count = 0


class ContainerStats(DsmModel):
    """Нагрузка CPU, память и счётчики обмена данными в байтах."""

    name: str | None = None
    container_name: str | None = None
    cpu: int | float | str = 0
    cpu_percent: int | float | str = 0
    memory: Count | str = 0
    memory_usage: Count | str = 0
    network_rx_bytes: Count = 0
    network_tx_bytes: Count = 0
    io_read_bytes: Count = 0
    io_write_bytes: Count = 0
    net_rx: Count = 0
    net_tx: Count = 0
    io_read: Count = 0
    io_write: Count = 0


class ComposeProject(DsmModel):
    """Состав и состояние проекта Docker Compose."""

    name: str | None = None
    status: str | None = None
    path: str | None = None
    share_path: str | None = None
    services: list[str | int | ApiData] = Field(default_factory=list)
    containers: list[str | int | ApiData] = Field(default_factory=list)


class DockerLog(DsmModel):
    """Структурированная запись журнала контейнера."""

    stream: str | None = None
    text: str | None = Field(default=None, repr=False)
    log: str | None = Field(default=None, repr=False)
    msg: str | None = Field(default=None, repr=False)


class DockerLogs(DsmModel):
    """Последовательность текстовых или структурированных записей журнала."""

    logs: list[str | DockerLog] = Field(default_factory=list, repr=False)


class ContainerProfile(DsmModel):
    """Настройки запуска контейнера в DSM."""

    name: str | None = None
    image: str | None = None
    memory_limit: Count | None = None
    cmd: str | list[str] | None = Field(default=None, repr=False)
    cpu_priority: int | str | None = None
    enabled: bool | int | None = None
    is_auto_start: bool | int | None = None
    network_mode: str | None = None
    port_bindings: list[ApiData] = Field(default_factory=list)
    volume_bindings: list[ApiData] = Field(default_factory=list)
    env_variables: list[ApiData] = Field(default_factory=list, repr=False)


class NetworkSettings(DsmModel):
    """Сети и привязки портов Docker Engine."""

    ip_address: str | None = Field(default=None, alias="IPAddress")
    mac_address: str | None = Field(default=None, alias="MacAddress")
    networks: dict[str, ApiData | None] = Field(default_factory=dict, alias="Networks")
    ports: dict[str, list[ApiData] | None] = Field(default_factory=dict, alias="Ports")


class DockerConfig(DsmModel):
    """Параметры образа Docker и команды запуска."""

    image: str | None = Field(default=None, alias="Image")
    cmd: str | list[str] | None = Field(default=None, alias="Cmd", repr=False)
    env: list[str] | None = Field(default=None, alias="Env", repr=False)


class HostConfig(DsmModel):
    """Лимит памяти в байтах и относительный вес CPU контейнера."""

    memory: Count = Field(default=0, alias="Memory")
    cpu_shares: Count = Field(default=0, alias="CpuShares")


class ContainerDetails(DsmModel):
    """Состояние и конфигурация Docker Engine."""

    name: str | None = Field(default=None, alias="Name")
    status: str | None = None
    exe_cmd: str | list[str] | None = Field(default=None, repr=False)
    config: DockerConfig = Field(default_factory=DockerConfig, alias="Config", repr=False)
    state: ApiData = Field(default_factory=dict, alias="State")
    host_config: HostConfig = Field(default_factory=HostConfig, alias="HostConfig")
    networks: NetworkSettings = Field(default_factory=NetworkSettings, alias="NetworkSettings")
    mounts: list[ApiData] = Field(default_factory=list, alias="Mounts")


class ContainerInspection(DsmModel):
    """Описание контейнера в плоском или вложенном формате DSM."""

    name: str | None = None
    image: str | None = None
    memory_limit: Count | None = None
    profile: ContainerProfile = Field(default_factory=ContainerProfile, repr=False)
    details: ContainerDetails = Field(default_factory=ContainerDetails, repr=False)
