"""Проверки планирования размещения VMM и отсутствия изменений в режимах проверки."""

import asyncio
import json
from pathlib import Path
from secrets import token_urlsafe
from unittest.mock import patch

import httpx
import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from syno_cli import (
    ClusterResources,
    ConfigurationError,
    DsmApiError,
    DsmAuthError,
    GuestPlan,
    GuestSpec,
    ResourceRef,
    SynoDSM,
    plan_guest,
)
from syno_cli.commands.main import app
from syno_cli.exceptions import DsmUnsupportedApiError
from syno_cli.models.base import ApiData
from tests.dsm import mock_settings, request_params

runner = CliRunner()
CREATE = ["vm", "create", "-n", "worker"]
HOST = ResourceRef(id="h1", name="NAS")
REPO = ResourceRef(id="r1", name="Fast")
NETWORK = ResourceRef(id="n1", name="LAN")
DEFAULT = ClusterResources(hosts=(HOST,), repositories=(REPO,), networks=(NETWORK,))


@pytest.mark.parametrize(("query", "expected"), [("r2", "r2"), ("FAST", "r1"), ("SSD", "r2")])
def test_storage_precedence(query: str, expected: str) -> None:
    """ID имеет приоритет над именем, точное имя над подстрокой и порядком ответа."""
    choices = (ResourceRef(id="r3", name="r2"), ResourceRef(id="r2", name="Fast SSD"), REPO)
    resources = ClusterResources(hosts=(HOST,), repositories=choices, networks=(NETWORK,))
    plan = plan_guest(GuestSpec(name="test", storage_name=query), resources)
    assert plan.repository and plan.repository.id == expected
    assert plan.host == HOST and plan.network == NETWORK


@pytest.mark.parametrize("query", [None, "pool", "missing"])
def test_ambiguous_or_unknown_network(query: str | None) -> None:
    """Без однозначной сети нет неявного выбора первого элемента."""
    networks = (ResourceRef(id="n1", name="pool1"), ResourceRef(id="n2", name="pool2"))
    resources = ClusterResources(hosts=(HOST,), repositories=(REPO,), networks=networks)
    with pytest.raises(ConfigurationError, match="Сеть"):
        plan_guest(GuestSpec(name="test", network=query), resources)


@pytest.mark.parametrize(
    "address", ["00:00:00:00:00:00", "FF:FF:FF:FF:FF:FF", "01:22:33:44:55:66", "01:23", "bad"]
)
def test_invalid_mac(address: str) -> None:
    """Отклоняет неверный формат, нулевой, групповой и широковещательный адреса."""
    with pytest.raises(ValidationError):
        GuestSpec(name="test", mac=address)


@pytest.mark.parametrize(
    ("flag", "value"),
    [
        ("--name", " "),
        ("--host", "\t"),
        ("--cpu", "0"),
        ("--memory", "-1"),
        ("--disk", "0"),
        ("--cpu-pin", "-1"),
        ("--cpu-weight", "0"),
        ("--mac", "wrong"),
        ("--iso", ""),
        ("--storage", " "),
        ("--network", "bad\nname"),
    ],
)
def test_invalid_cli_before_login(flag: str, value: str) -> None:
    """Указывает проблемную опцию без вывода её значения и запроса к NAS."""
    with patch("syno_cli.commands.vm_cmd.create_client") as client:
        result = runner.invoke(app, [*CREATE, flag, value, "-j"])
        client.assert_not_called()
    assert result.exit_code == 3 and not result.stdout
    assert flag in json.loads(result.stderr)["detail"]


def test_local_preview() -> None:
    """Автономный режим не запрашивает OTP и скрывает описание ВМ."""
    private = token_urlsafe()
    args = ["--otp", *CREATE, "--dry-run", "--host", "h1", "--start", "--desc", private]
    with patch("syno_cli.commands.vm_cmd.create_client") as client:
        result = runner.invoke(app, [*args, "-j"])
        table = runner.invoke(app, args)
        conflict = runner.invoke(app, [*args, "--check"])
        client.assert_not_called()
    assert result.exit_code == table.exit_code == 0
    assert conflict.exit_code == 3
    assert private not in result.output + table.output + conflict.output
    assert "Автовыбор" in table.stdout
    data = json.loads(result.stdout)
    assert data["dry_run"] and data["spec"]["auto_start"] and data["spec"]["host"] == "h1"


class Cluster:
    """Тестовый кластер, регистрирующий реальные формы HTTPX без сетевого доступа."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.forms: list[httpx.QueryParams] = []
        self.secret = token_urlsafe()
        self.errors: dict[str, int] = {}
        self.data: dict[str, ApiData] = {
            "Host": {"hosts": [{"host_id": "h1", "host_name": "NAS", "token": self.secret}]},
            "Repo": {"repos": [{"repo_id": "r1", "repo_name": "Fast"}]},
            "Network": {"networks": [{"network_id": "n1", "network_name": "LAN"}]},
            "Guest": {"guest_id": "vm1"},
            "API.Guest": {"guest_id": "vm2"},
        }

    def request(self, request: httpx.Request) -> httpx.Response:
        """Разбирает форму DSM и возвращает настроенный ответ."""
        assert request.method == "POST"
        form = request_params(request)
        self.forms.append(form)
        route = form["api"].removeprefix("SYNO.Virtualization.")
        if route in self.errors:
            return httpx.Response(
                200, json={"success": False, "error": {"code": self.errors[route]}}
            )
        return httpx.Response(200, json={"success": True, "data": self.data[route]})

    def client(self) -> SynoDSM:
        """Открывает клиента с изолированной сессией в памяти."""
        nas = SynoDSM(
            settings=mock_settings(self.path), transport=httpx.MockTransport(self.request)
        )
        nas.base.sid = token_urlsafe()
        nas.base.api_map = {"SYNO.Virtualization.Host": {}}
        return nas

    @property
    def methods(self) -> list[str]:
        """Возвращает последовательность вызванных методов API."""
        return [form["method"] for form in self.forms]


@pytest.fixture
def cluster(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Cluster:
    """Подменяет фабрику CLI клиентом тестового кластера."""
    fixture = Cluster(tmp_path / "session")
    monkeypatch.setattr("syno_cli.commands.vm_cmd.create_client", fixture.client)
    return fixture


def test_inventory_and_online_preview(cluster: Cluster) -> None:
    """Оба режима выполняют только list, без передачи описания и неизвестных полей."""
    for args in (
        ["vm", "resources"],
        [*CREATE, "--host", "NAS", "--check", "--desc", cluster.secret],
    ):
        for flags in ([], ["--json"]):
            result = runner.invoke(app, [*args, *flags])
            assert result.exit_code == 0, result.output
            assert cluster.secret not in result.output
            assert "Fast" in result.stdout and "LAN" in result.stdout
            if flags and "--check" in args:
                plan = GuestPlan.model_validate_json(result.stdout)
                assert plan.repository == REPO and not plan.unavailable
            elif flags:
                assert ClusterResources.model_validate_json(result.stdout) == DEFAULT
    assert cluster.methods == ["list"] * 12


def test_partial_inventory(cluster: Cluster) -> None:
    """Неподдерживаемый метод отличается от доступного списка без сетей."""
    cluster.errors["Repo"] = 102
    cluster.data["Network"] = {"networks": []}
    table = runner.invoke(app, ["vm", "resources"])
    assert "Список недоступен" in table.stdout and "Нет ресурсов" in table.stdout
    result = runner.invoke(app, [*CREATE, "--check", "--storage", "old"])
    assert result.exit_code == 0 and "не проверено" in result.stdout
    assert "Недоступны списки VMM" in result.stdout
    assert "create" not in cluster.methods


@pytest.mark.parametrize(
    ("flag", "value"), [("--network", "wrong"), ("--host", "missing"), ("--storage", "other")]
)
def test_missing_resource_stops_create(cluster: Cluster, flag: str, value: str) -> None:
    """При опечатке в параметрах запрос создания отсутствует."""
    result = runner.invoke(app, [*CREATE, flag, value, "-j"])
    assert result.exit_code == 3 and not result.stdout
    assert cluster.methods == ["list"] * 3


async def test_network_required_for_mac(cluster: Cluster) -> None:
    """Недоступная сеть не приводит к потере заданного MAC или имени сети."""
    cluster.errors["Network"] = 103
    async with cluster.client() as nas:
        with pytest.raises(ConfigurationError, match="MAC"):
            await nas.vmm.create_guest("vm", mac="02:11:22:33:44:55")
        with pytest.raises(ConfigurationError, match="Сеть"):
            await nas.vmm.create_guest("vm", network="LAN")
    assert "create" not in cluster.methods


@pytest.mark.parametrize("identifier", ["", "  ", "h\n1", None])
async def test_malformed_resource(cluster: Cluster, identifier: str | None) -> None:
    """Повреждённая запись не считается отсутствием API."""
    cluster.data["Host"] = {"hosts": [{"host_id": identifier}]}
    async with cluster.client() as nas:
        with pytest.raises(DsmApiError):
            await nas.vmm.create_guest("vm")
    assert cluster.methods == ["list"]


async def test_access_denied(cluster: Cluster) -> None:
    """Не продолжает создание при отказе в доступе."""
    cluster.errors["Repo"] = 105
    async with cluster.client() as nas:
        with pytest.raises(DsmAuthError):
            await nas.vmm.create_guest("vm")
    assert cluster.methods == ["list", "list"]


def test_create_selected_host(cluster: Cluster) -> None:
    """На сервер отправляются выбранные ID, описание и параметры сетевой карты."""
    cluster.data["Host"] = {
        "hosts": [{"host_id": "h1", "host_name": "NAS"}, {"host_id": "h2", "host_name": 'NAS "B"'}]
    }
    desc = 'disk "B"\\data\nbackup'
    result = runner.invoke(
        app,
        [
            *CREATE,
            "--host",
            "h2",
            "--network",
            "LAN",
            "--mac",
            "02:11:22:33:44:AB",
            "--desc",
            desc,
            "--start",
            "-j",
        ],
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {"guest_id": "vm1"}
    assert cluster.methods == ["list", "list", "list", "create"]
    form = cluster.forms[-1]
    assert json.loads(form["host_id"]) == "h2" and json.loads(form["repo_host_name"]) == 'NAS "B"'
    assert json.loads(form["desc"]) == desc and form["poweron_after_create"] == "true"
    (adapter,) = json.loads(form["vnics"])
    assert adapter["network_id"] == "n1" and adapter["mac"] == "02:11:22:33:44:ab"


@pytest.mark.parametrize(
    "spec",
    [
        GuestSpec(name="vm", host="h1"),
        GuestSpec(name="vm", network="LAN"),
        GuestSpec(name="vm", auto_start=True),
        GuestSpec(name="vm", desc="private"),
    ],
)
async def test_legacy_loss_is_blocked(cluster: Cluster, spec: GuestSpec) -> None:
    """Переход на несовместимый протокол не должен терять запрошенные настройки."""
    cluster.errors["Guest"] = 102
    async with cluster.client() as nas:
        with pytest.raises(ConfigurationError, match="Резервный API"):
            await nas.vmm.provision_guest(spec)
    assert cluster.methods.count("create") == 1


async def test_duplicate_legacy_repository(cluster: Cluster) -> None:
    """Два одноимённых репозитория неразличимы для старой версии API."""
    cluster.data["Repo"] = {
        "repos": [{"repo_id": "r1", "repo_name": "Fast"}, {"repo_id": "r2", "repo_name": "Fast"}]
    }
    cluster.errors["Guest"] = 104
    async with cluster.client() as nas:
        with pytest.raises(ConfigurationError, match="уникальное"):
            await nas.vmm.create_guest("vm", storage_name="r2")
    assert cluster.methods.count("create") == 1


async def test_legacy_repo_name(cluster: Cluster) -> None:
    """Преобразует ID в имя для резервного API и переводит размер диска в байты."""
    cluster.errors["Guest"] = 102
    async with cluster.client() as nas:
        assert await nas.vmm.create_guest("vm", storage_name="r1", disk_size_gb=5) == {
            "guest_id": "vm2"
        }
    assert cluster.forms[-1]["storage_name"] == "Fast"
    assert json.loads(cluster.forms[-1]["vdisks"])[0]["vdisk_size"] == 5 * 1024**3


@pytest.mark.parametrize(
    "data", [{"unexpected": []}, {"hosts": [{"host_id": "h1"}, {"host_id": "H1"}]}]
)
async def test_invalid_catalog(cluster: Cluster, data: ApiData) -> None:
    """Повторы ID и непредусмотренная структура ответа останавливают создание."""
    cluster.data["Host"] = data
    async with cluster.client() as nas:
        with pytest.raises(DsmApiError):
            await nas.vmm.create_guest("vm")
    assert cluster.methods == ["list"]


async def test_quoted_guest_names(cluster: Cluster) -> None:
    """Кавычки в имени и описании сохраняются при JSON-кодировании."""
    name = '"lab"'
    desc = 'before "update"'
    cluster.data["Guest.Action"] = {}
    cluster.data["Snapshot"] = {}
    async with cluster.client() as nas:
        await nas.vmm.create_guest(name)
        await nas.vmm.guest_power_action(name, "poweron")
        await nas.vmm.create_snapshot(name, desc)
    created, powered, snapshot = cluster.forms[-3:]
    assert json.loads(created["name"]) == json.loads(powered["guest_name"]) == name
    assert json.loads(snapshot["guest_name"]) == name
    assert json.loads(snapshot["description"]) == desc


@pytest.mark.parametrize("has_catalog", [False, True])
async def test_custom_adapter_requires_network(cluster: Cluster, has_catalog: bool) -> None:
    """Нестандартный тип адаптера нельзя отбросить даже при недоступном API сети."""
    cluster.data["Network"] = {"networks": []} if has_catalog else {}
    async with cluster.client() as nas:
        with pytest.raises(ConfigurationError, match="адаптера"):
            await nas.vmm.create_guest("vm", vnic_type=2)
    assert cluster.methods == ["list"] * 3


async def test_updated_spec_validated_before_discovery(cluster: Cluster) -> None:
    """Копия с неверными полями отклоняется до выбора ресурсов и обращения к NAS."""
    invalid = GuestSpec(name="test").model_copy(update={"vcpu_num": 0})
    with pytest.raises(ValidationError):
        plan_guest(invalid, DEFAULT)
    async with cluster.client() as nas:
        with pytest.raises(ValidationError):
            await nas.vmm.provision_guest(invalid)
    assert not cluster.forms


@pytest.mark.parametrize("is_legacy", [False, True])
async def test_uncertain_create_is_not_replayed(cluster: Cluster, is_legacy: bool) -> None:
    """Тайм-аут после отправки формы не разрешает повторное создание."""
    if is_legacy:
        cluster.errors["Guest"] = 102
    target = "SYNO.Virtualization.API.Guest" if is_legacy else "SYNO.Virtualization.Guest"
    respond = cluster.request

    def timeout(request: httpx.Request) -> httpx.Response:
        response = respond(request)
        if cluster.forms[-1]["api"] == target:
            raise httpx.ReadTimeout("missing reply", request=request)
        return response

    with patch.object(cluster, "request", timeout):
        async with cluster.client() as nas:
            with pytest.raises(httpx.ReadTimeout):
                await nas.vmm.create_guest("test")
    assert cluster.methods.count("create") == (2 if is_legacy else 1)
    assert sum(form["api"] == target for form in cluster.forms) == 1


@pytest.mark.parametrize("failure_index", [0, 3])
async def test_unrelated_api_failure_stops_provision(cluster: Cluster, failure_index: int) -> None:
    """Отказ стороннего API не означает отсутствие каталога или метода Guest.create."""
    async with cluster.client() as nas:
        replies = [cluster.data[key] for key in ("Host", "Repo", "Network")]
        error = DsmUnsupportedApiError(102, "SYNO.API.Info")
        with patch.object(
            nas.base, "request", side_effect=[*replies[:failure_index], error]
        ) as send:
            with pytest.raises(DsmUnsupportedApiError) as raised:
                await nas.vmm.create_guest("test")
        assert raised.value is error
        assert send.await_count == failure_index + 1


async def _create_sdk_guest(cluster: Cluster) -> None:
    async with cluster.client() as nas:
        await nas.vmm.create_guest(
            "worker",
            host="h1",
            storage_name="r1",
            network="n1",
            vcpu_num=3,
            disk_size_gb=8,
            vram_size_mb=3072,
            sync_time=False,
            hyperv=False,
            auto_start=True,
            autorun=True,
            is_windows=True,
            cpu_pin=2,
            cpu_weight=123,
            cpu_passthrough=False,
            iso_image_name="boot.iso",
            desc=cluster.secret,
            mac="02:00:00:00:00:ab",
        )


def test_cli_and_sdk_submit_same_guest(cluster: Cluster) -> None:
    """Одинаковые параметры CLI и SDK дают одну и ту же форму без учёта SID."""
    args = [
        *CREATE,
        "--host=h1",
        "--storage=r1",
        "--network=n1",
        "--cpu=3",
        "--disk=8",
        "--memory=3072",
        "--no-sync-time",
        "--no-hyperv",
        "--start",
        "--autorun",
        "--windows",
        "--cpu-pin=2",
        "--cpu-weight=123",
        "--no-cpu-passthrough",
        "--iso=boot.iso",
        f"--desc={cluster.secret}",
        "--mac=02:00:00:00:00:AB",
        "-j",
    ]
    result = runner.invoke(app, args)
    assert result.exit_code == 0 and cluster.secret not in result.output
    cli_form = cluster.forms[-1].remove("_sid")

    asyncio.run(_create_sdk_guest(cluster))
    assert cluster.forms[-1].remove("_sid") == cli_form
    assert cluster.methods == ["list", "list", "list", "create"] * 2
