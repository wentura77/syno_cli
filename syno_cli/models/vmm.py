"""Виртуальные машины, образы и ресурсы кластера Synology VMM."""

from pydantic import Field

from syno_cli.models.base import Count, DsmModel


class Guest(DsmModel):
    """Виртуальная машина с количеством vCPU и объёмом RAM в МиБ."""

    guest_id: str | int | None = None
    guest_name: str | None = None
    status: str | int | None = None
    vcpu_num: Count = 0
    vram_size: Count = 0


class VirtualImage(DsmModel):
    """Образ VMM и его размер в байтах."""

    image_name: str | None = None
    image_id: int | str | None = None
    name: str | None = None
    id: int | str | None = None
    type: str | int | None = None
    status: str | int | None = None
    size: Count = 0


class ClusterResource(DsmModel):
    """Идентификатор и имя ресурса в кластере VMM."""

    id: str
    name: str = ""


class Host(ClusterResource):
    """Узел виртуализации."""

    id: str = Field(alias="host_id")
    name: str = Field(default="", alias="host_name")


class Repository(ClusterResource):
    """Хранилище виртуальных дисков."""

    id: str = Field(alias="repo_id")
    name: str = Field(default="", alias="repo_name")


class Network(ClusterResource):
    """Виртуальная сеть."""

    id: str = Field(alias="network_id")
    name: str = Field(default="", alias="network_name")
