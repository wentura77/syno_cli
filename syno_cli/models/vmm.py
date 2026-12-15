"""Виртуальные машины, образы и ресурсы кластера Synology VMM."""

import re
from typing import Literal, TypeAlias

from pydantic import BaseModel, ConfigDict, Field, field_validator

from syno_cli.constants import (
    DEFAULT_VMM_CPU_WEIGHT,
    DEFAULT_VMM_DISK_GB,
    DEFAULT_VMM_RAM_MB,
    DEFAULT_VMM_VNIC_VIRTIO,
)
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

    @field_validator("id", "name")
    @classmethod
    def _printable(cls, value: str) -> str:
        if not value.isprintable():
            raise ValueError("Недопустимый идентификатор ресурса VMM.")
        return value

    @field_validator("id")
    @classmethod
    def _nonempty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Пустой ID ресурса VMM.")
        return value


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


class _PlanModel(BaseModel):
    """Строгий контракт планирования без дополнительных полей ответа NAS."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)


class ResourceRef(_PlanModel):
    """Публичные поля ресурса VMM без дополнительных данных DSM."""

    id: str
    name: str


ResourceKind: TypeAlias = Literal["hosts", "repositories", "networks"]


class ClusterResources(_PlanModel):
    """Списки ресурсов. None означает отсутствие списка в этой версии API."""

    hosts: tuple[ResourceRef, ...] | None
    repositories: tuple[ResourceRef, ...] | None
    networks: tuple[ResourceRef, ...] | None


class GuestSpec(_PlanModel):
    """Параметры ВМ до обращения к NAS. Память в МиБ, диск в ГиБ.

    При ошибках типа, размера, имени или MAC-адреса возникает ValidationError.
    """

    # model_copy(update=...) в Pydantic пропускает проверку обновлённых полей.
    model_config = ConfigDict(revalidate_instances="always")

    name: str
    vcpu_num: int = Field(default=1, gt=0)
    vram_size_mb: int = Field(default=DEFAULT_VMM_RAM_MB, gt=0)
    disk_size_gb: int = Field(default=DEFAULT_VMM_DISK_GB, gt=0)
    host: str | None = None
    storage_name: str | None = None
    network: str | None = None
    iso_image_name: str | None = None
    auto_start: bool = False
    autorun: bool = False
    sync_time: bool = True
    is_windows: bool = False
    desc: str = Field(default="", repr=False, exclude=True)
    mac: str | None = None
    vnic_type: int = Field(default=DEFAULT_VMM_VNIC_VIRTIO, ge=0)
    cpu_passthrough: bool = True
    hyperv: bool = True
    cpu_weight: int = Field(default=DEFAULT_VMM_CPU_WEIGHT, gt=0)
    cpu_pin: int = Field(default=0, ge=0)

    @field_validator("name", "host", "storage_name", "network", "iso_image_name")
    @classmethod
    def _identifier(cls, value: str | None) -> str | None:
        if value is not None and (not value.strip() or not value.isprintable()):
            raise ValueError("Укажите непустое имя без управляющих символов.")
        return value

    @field_validator("mac")
    @classmethod
    def _address(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not re.fullmatch(r"(?:[a-fA-F0-9]{2}:){5}[a-fA-F0-9]{2}", value):
            raise ValueError("Ожидается MAC-адрес из шести пар цифр через двоеточие.")
        address = bytes.fromhex(value.replace(":", ""))
        if address[0] & 1 or not any(address):
            raise ValueError("Ожидается ненулевой индивидуальный MAC-адрес.")
        return value.lower()


class GuestPlan(_PlanModel):
    """Запрошенная конфигурация и размещение по текущим спискам ресурсов NAS."""

    spec: GuestSpec
    host: ResourceRef | None
    repository: ResourceRef | None
    network: ResourceRef | None
    unavailable: tuple[ResourceKind, ...]
    has_ambiguous_storage_name: bool = Field(default=False, exclude=True)
