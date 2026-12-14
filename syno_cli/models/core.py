"""Состояние NAS, загрузка ресурсов и хранилища DSM."""

from pydantic import Field

from syno_cli.models.base import Count, DsmModel


class SystemInfo(DsmModel):
    """Модель NAS, версия DSM, температура в °C и аптайм в секундах или ЧЧ:ММ:СС."""

    model: str | None = None
    firmware_ver: str | None = None
    version_string: str | None = None
    sys_temp: int | float | str | None = None
    cpu_temp: int | float | str | None = None
    up_time: int | str = 0


class CpuUsage(DsmModel):
    """Доли процессорного времени в процентах."""

    user_load: Count = 0
    system_load: Count = 0

    @property
    def load_percent(self) -> int:
        """Возвращает суммарную нагрузку пользовательских и системных процессов в процентах."""
        return int(self.user_load) + int(self.system_load)


class MemoryUsage(DsmModel):
    """Загрузка оперативной памяти в процентах и объёмы в КиБ."""

    real_usage: Count = 0
    total_real: Count = 0
    avail_real: Count = 0


class Utilization(DsmModel):
    """Текущая загрузка процессора и памяти."""

    cpu: CpuUsage = Field(default_factory=CpuUsage)
    memory: MemoryUsage = Field(default_factory=MemoryUsage)


class Disk(DsmModel):
    """Физический накопитель с ёмкостью в байтах и температурой в °C."""

    id: str | int | None = None
    name: str | None = None
    model: str | None = None
    serial: str | None = Field(default=None, repr=False)
    size_total: Count = 0
    temp: int | float | str | None = None
    status: str | None = None
    smart_status: str | None = None


class Capacity(DsmModel):
    """Общая и занятая ёмкость хранилища в байтах."""

    total: Count = 0
    used: Count = 0


class StorageUnit(DsmModel):
    """Пул RAID или логический том NAS."""

    id: str | int | None = None
    status: str | None = None
    raid_type: str | None = None
    device_type: str | None = None
    size: Capacity | Count | None = None
    size_total: Count | None = None
    size_used: Count | None = None


class StorageInfo(DsmModel):
    """Физические диски, пулы и тома, доступные текущему пользователю."""

    disks: list[Disk] = Field(default_factory=list)
    storage_pools: list[StorageUnit] = Field(default_factory=list, alias="storagePools")
    volumes: list[StorageUnit] = Field(default_factory=list)
