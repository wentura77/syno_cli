"""Неизменяемые пороги и типизированный отчёт о состоянии одного или нескольких NAS."""

from collections.abc import Iterable
from enum import StrEnum
from typing import Literal, Self, TypeAlias

from pydantic import BaseModel, ConfigDict, Field, model_validator


class HealthLevel(StrEnum):
    """Итог проверки или группы проверок в порядке возрастания приоритета."""

    OK = "ok"
    UNKNOWN = "unknown"
    WARNING = "warning"
    CRITICAL = "critical"


class Metric(StrEnum):
    """Стабильные идентификаторы для фильтрации проверок в JSON."""

    SYSTEM_TEMP = "system_temp"
    CPU_TEMP = "cpu_temp"
    DISK_TEMP = "disk_temp"
    DISK = "disk"
    SMART = "smart"
    RAID = "raid"
    VOLUME = "volume"
    VOLUME_USAGE = "volume_usage"
    CONNECTION = "connection"
    SYSTEM = "system"
    STORAGE = "storage"


class _Model(BaseModel):
    """Строгий контракт отчёта без дополнительных полей ответа DSM."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", allow_inf_nan=False)


class Limits(_Model):
    """Включительные пороги предупреждения и тревоги в °C или процентах."""

    warning: int = Field(gt=0)
    critical: int = Field(gt=0)

    @model_validator(mode="after")
    def _order(self) -> Self:
        if self.warning >= self.critical:
            raise ValueError("Порог предупреждения должен быть ниже критического.")
        return self

    def level(self, value: float) -> HealthLevel:
        """Возвращает уровень по показателю в единицах порогов."""
        if value >= self.critical:
            return HealthLevel.CRITICAL
        if value >= self.warning:
            return HealthLevel.WARNING
        return HealthLevel.OK


class HealthThresholds(_Model):
    """Пороги температур NAS, CPU и дисков в °C и заполнения томов в процентах."""

    system: Limits = Limits(warning=65, critical=80)
    cpu: Limits = Limits(warning=80, critical=90)
    disk: Limits = Limits(warning=50, critical=60)
    volume: Limits = Limits(warning=85, critical=95)

    @model_validator(mode="after")
    def _percent(self) -> Self:
        if self.volume.critical > 100:
            raise ValueError("Заполнение тома не может превышать 100%.")
        return self


FailureReason: TypeAlias = Literal["auth", "api", "timeout", "configuration", "http", "network"]


class HealthCheck(_Model):
    """Значение одной метрики или безопасная причина отсутствия результата."""

    metric: Metric
    status: HealthLevel
    device: str | None = None
    value: str | float | None = None
    raid_type: str | None = None
    error: FailureReason | None = None
    code: int | None = None


def _highest(levels: Iterable[HealthLevel]) -> HealthLevel:
    priority = tuple(HealthLevel)
    return max(levels, key=priority.index, default=HealthLevel.UNKNOWN)


class NasHealth(_Model):
    """Проверки одного профиля без учётных данных, адреса и серийных номеров."""

    profile: str
    checks: tuple[HealthCheck, ...]
    status: HealthLevel

    @classmethod
    def summarize(cls, profile: str, checks: Iterable[HealthCheck]) -> Self:
        """Собирает проверки одного NAS и вычисляет наиболее серьёзное состояние."""
        items = tuple(checks)
        return cls(profile=profile, checks=items, status=_highest(item.status for item in items))


class HealthReport(_Model):
    """Сводка с применёнными порогами и результатами в порядке запроса."""

    thresholds: HealthThresholds
    profiles: tuple[NasHealth, ...]
    status: HealthLevel

    @classmethod
    def summarize(cls, thresholds: HealthThresholds, profiles: Iterable[NasHealth]) -> Self:
        """Возвращает сводку по профилям с приоритетом критических состояний."""
        items = tuple(profiles)
        return cls(
            thresholds=thresholds, profiles=items, status=_highest(item.status for item in items)
        )
