"""Детерминированный выбор ресурсов VMM без сетевых вызовов."""

from syno_cli.constants import DEFAULT_VMM_VNIC_VIRTIO
from syno_cli.exceptions import ConfigurationError
from syno_cli.models.vmm import ClusterResources, GuestPlan, GuestSpec, ResourceKind, ResourceRef


def _matches(items: tuple[ResourceRef, ...], query: str | None) -> tuple[ResourceRef, ...]:
    if query is None:
        return items
    key = query.casefold()
    return (
        tuple(item for item in items if item.id.casefold() == key)
        or tuple(item for item in items if item.name.casefold() == key)
        or tuple(item for item in items if key in item.name.casefold())
    )


def _select(
    items: tuple[ResourceRef, ...] | None,
    query: str | None,
    label: str,
    *,
    can_defer: bool = False,
    can_be_empty: bool = False,
) -> ResourceRef | None:
    if items is None:
        # Старые версии позволяют передать имя хранилища без API списка Repo.
        if query is None or can_defer:
            return None
        raise ConfigurationError(f"{label} — VMM не предоставил список ресурсов.")
    if not items and query is None and can_be_empty:
        return None
    matches = _matches(items, query)
    if not matches:
        raise ConfigurationError(f"{label} — нет подходящего ресурса VMM.")
    if len(matches) > 1:
        raise ConfigurationError(f"{label} — найдено несколько ресурсов VMM. Укажите точный ID.")
    return matches[0]


def _select_network(spec: GuestSpec, resources: ClusterResources) -> ResourceRef | None:
    network = _select(resources.networks, spec.network, "Сеть", can_be_empty=True)
    if network is not None:
        return network
    if spec.mac:
        raise ConfigurationError("Для статического MAC нужна доступная сеть VMM.")
    if spec.vnic_type != DEFAULT_VMM_VNIC_VIRTIO:
        raise ConfigurationError("Для заданного типа сетевого адаптера нужна доступная сеть VMM.")
    return None


def _unavailable(resources: ClusterResources) -> tuple[ResourceKind, ...]:
    missing: list[ResourceKind] = []
    if resources.hosts is None:
        missing.append("hosts")
    if resources.repositories is None:
        missing.append("repositories")
    if resources.networks is None:
        missing.append("networks")
    return tuple(missing)


def plan_guest(spec: GuestSpec, resources: ClusterResources) -> GuestPlan:
    """Выбирает ID, затем точное имя, затем уникальную часть имени.

    Возвращает план с недоступными списками в unavailable. При неверных параметрах
    вызывает ValidationError, при ошибке выбора ресурсов — ConfigurationError.
    """
    spec = GuestSpec.model_validate(spec)
    host = _select(resources.hosts, spec.host, "Хост")
    repository = _select(resources.repositories, spec.storage_name, "Хранилище", can_defer=True)
    network = _select_network(spec, resources)
    # Старый API адресует репозиторий по имени, даже когда пользователь выбрал ID.
    names = [item.name.casefold() for item in resources.repositories or ()]
    is_ambiguous = repository is not None and names.count(repository.name.casefold()) > 1
    return GuestPlan(
        spec=spec,
        host=host,
        repository=repository,
        network=network,
        unavailable=_unavailable(resources),
        has_ambiguous_storage_name=is_ambiguous,
    )
