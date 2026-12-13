"""Политика TLS для соединений с DSM."""

import logging
import ssl
from pathlib import Path

from syno_cli.exceptions import ConfigurationError

logger = logging.getLogger(__name__)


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
    context = ssl.create_default_context()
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
