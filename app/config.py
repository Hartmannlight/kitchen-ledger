from functools import lru_cache

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "Kitchen Ledger"
    environment: str = "development"
    database_url: str = "sqlite:///./data/kitchen.db"
    public_base_url: str = "http://localhost:8000"
    site_name: str = "Küche"
    site_slug: str = "main"
    kiosk_token: str | None = None
    session_secret: str = "change-me-before-production"
    auth_mode: str = "demo"

    authentik_issuer: str | None = None
    authentik_client_id: str | None = None
    authentik_client_secret: str | None = None
    authentik_admin_group: str = "Kitchen Ledger Admins"

    openai_api_key: str | None = None
    openai_model: str = "gpt-5.6-luna"
    openai_reasoning_effort: str = "medium"

    tandoor_url: str | None = None
    tandoor_token: str | None = None

    mqtt_url: str | None = None
    mqtt_topic: str = "kitchen/scales/main/state"
    mqtt_username: str | None = None
    mqtt_password: str | None = None

    sparky_url: str | None = None
    sparky_api_key: str | None = None
    integration_encryption_key: str | None = None
    openfoodfacts_url: str = "https://world.openfoodfacts.org"
    openfoodfacts_user_agent: str = "KitchenLedger/0.2 (self-hosted; contact: admin@localhost)"
    claim_ttl_minutes: int = 10

    @model_validator(mode="after")
    def reject_insecure_production_secret(self):
        if self.environment == "production" and self.session_secret == "change-me-before-production":
            raise ValueError("SESSION_SECRET must be configured for production")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
