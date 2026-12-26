from __future__ import annotations

from functools import lru_cache

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_INSECURE_DEFAULTS = frozenset(
    {
        "dev-admin-api-key-change-me",
        "dev-insecure-change-me-in-production",
        "dev-vendor-jwt-secret-change-me",
    }
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    env: str = Field(default="development", alias="BORMOSKLAD_ENV")
    log_level: str = Field(default="INFO", alias="BORMOSKLAD_LOG_LEVEL")
    base_url: str = Field(default="http://localhost:8000", alias="BORMOSKLAD_BASE_URL")
    static_dir: str = Field(default="/app/static", alias="BORMOSKLAD_STATIC_DIR")
    blob_dir: str = Field(default="", alias="BORMOSKLAD_BLOB_DIR")

    database_url: str = Field(
        default="postgresql://bormosklad_app@localhost:5432/bormosklad",
        alias="DATABASE_URL",
    )
    db_pool_min_size: int = Field(default=2, alias="DB_POOL_MIN_SIZE")
    db_pool_max_size: int = Field(default=16, alias="DB_POOL_MAX_SIZE")
    # None disables server-side prepared statements in psycopg 3 (PgBouncer safe).
    # Note: 0 in psycopg 3 means "prepare immediately on the 1st execution", NOT disable!
    db_prepare_threshold: int | None = Field(default=None, alias="DB_PREPARE_THRESHOLD")

    @field_validator("db_prepare_threshold", mode="before")
    @classmethod
    def _parse_prepare_threshold(cls, v: object) -> object:
        if v is None:
            return None
        if isinstance(v, str) and v.strip().lower() in ("", "none", "null", "off", "disable"):
            return None
        return v

    strict_remap_gzip: bool = Field(default=False, alias="STRICT_REMAP_GZIP")
    cors_origins: list[str] = Field(default_factory=list, alias="BORMOSKLAD_CORS_ORIGINS")
    trusted_proxies: list[str] = Field(default_factory=list, alias="BORMOSKLAD_TRUSTED_PROXIES")
    allow_dev_tenant_header: bool = Field(
        default=False,
        alias="BORMOSKLAD_ALLOW_DEV_TENANT_HEADER",
    )
    admin_api_key: str = Field(
        default="dev-admin-api-key-change-me",
        alias="BORMOSKLAD_ADMIN_API_KEY",
    )
    secret_key: str = Field(
        default="dev-insecure-change-me-in-production",
        alias="BORMOSKLAD_SECRET_KEY",
    )
    vendor_jwt_secret: str = Field(
        default="dev-vendor-jwt-secret-change-me",
        alias="VENDOR_JWT_SECRET",
    )
    credentials_key: str = Field(default="", alias="BORMOSKLAD_CREDENTIALS_KEY")
    credentials_fallback_keys: str = Field(default="", alias="BORMOSKLAD_CREDENTIALS_FALLBACK_KEYS")
    metrics_token: str = Field(default="", alias="BORMOSKLAD_METRICS_TOKEN")

    # Chestny ZNAK (GIS MT True API & Local Module)
    gis_mt_base_url: str = Field(
        default="https://markirovka.crpt.ru",
        alias="GIS_MT_BASE_URL",
    )
    gis_mt_token: str = Field(default="", alias="GIS_MT_TOKEN")
    gis_mt_api_key: str = Field(default="", alias="GIS_MT_API_KEY")
    local_module_url: str = Field(default="", alias="CHESTNY_ZNAK_LOCAL_MODULE_URL")
    local_module_username: str = Field(default="", alias="CHESTNY_ZNAK_LOCAL_MODULE_USER")
    local_module_password: str = Field(default="", alias="CHESTNY_ZNAK_LOCAL_MODULE_PASS")
    marking_allow_offline_structural_fallback: bool = Field(
        default=False,
        alias="MARKING_ALLOW_OFFLINE_STRUCTURAL_FALLBACK",
    )

    # Gotenberg Office-to-PDF rendering
    gotenberg_url: str = Field(default="", alias="GOTENBERG_URL")

    # Fiscal API 1.0 / KKT / OFD
    fiscal_api_url: str = Field(default="", alias="FISCAL_API_URL")
    fiscal_account_id: str = Field(default="", alias="FISCAL_ACCOUNT_ID")
    fiscal_rsa_private_key_pem: str = Field(default="", alias="FISCAL_RSA_PRIVATE_KEY_PEM")

    # ClickHouse Tier 3 OLAP
    clickhouse_url: str = Field(default="", alias="CLICKHOUSE_URL")
    clickhouse_user: str = Field(default="", alias="CLICKHOUSE_USER")
    clickhouse_password: str = Field(default="", alias="CLICKHOUSE_PASSWORD")

    # BormoStats Bridge (BormoBridge v1)
    bormostats_peer_url: str = Field(default="", alias="BORMOSTATS_PEER_URL")
    bridge_self_url: str = Field(default="", alias="BORMO_BRIDGE_SELF_URL")
    bridge_shared_secret: str = Field(default="", alias="BORMO_BRIDGE_SHARED_SECRET")
    bridge_allow_private_targets: bool = Field(
        default=True, alias="BORMO_BRIDGE_ALLOW_PRIVATE_TARGETS"
    )

    @model_validator(mode="after")
    def _validate_production_secrets(self) -> Settings:
        if self.env not in ("development", "test"):
            for name, val in (
                ("BORMOSKLAD_SECRET_KEY", self.secret_key),
                ("BORMOSKLAD_ADMIN_API_KEY", self.admin_api_key),
                ("VENDOR_JWT_SECRET", self.vendor_jwt_secret),
            ):
                if val in _INSECURE_DEFAULTS or val.startswith("dev-") or len(val) < 32:
                    raise ValueError(
                        f"{name} must be a strong non-default secret (>= 32 chars) "
                        f"when BORMOSKLAD_ENV={self.env!r}"
                    )
            if not self.credentials_key or len(self.credentials_key) < 32:
                raise ValueError(
                    "BORMOSKLAD_CREDENTIALS_KEY must be set (>= 32 chars) "
                    f"when BORMOSKLAD_ENV={self.env!r}"
                )
            if self.credentials_key == self.secret_key:
                raise ValueError(
                    "BORMOSKLAD_CREDENTIALS_KEY must not equal BORMOSKLAD_SECRET_KEY "
                    f"when BORMOSKLAD_ENV={self.env!r}"
                )
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached process Settings (call `reset_settings_cache()` after env changes)."""
    return Settings()


def reset_settings_cache() -> None:
    """Clear the cached Settings singleton (used in tests and config reload)."""
    get_settings.cache_clear()
