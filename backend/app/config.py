
from pathlib import Path

from pydantic import EmailStr, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    database_url: str | None = None
    db_pool_size: int = Field(default=5, ge=1, le=100)
    db_max_overflow: int = Field(default=10, ge=0, le=100)
    db_pool_timeout_seconds: int = Field(default=30, ge=1, le=300)
    db_pool_recycle_seconds: int = Field(default=1800, ge=60, le=86400)
    brevo_api_key: str | None = None
    brevo_sender_email: EmailStr | None = None
    brevo_sender_name: str = "SplitMate AI"
    secret_key: str | None = None
    otp_expiry_minutes: int = 5
    otp_max_attempts: int = 5
    otp_resend_cooldown_seconds: int = 60
    otp_rate_limit_per_hour: int = 5
    access_token_expiry_minutes: int = 15
    username_change_cooldown_days: int = Field(default=30, ge=0, le=3650)
    dev_otp_bypass: bool = Field(
        default=False,
        validation_alias="DEV_OTP_BYPASS",
    )
    dev_otp_code: str | None = None
    cors_origins: list[str] = Field(default_factory=list)
    frontend_base_url: str = "http://localhost:5173"
    environment: str = "development"
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "qwen2.5:7b"
    ai_provider: str = "ollama"
    ai_temperature: float = Field(default=0, ge=0, le=2)
    ai_timeout_seconds: int = Field(default=60, ge=1, le=300)
    ai_max_retries: int = Field(default=2, ge=0, le=5)
    langfuse_enabled: bool = False
    langfuse_public_key: str | None = None
    langfuse_secret_key: str | None = None
    langfuse_base_url: str = "https://cloud.langfuse.com"
    mcp_enabled: bool = True
    mcp_server_url: str = "http://localhost:8000/mcp/"
    mcp_timeout_seconds: int = Field(default=10, ge=1, le=120)
    mcp_knowledge_enabled: bool = False
    a2a_enabled: bool = False
    a2a_public_url: str = "http://localhost:8000/a2a/"
    whisper_model: str = "tiny"

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        enable_decoding=False,
    )

    @field_validator("cors_origins", mode="before")
    @classmethod
    def parse_cors_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        return value

    @field_validator("brevo_api_key", "dev_otp_code", mode="before")
    @classmethod
    def strip_optional_credentials(cls, value: object) -> object:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value

    @field_validator("brevo_sender_email", mode="before")
    @classmethod
    def normalize_sender_email(cls, value: object) -> object:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value

    @field_validator("brevo_sender_name", mode="before")
    @classmethod
    def normalize_sender_name(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip() or "SplitMate AI"
        return value

    @field_validator("secret_key")
    @classmethod
    def validate_secret_key(cls, value: str | None) -> str | None:
        if value and len(value) < 32:
            raise ValueError("SECRET_KEY must contain at least 32 characters")
        return value

    @model_validator(mode="after")
    def validate_dev_otp(self) -> "Settings":
        if self.dev_otp_bypass:
            if self.environment.lower() != "development":
                raise ValueError("DEV_OTP_BYPASS is only allowed when ENVIRONMENT=development")
            if not self.dev_otp_code or len(self.dev_otp_code) != 6 or not self.dev_otp_code.isdigit():
                raise ValueError("DEV_OTP_CODE must be a six-digit value when DEV_OTP_BYPASS is enabled")
        return self

    @property
    def effective_cors_origins(self) -> list[str]:
        origins = list(self.cors_origins)
        is_development = self.environment.lower() == "development"
        if is_development and not origins:
            origins.extend(["http://localhost:5173", "http://127.0.0.1:5173"])

        frontend_origin = self.frontend_base_url.rstrip("/")
        if frontend_origin and (is_development or not frontend_origin.startswith(("http://localhost", "http://127.0.0.1"))):
            origins.append(frontend_origin)

        return list(dict.fromkeys(origins))


settings = Settings()
