"""Settings shared by every process that talks to PostgreSQL."""

from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class DatabaseSettings(BaseSettings):
    """Read from ``TASKRAIL_*`` environment variables.

    There is no default URL on purpose: a process must never connect to a database that
    the operator did not name.
    """

    # hide_input_in_errors: a rejected URL must not print its password.
    model_config = SettingsConfigDict(
        env_prefix="TASKRAIL_", extra="ignore", hide_input_in_errors=True
    )

    database_url: SecretStr
    db_pool_size: int = Field(default=5, ge=1, le=100)

    @field_validator("database_url")
    @classmethod
    def _require_psycopg(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().startswith("postgresql+psycopg://"):
            raise ValueError("must start with postgresql+psycopg://")
        return value


class ServiceSettings(DatabaseSettings):
    """For the long-running processes: how they can be observed."""

    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    # Serves /metrics and /healthz without authentication, so it has a port of its own that is
    # closed by default. Keep it on a private network.
    metrics_host: str = "127.0.0.1"
    metrics_port: int | None = Field(default=None, ge=1, le=65535)
    # Full address of an OTLP/HTTP collector, such as http://127.0.0.1:4318/v1/traces. Unset
    # means no tracing. Credentials go in OTEL_EXPORTER_OTLP_HEADERS.
    otlp_traces_endpoint: str | None = None
    trace_sample_ratio: float = Field(default=1.0, ge=0, le=1, allow_inf_nan=False)

    @field_validator("otlp_traces_endpoint")
    @classmethod
    def _check_endpoint(cls, value: str | None) -> str | None:
        if not value:
            return None
        url = urlsplit(value)
        if url.scheme not in ("http", "https") or not url.hostname or "@" in url.netloc:
            raise ValueError("must be an http or https URL without credentials")
        return value


class InputSettings(ServiceSettings):
    """For the processes that create jobs. They must agree on the limit."""

    max_input_bytes: int = Field(default=256 * 1024, ge=1, le=16 * 1024 * 1024)
