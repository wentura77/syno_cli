"""Проверки правил мониторинга, изоляции профилей и кодов завершения health."""

import asyncio
import json
import os
from collections import Counter
from pathlib import Path
from secrets import token_urlsafe
from unittest.mock import patch

import httpx
import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from syno_cli import (
    ConfigurationError,
    ConnectionProfile,
    HealthLevel,
    HealthReport,
    HealthThresholds,
    Limits,
    Metric,
    NasHealth,
    NetworkPolicy,
    ProfileStore,
    SynoDSM,
    SynoSettings,
    check_health,
)
from syno_cli.commands.main import app
from syno_cli.health import storage_checks, system_checks
from syno_cli.models.base import ApiData
from syno_cli.models.core import StorageInfo, SystemInfo
from tests.dsm import request_params

runner = CliRunner()
DEFAULTS = HealthThresholds()


def _storage(*, smart: str = "normal", pool: str = "normal", used: int = 30) -> ApiData:
    return {
        "disks": [
            {
                "id": "sata1",
                "status": "normal",
                "smart_status": smart,
                "temp": "36.5",
                "serial": "hidden-serial",
            }
        ],
        "storagePools": [{"id": "pool1", "raid_type": "SHR-1", "status": pool}],
        "volumes": [
            {"id": "volume1", "status": "normal", "size": {"total": "100", "used": str(used)}}
        ],
    }


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (64.99, HealthLevel.OK),
        ("65", HealthLevel.WARNING),
        (80, HealthLevel.CRITICAL),
        (0, HealthLevel.UNKNOWN),
        (-1, HealthLevel.UNKNOWN),
        ("NaN", HealthLevel.UNKNOWN),
        ("unavailable", HealthLevel.UNKNOWN),
        (None, HealthLevel.UNKNOWN),
        ("inf", HealthLevel.UNKNOWN),
    ],
)
def test_system_temperature(raw: str | float | None, expected: HealthLevel) -> None:
    """Системный датчик не подменяет CPU, недостоверные значения не дают OK."""
    (check,) = system_checks(SystemInfo(sys_temp=raw), DEFAULTS)
    assert check.metric == Metric.SYSTEM_TEMP and check.status == expected


def test_independent_sensors() -> None:
    """Отдельный датчик CPU имеет собственную пару порогов."""
    config = HealthThresholds(cpu=Limits(warning=55, critical=65))
    system, cpu = system_checks(SystemInfo(sys_temp=60, cpu_temp="65"), config)
    assert system.status == HealthLevel.OK
    assert cpu.metric == Metric.CPU_TEMP and cpu.status == HealthLevel.CRITICAL


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        (" NoRmal ", HealthLevel.OK),
        ("degraded", HealthLevel.CRITICAL),
        ("crashed", HealthLevel.CRITICAL),
        ("rebuilding", HealthLevel.WARNING),
        ("other", HealthLevel.UNKNOWN),
    ],
)
def test_raid(state: str, expected: HealthLevel) -> None:
    """Учитывает статус и тип RAID без вывода секретов накопителей."""
    checks = storage_checks(StorageInfo.read(_storage(pool=state)), DEFAULTS)
    result = NasHealth.summarize("office", checks)
    assert result.status == expected and "hidden-serial" not in result.model_dump_json()
    (raid,) = [x for x in result.checks if x.metric == Metric.RAID]
    assert raid.raid_type == "SHR-1" and raid.device == "pool1"


@pytest.mark.parametrize(
    ("capacity", "expected"),
    [
        ({"size": {"total": "10000", "used": 8499}}, HealthLevel.OK),
        ({"size": {"total": 100, "used": "85"}}, HealthLevel.WARNING),
        ({"size_total": "100", "size_used": 95}, HealthLevel.CRITICAL),
        ({"size": {"total": 100, "used": 0}}, HealthLevel.OK),
        ({"size": {"total": 0, "used": 0}}, HealthLevel.UNKNOWN),
        ({"size": {"total": 100}}, HealthLevel.UNKNOWN),
        ({"size": {"total": 100, "used": 101}}, HealthLevel.UNKNOWN),
        ({"size": "1000"}, HealthLevel.UNKNOWN),
    ],
)
def test_volume(capacity: ApiData, expected: HealthLevel) -> None:
    """Занятость вычисляется по фактическим полям. Нулевое значение отличается от пропуска."""
    storage = StorageInfo.read({"volumes": [capacity]})
    (check,) = [x for x in storage_checks(storage, DEFAULTS) if x.metric == Metric.VOLUME_USAGE]
    assert check.status == expected
    if expected == HealthLevel.UNKNOWN:
        assert check.value is None


def test_each_disk_and_missing_fields() -> None:
    """Неизвестный SMART и пропущенные списки не маскируют критическую температуру."""
    storage = StorageInfo.read({"disks": [{"id": 0, "temp": 50}, {"name": "Drive 2", "temp": 60}]})
    checks = tuple(storage_checks(storage, DEFAULTS))
    assert [x.device for x in checks if x.metric == Metric.SMART] == ["0", "Drive 2"]
    assert all(x.status == HealthLevel.UNKNOWN for x in checks if x.metric != Metric.DISK_TEMP)
    assert NasHealth.summarize("test", checks).status == HealthLevel.CRITICAL


@pytest.mark.parametrize(("warning", "critical"), [(0, 10), (50, 50), (70, 60), (90, 101)])
def test_bad_limits(warning: int, critical: int) -> None:
    """Не принимает вырожденные и недостижимые пороги заполнения."""
    with pytest.raises(ValidationError):
        HealthThresholds(volume=Limits(warning=warning, critical=critical))


class Fleet:
    """Автономные клиенты с раздельными моделями ответов DSM."""

    def __init__(self, path: Path) -> None:
        self.directory = path
        self.clients: list[SynoDSM] = []
        self.accesses: Counter[str] = Counter()
        self.active = 0
        self.peak = 0
        self.secret = token_urlsafe()

    def open(self, name: str) -> SynoDSM:
        """Создаёт новый клиент без доступа к настоящему NAS и хранилищам."""
        if name == "missing":
            raise ConfigurationError(self.secret)
        settings = SynoSettings(
            host=f"{name}.invalid",
            user="operator",
            password=self.secret,
            session_file=self.directory / name,
        )
        client = SynoDSM(settings=settings, transport=httpx.MockTransport(self.handle))
        if name != "rejected":
            client.base.sid = token_urlsafe()
        client.base.api_map = {"SYNO.Core.System": {}}
        self.clients.append(client)
        return client

    async def handle(self, request: httpx.Request) -> httpx.Response:
        """Имитирует ошибки авторизации и чтения по имени профиля."""
        name = request.url.host.split(".")[0]
        self.accesses[name] += 1
        self.active += 1
        self.peak = max(self.active, self.peak)
        try:
            if name == "rejected":
                assert request.method == "POST" and request.url.path == "/webapi/auth.cgi"
                return httpx.Response(200, json={"success": False, "error": {"code": 105}})
            assert request.method == "GET"
            await asyncio.sleep(0)
            api = request_params(request)["api"]
            if api == "SYNO.Core.System":
                return self._system(name)
            assert api == "SYNO.Storage.CGI.Storage"
            if name == "slow":
                await asyncio.sleep(2)
            if name == "down":
                raise httpx.ConnectError(self.secret)
            smart = "failing" if name == "critical" else "normal"
            return httpx.Response(200, json={"success": True, "data": _storage(smart=smart)})
        finally:
            self.active -= 1

    def _system(self, name: str) -> httpx.Response:
        if name in {"denied", "invalid", "unsupported"}:
            code = {"denied": 105, "invalid": 400, "unsupported": 102}[name]
            return httpx.Response(
                200, json={"success": False, "error": {"code": code, "detail": self.secret}}
            )
        if name == "proxy":
            return httpx.Response(502, content=self.secret)
        temperature = {"hot": 80, "warn": 65, "down": 90}.get(name, 42)
        return httpx.Response(
            200, json={"success": True, "data": {"sys_temp": temperature, "serial": self.secret}}
        )


@pytest.fixture
def fleet(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Fleet:
    """Отделяет конфигурацию и транспорт тестов CLI от среды разработчика."""
    for name in os.environ:
        if name.startswith("SYNO_"):
            monkeypatch.delenv(name)
    monkeypatch.setitem(SynoSettings.model_config, "env_file", ())
    environment = Fleet(tmp_path)
    monkeypatch.setattr("syno_cli.commands.health_cmd.health_factory", lambda: environment.open)
    return environment


async def test_login_denied_is_not_repeated(fleet: Fleet) -> None:
    """Отказ 105 при входе останавливает опрос до повторной отправки пароля."""
    report = await check_health("rejected", client_factory=fleet.open)
    (check,) = report.profiles[0].checks
    assert check.error == "auth" and check.code == 105
    assert fleet.accesses["rejected"] == 1


async def test_multiple_profiles(fleet: Fleet) -> None:
    """Ограничивает параллелизм, сохраняет порядок и закрывает все соединения."""
    names = [
        "warn",
        "good",
        "critical",
        "proxy",
        "missing",
        "unsupported",
        "denied",
        "invalid",
        "down",
    ]
    report = await check_health([*names, "good"], client_factory=fleet.open)
    assert report.status == HealthLevel.CRITICAL
    assert [p.profile for p in report.profiles] == names
    assert 1 < fleet.peak <= 4 and fleet.active == 0
    assert all(nas.base.client.is_closed for nas in fleet.clients)
    assert fleet.accesses["good"] == 2 and fleet.accesses["invalid"] == 1
    assert fleet.accesses["denied"] == 2 and fleet.accesses["unsupported"] == 2
    assert report.profiles[2].status == HealthLevel.CRITICAL
    assert report.profiles[3].checks[0].code == 502
    assert report.profiles[4].checks[0].error == "configuration"
    assert report.profiles[5].checks[0].error == "api"
    assert report.profiles[6].checks[0].code == 105
    assert report.profiles[-1].checks[-1].error == "network"
    assert report.profiles[-1].status == HealthLevel.CRITICAL
    assert fleet.secret not in report.model_dump_json()


async def test_timeout_preserves_partial_result(fleet: Fleet) -> None:
    """Лимит одного устройства не прерывает соседний опрос и сохраняет измеренную температуру."""
    report = await check_health(["slow", "good"], timeout=0.25, client_factory=fleet.open)
    slow, good = report.profiles
    assert slow.checks[0].value == 42 and slow.checks[-1].error == "timeout"
    assert good.status == HealthLevel.OK and report.status == HealthLevel.UNKNOWN
    assert not fleet.active and all(client.base.client.is_closed for client in fleet.clients)


async def test_cancel_releases_clients(fleet: Fleet) -> None:
    """Отмена снаружи доходит до транспорта и освобождает клиент."""
    task = asyncio.create_task(check_health("slow", client_factory=fleet.open))
    async with asyncio.timeout(2):
        while fleet.accesses["slow"] < 2:
            await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert fleet.clients[0].base.client.is_closed and not fleet.active


@pytest.mark.parametrize("names", [[], ["good", "../office"]])
async def test_invalid_profiles_do_not_open_clients(fleet: Fleet, names: list[str]) -> None:
    """Проверяет все имена перед первой сетевой операцией."""
    with pytest.raises(ConfigurationError):
        await check_health(names, client_factory=fleet.open)
    assert not fleet.clients


@pytest.mark.parametrize(
    ("name", "level", "code"),
    [
        ("good", "ok", 0),
        ("warn", "warning", 1),
        ("critical", "critical", 2),
        ("missing", "unknown", 3),
    ],
)
@pytest.mark.parametrize("output", ["legacy", "jsonl"])
def test_cli_report(fleet: Fleet, name: str, level: str, code: int, output: str) -> None:
    """JSON на stdout пригоден для мониторинга даже при ненулевом коде."""
    args = ["health", "--json"] if output == "legacy" else ["--output", output, "health"]
    result = runner.invoke(app, ["--profile", name, *args])
    if output == "jsonl":
        assert len(result.stdout.splitlines()) == 1
    assert result.exit_code == code and not result.stderr, result.output
    report = HealthReport.model_validate_json(result.stdout)
    assert report.status.value == level and report.profiles[0].profile == name
    assert fleet.secret not in result.output and "hidden-serial" not in result.output


def test_cli_selected_targets(fleet: Fleet) -> None:
    """Пороги пользователя и повторяемый --target применяются к каждому NAS."""
    result = runner.invoke(
        app,
        [
            "health",
            "--target",
            "good",
            "--target",
            "missing",
            "--target",
            "good",
            "--disk-warn",
            "36",
            "--volume-crit",
            "99",
            "-j",
        ],
    )
    assert result.exit_code == 1 and not result.stderr, result.output
    report = HealthReport.model_validate_json(result.stdout)
    assert report.thresholds.disk.warning == 36 and report.thresholds.volume.critical == 99
    assert [p.profile for p in report.profiles] == ["good", "missing"]
    assert fleet.accesses["good"] == 2


def test_cli_all_named_profiles(fleet: Fleet) -> None:
    """--all включает только именованные NAS, игнорируя сохранённый выбор."""
    store = ProfileStore()
    for name in ("warn", "good"):
        store.add(ConnectionProfile(name=name, host=f"{name}.invalid"))
    store.select("warn")
    result = runner.invoke(app, ["health", "--all", "--json"])
    assert result.exit_code == 1, result.output
    assert [item["profile"] for item in json.loads(result.stdout)["profiles"]] == ["good", "warn"]
    assert store.active() == "warn"


def test_cli_table(fleet: Fleet) -> None:
    """Консоль показывает причину и источник проблемы, скрывая содержимое исключений."""
    result = runner.invoke(
        app, ["health", "--target", "critical", "--target", "denied", "--target", "missing"]
    )
    assert result.exit_code == 2, result.output
    for value in ("CRITICAL", "SMART", "sata1", "SHR-1", "30%", "36.5 °C", "105", "UNKNOWN"):
        assert value in result.stdout
    assert fleet.secret not in result.output


@pytest.mark.parametrize(
    "args",
    [
        ["health", "--all"],
        ["health", "--target", "good", "--all"],
        ["--profile", "good", "health", "--target", "warn"],
        ["--otp", "health", "--target", "good"],
        ["--insecure", "health", "--all"],
        ["--ca-cert", "ca.pem", "health", "--target", "good"],
        ["health", "--volume-crit", "110"],
        ["health", "--cpu-crit", "50"],
        ["health", "--timeout", "nan"],
        ["health", "--timeout", "0"],
    ],
)
def test_cli_invalid_options(fleet: Fleet, args: list[str]) -> None:
    """Конфликты параметров обрабатываются до обращения к NAS."""
    result = runner.invoke(app, [*args, "-j"])
    assert result.exit_code == 3 and not result.stdout, result.output
    assert json.loads(result.stderr)["error"] == "ConfigurationError"
    assert not fleet.clients


def test_cli_connection_options(tmp_path: Path) -> None:
    """Одиночный запуск сохраняет приоритет профиля, CA и скрытого кода DSM."""
    code = token_urlsafe()
    ca = tmp_path / "extra.pem"
    with (
        patch("typer.prompt", return_value=code) as prompt,
        patch(
            "syno_cli.commands.connection.SynoDSM", side_effect=ConfigurationError(code)
        ) as factory,
    ):
        result = runner.invoke(
            app,
            ["--profile", "office", "--ca-cert", str(ca), "--otp", "health", "-j"],
            env={"SYNO_PROFILE": "home"},
        )
    assert result.exit_code == 3 and code not in result.output
    prompt.assert_called_once()
    factory.assert_called_once_with(
        profile="office", ca_cert=ca, is_insecure=False, otp_code=code, network=NetworkPolicy()
    )


async def test_sdk_missing_profile() -> None:
    """SDK не переключается на другое подключение при отсутствии профиля."""
    report = await check_health("missing")
    assert report.status == HealthLevel.UNKNOWN
    (check,) = report.profiles[0].checks
    assert check.metric == Metric.CONNECTION and check.error == "configuration"
