"""Правила оценки показателей DSM без сетевых вызовов и форматирования для терминала."""

import math
from collections.abc import Iterator

from syno_cli.models.core import Capacity, Disk, StorageInfo, StorageUnit, SystemInfo
from syno_cli.models.health import HealthCheck, HealthLevel, HealthThresholds, Limits, Metric

_STATES = {
    HealthLevel.OK: {"normal", "healthy", "good", "ok", "passed", "active", "initialized"},
    HealthLevel.WARNING: {
        "warning",
        "rebuilding",
        "repairing",
        "resyncing",
        "checking",
        "expanding",
        "scrubbing",
    },
    HealthLevel.CRITICAL: {
        "critical",
        "failed",
        "failing",
        "failure",
        "error",
        "degraded",
        "crashed",
        "broken",
        "offline",
        "missing",
        "bad",
        "abnormal",
        "read_only",
        "readonly",
    },
}
_MAX_LABEL = 64
_MAX_TEMPERATURE_C = 150


def _label(raw: str | int | None, fallback: str) -> str:
    if raw is None:
        return fallback
    text = str(raw).strip()
    return text if text and text.isprintable() and len(text) <= _MAX_LABEL else fallback


def _state(
    metric: Metric, device: str, raw: str | None, raid_type: str | None = None
) -> HealthCheck:
    value = (raw or "").strip().lower()
    for level, states in _STATES.items():
        if value in states:
            return HealthCheck(
                metric=metric, device=device, value=value, status=level, raid_type=raid_type
            )
    return HealthCheck(
        metric=metric, device=device, status=HealthLevel.UNKNOWN, raid_type=raid_type
    )


def _temperature(
    metric: Metric, raw: int | float | str | None, limits: Limits, device: str | None = None
) -> HealthCheck:
    try:
        value = float(raw) if raw is not None else math.nan
    except (ValueError, OverflowError):
        value = math.nan
    if not 0 < value <= _MAX_TEMPERATURE_C:
        return HealthCheck(metric=metric, device=device, status=HealthLevel.UNKNOWN)
    return HealthCheck(metric=metric, device=device, value=value, status=limits.level(value))


def system_checks(info: SystemInfo, thresholds: HealthThresholds) -> tuple[HealthCheck, ...]:
    """Оценивает температуры в °C. Датчик CPU учитывается только при наличии поля в DSM."""
    checks = [_temperature(Metric.SYSTEM_TEMP, info.sys_temp, thresholds.system)]
    if "cpu_temp" in info.model_fields_set:
        checks.append(_temperature(Metric.CPU_TEMP, info.cpu_temp, thresholds.cpu))
    return tuple(checks)


def _disk_checks(disk: Disk, number: int, thresholds: HealthThresholds) -> Iterator[HealthCheck]:
    device = _label(disk.id, _label(disk.name, f"disk-{number}"))
    yield _state(Metric.DISK, device, disk.status)
    yield _state(Metric.SMART, device, disk.smart_status)
    yield _temperature(Metric.DISK_TEMP, disk.temp, thresholds.disk, device)


def _usage(volume: StorageUnit, device: str, limits: Limits) -> HealthCheck:
    total, used = volume.size_total, volume.size_used
    if isinstance(volume.size, Capacity) and {"total", "used"} <= volume.size.model_fields_set:
        total, used = volume.size.total, volume.size.used
    if total is None or used is None or int(total) <= 0 or int(used) > int(total):
        return HealthCheck(metric=Metric.VOLUME_USAGE, device=device, status=HealthLevel.UNKNOWN)
    percent = 100 * int(used) / int(total)
    return HealthCheck(
        metric=Metric.VOLUME_USAGE, device=device, value=percent, status=limits.level(percent)
    )


def storage_checks(storage: StorageInfo, thresholds: HealthThresholds) -> Iterator[HealthCheck]:
    """Возвращает оценки дисков, SMART, RAID и томов. Недостающие данные дают unknown."""
    if not storage.disks:
        yield HealthCheck(metric=Metric.DISK, status=HealthLevel.UNKNOWN)
    for index, disk in enumerate(storage.disks, 1):
        yield from _disk_checks(disk, index, thresholds)
    if not storage.storage_pools:
        yield HealthCheck(metric=Metric.RAID, status=HealthLevel.UNKNOWN)
    for index, pool in enumerate(storage.storage_pools, 1):
        label = _label(pool.id, f"pool-{index}")
        kind = _label(pool.raid_type or pool.device_type, "")
        yield _state(Metric.RAID, label, pool.status, kind or None)
    if not storage.volumes:
        yield HealthCheck(metric=Metric.VOLUME, status=HealthLevel.UNKNOWN)
    for index, volume in enumerate(storage.volumes, 1):
        name = _label(volume.id, f"volume-{index}")
        yield _state(Metric.VOLUME, name, volume.status)
        yield _usage(volume, name, thresholds.volume)
