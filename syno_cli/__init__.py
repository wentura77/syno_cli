"""Synology DSM Python SDK & CLI."""

from syno_cli._version import __version__
from syno_cli.client.base import BaseSynoClient
from syno_cli.client.core import SynoCoreClient
from syno_cli.client.docker import SynoDockerClient
from syno_cli.client.download_station import SynoDownloadStationClient
from syno_cli.client.file_station import SynoFileStationClient
from syno_cli.client.logs import SynoLogsClient
from syno_cli.client.vmm import SynoVmmClient
from syno_cli.compose import prepare_project, validate_compose
from syno_cli.config import SynoSettings
from syno_cli.config import __getattr__ as __getattr__
from syno_cli.constants import ExitCode
from syno_cli.deployment import prepare_container
from syno_cli.diagnostics import ConnectionReport, diagnose_connection
from syno_cli.exceptions import (
    ConfigurationError,
    CopyTimeoutError,
    DsmApiError,
    DsmAuthError,
    DsmBatchError,
    DsmTaskNotFoundError,
    DsmUnsupportedApiError,
    TransferIntegrityError,
)
from syno_cli.facade import SynoDSM
from syno_cli.file_tree import download_directory, search_files, upload_directory
from syno_cli.file_verification import verify_upload
from syno_cli.models.deployment import ComposePlan, ComposeSummary, ContainerPlan
from syno_cli.models.health import (
    HealthCheck,
    HealthLevel,
    HealthReport,
    HealthThresholds,
    Limits,
    Metric,
    NasHealth,
)
from syno_cli.models.integrity import FileIntegrity
from syno_cli.models.network import NetworkPolicy
from syno_cli.models.profile import ConnectionProfile
from syno_cli.models.vmm import ClusterResources, GuestPlan, GuestSpec, ResourceRef
from syno_cli.monitoring import check_health
from syno_cli.profiles import ProfileStore
from syno_cli.vm_planning import plan_guest

__all__ = [
    "__version__",
    "SynoDSM",
    "NetworkPolicy",
    "check_health",
    "HealthReport",
    "HealthThresholds",
    "Limits",
    "HealthLevel",
    "HealthCheck",
    "NasHealth",
    "Metric",
    "ProfileStore",
    "ConnectionProfile",
    "ConnectionReport",
    "diagnose_connection",
    "BaseSynoClient",
    "SynoCoreClient",
    "SynoFileStationClient",
    "FileIntegrity",
    "TransferIntegrityError",
    "CopyTimeoutError",
    "upload_directory",
    "download_directory",
    "search_files",
    "verify_upload",
    "SynoDockerClient",
    "prepare_container",
    "prepare_project",
    "validate_compose",
    "ComposeSummary",
    "ContainerPlan",
    "ComposePlan",
    "SynoLogsClient",
    "SynoDownloadStationClient",
    "SynoVmmClient",
    "ClusterResources",
    "GuestSpec",
    "GuestPlan",
    "ResourceRef",
    "plan_guest",
    "SynoSettings",
    "settings",
    "ExitCode",
    "ConfigurationError",
    "DsmApiError",
    "DsmAuthError",
    "DsmBatchError",
    "DsmTaskNotFoundError",
    "DsmUnsupportedApiError",
]
