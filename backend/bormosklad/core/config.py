from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    env: str = Field(default="development", alias="BORMOSKLAD_ENV")
    log_level: str = Field(default="INFO", alias="BORMOSKLAD_LOG_LEVEL")
    base_url: str = Field(default="http://localhost:8000", alias="BORMOSKLAD_BASE_URL")

    database_url: str = Field(
        default="postgresql://bormosklad_app@localhost:5432/bormosklad",
        alias="DATABASE_URL",
    )
    db_pool_min_size: int = Field(default=2, alias="DB_POOL_MIN_SIZE")
    db_pool_max_size: int = Field(default=16, alias="DB_POOL_MAX_SIZE")

    strict_remap_gzip: bool = Field(default=False, alias="STRICT_REMAP_GZIP")
    cors_origins: list[str] = Field(default_factory=list, alias="BORMOSKLAD_CORS_ORIGINS")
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


def get_settings() -> Settings:
    return Settings()
