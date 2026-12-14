"""Synology DSM Python SDK & CLI."""

from syno_cli.client.base import BaseSynoClient
from syno_cli.client.core import SynoCoreClient
from syno_cli.client.docker import SynoDockerClient
from syno_cli.client.download_station import SynoDownloadStationClient
from syno_cli.client.file_station import SynoFileStationClient
from syno_cli.client.logs import SynoLogsClient
from syno_cli.client.vmm import SynoVmmClient
from syno_cli.config import SynoSettings
from syno_cli.config import __getattr__ as __getattr__
from syno_cli.constants import ExitCode
from syno_cli.diagnostics import ConnectionReport, diagnose_connection
from syno_cli.exceptions import (
    ConfigurationError,
    DsmApiError,
    DsmAuthError,
    DsmBatchError,
    DsmTaskNotFoundError,
    DsmUnsupportedApiError,
)
from syno_cli.facade import SynoDSM
from syno_cli.models.profile import ConnectionProfile
from syno_cli.profiles import ProfileStore

__all__ = [
    "SynoDSM",
    "ProfileStore",
    "ConnectionProfile",
    "ConnectionReport",
    "diagnose_connection",
    "BaseSynoClient",
    "SynoCoreClient",
    "SynoFileStationClient",
    "SynoDockerClient",
    "SynoLogsClient",
    "SynoDownloadStationClient",
    "SynoVmmClient",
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
