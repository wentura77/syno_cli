"""Политика TLS для соединений с DSM."""

import logging
import ssl
import sys
from pathlib import Path

from syno_cli.exceptions import ConfigurationError

logger = logging.getLogger(__name__)


def _client_context() -> ssl.SSLContext:
    # create_default_context открывает SSLKEYLOGFILE ещё до возврата контекста.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    if context.minimum_version < ssl.TLSVersion.TLSv1_2:
        context.minimum_version = ssl.TLSVersion.TLSv1_2
    # С Python 3.13 фабрика стандартной библиотеки добавляет оба флага проверки.
    if sys.version_info >= (3, 13):
        context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN | ssl.VERIFY_X509_STRICT
    context.load_default_certs(ssl.Purpose.SERVER_AUTH)
    return context


def create_ssl_context(
    *, is_secure: bool, ca_cert: Path | None, is_insecure: bool
) -> ssl.SSLContext:
    """Создаёт контекст с системными CA и дополнительным PEM-файлом.

    Args:
        is_secure: Используется ли HTTPS.
        ca_cert: Путь к дополнительным доверенным сертификатам.
        is_insecure: Явное отключение проверки на время работы клиента.

    Returns:
        Настроенный контекст TLS.

    Raises:
        ConfigurationError: Настройки несовместимы или файл CA не читается.
    """
    if not is_secure and (ca_cert or is_insecure):
        raise ConfigurationError("Параметры TLS доступны только при HTTPS.")
    if ca_cert and is_insecure:
        raise ConfigurationError("Нельзя совмещать --insecure и сертификат CA.")
    context = _client_context()
    if not is_secure:
        logger.warning("HTTP передаёт пароль и сессию DSM без шифрования.")
    if is_insecure:
        logger.warning("Проверка TLS-сертификата и имени сервера отключена.")
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    if ca_cert:
        try:
            context.load_verify_locations(cafile=ca_cert.expanduser())
        except (OSError, RuntimeError, ValueError):
            raise ConfigurationError("Не удалось загрузить сертификат CA в формате PEM.") from None
    return context
