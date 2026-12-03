from __future__ import annotations

from functools import lru_cache
import json
import logging
from pathlib import Path
import re
from typing import Any, Dict, List, Literal, Optional, Sequence

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

try:
    from src.schemas import IndexConfigSchema
except ImportError:
    from schemas import IndexConfigSchema  # type: ignore[no-redef]


DEFAULT_SANDBOX_JWT_SECRET = "SANDBOX_DEFAULT_JWT_SECRET_KEY_MIN_32_CHARS_LONG!"


class SystemSettings(BaseSettings):
    """
    Centralized, type-safe environment and algorithmic engine settings
    using Pydantic v2 BaseSettings.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Environment & Execution Mode
    environment: str = Field(
        default="sandbox",
        pattern=r"^(sandbox|production|test)$",
        description="Runtime tier: 'sandbox', 'production', or 'test'.",
    )
    log_level: str = Field(
        default="INFO",
        pattern=r"^(DEBUG|INFO|WARNING|ERROR|CRITICAL)$",
        description="Logging level threshold.",
    )
    dry_run: bool = Field(
        default=True,
        description="If True, executes pipeline and sandbox gates without persisting state mutations.",
    )

    # Paths & Persistence (Phase 1 Local Parquet & JSON Store)
    base_dir: Path = Field(
        default_factory=lambda: Path(__file__).resolve().parent.parent,
        description="Repository root directory.",
    )
    index_registry_path: Path = Field(
        default=Path("config/index_registry.json"),
        description="Relative or absolute path to index registry JSON.",
    )
    parquet_data_dir: Path = Field(
        default=Path("data/ohlcv_parquet"),
        description="Directory storing rolling historical OHLCV Parquet files.",
    )
    virtual_portfolio_path: Path = Field(
        default=Path("data/virtual_portfolio.json"),
        description="Path to local single-tenant or default portfolio ledger JSON.",
    )

    # Quantitative Lookback & Risk Constants (Simons & López de Prado Invariants)
    screening_lookback_days: int = Field(
        default=250,
        ge=200,
        le=500,
        description="Rolling lookback window for feature calculation and screening.",
    )
    backtest_lookback_days: int = Field(
        default=500,
        ge=250,
        le=1000,
        description="Rolling window for Walk-Forward out-of-sample Meta-Labeling simulation.",
    )
    split_detection_tolerance: float = Field(
        default=0.15,
        gt=0.05,
        le=0.50,
        description="Maximum relative t-1 price difference before flagging a corporate action split.",
    )
    top_n_candidates_per_index: int = Field(
        default=10,
        ge=1,
        le=50,
        description="Maximum candidates passed to Meta-Labeling per index.",
    )
    default_max_portfolio_heat_pct: float = Field(
        default=0.06,
        gt=0.0,
        le=0.15,
        description="Jim Simons maximum portfolio heat ceiling (sum open risk / equity <= 6.0%).",
    )
    base_risk_per_trade_pct: float = Field(
        default=0.01,
        gt=0.001,
        le=0.05,
        description="Base risk per trade before conviction scaling (1.0% default).",
    )

    # Data Ingestion Resilience
    yfinance_batch_size: int = Field(
        default=50,
        ge=1,
        le=200,
        description="Maximum symbols requested in a single yfinance download chunk.",
    )
    yfinance_max_retries: int = Field(
        default=4,
        ge=1,
        le=10,
        description="Maximum retry attempts on network or HTTP 429 errors.",
    )
    yfinance_base_backoff_sec: float = Field(
        default=1.5,
        ge=0.5,
        le=10.0,
        description="Exponential backoff base sleep duration in seconds.",
    )

    # Primary Market Data Provider Credentials (Step C.1 / D.3 Alpaca Data API v2)
    alpaca_api_key: Optional[SecretStr] = Field(
        default=None,
        description="Alpaca Market Data API v2 Key ID encapsulated in SecretStr.",
    )
    alpaca_secret_key: Optional[SecretStr] = Field(
        default=None,
        description="Alpaca Market Data API v2 Secret Key encapsulated in SecretStr.",
    )
    alpaca_data_feed: Literal["iex", "sip"] = Field(
        default="iex",
        description="Alpaca Market Data feed tier ('iex' for Free Tier, 'sip' for Paid).",
    )

    # Telegram Notification Secrets
    telegram_bot_token: Optional[str] = Field(
        default=None,
        description="Telegram Bot API token for outbound HTML dispatch.",
    )
    telegram_chat_id: Optional[str] = Field(
        default=None,
        description="Telegram target chat identifier.",
    )

    # Multi-Tenant Security & Future Cloud Migration (Argon2id / JWT / Supabase)
    jwt_secret_key: str = Field(
        default=DEFAULT_SANDBOX_JWT_SECRET,
        min_length=32,
        description="Cryptographic secret key for HS256 JWT validation.",
    )
    jwt_algorithm: str = Field(
        default="HS256",
        description="Cryptographic algorithm for JWT generation.",
    )
    jwt_access_token_expire_minutes: int = Field(
        default=60,
        ge=5,
        le=1440,
        description="Access token lifespan in minutes.",
    )
    supabase_url: Optional[str] = Field(
        default=None,
        description="Supabase / PostgreSQL cloud endpoint URL.",
    )
    supabase_service_key: Optional[str] = Field(
        default=None,
        description="Supabase service role secret key.",
    )

    @field_validator("jwt_secret_key", mode="before")
    @classmethod
    def coerce_empty_jwt_secret_key(cls, v: Any) -> Any:
        """
        Coerces unset or empty-string CI environment variables (e.g., JWT_SECRET_KEY="")
        to a valid 32+ character sandbox default key so sandbox/test runs never crash,
        while production enforcement is handled by the model_validator.
        """
        if v is None or (isinstance(v, str) and not v.strip()):
            return DEFAULT_SANDBOX_JWT_SECRET
        return v.strip() if isinstance(v, str) else v

    @field_validator(
        "telegram_bot_token",
        "telegram_chat_id",
        "supabase_url",
        "supabase_service_key",
        mode="before",
    )
    @classmethod
    def normalize_optional_empty_strings(cls, v: Any) -> Optional[str]:
        """
        Normalizes empty or whitespace-only environment variables to None.
        """
        if v is None:
            return None
        if isinstance(v, str):
            stripped = v.strip()
            return stripped if stripped else None
        return str(v)

    @field_validator("alpaca_api_key", "alpaca_secret_key", mode="before")
    @classmethod
    def normalize_optional_secret_strings(cls, v: Any) -> Optional[SecretStr]:
        """Normalizes unset or whitespace-only Alpaca credentials to None while preserving SecretStr."""
        if v is None:
            return None
        if isinstance(v, SecretStr):
            raw = v.get_secret_value().strip()
            return SecretStr(raw) if raw else None
        if isinstance(v, str):
            stripped = v.strip()
            return SecretStr(stripped) if stripped else None
        coerced = str(v).strip()
        return SecretStr(coerced) if coerced else None

    @field_validator("alpaca_data_feed", mode="before")
    @classmethod
    def normalize_alpaca_data_feed(cls, v: Any) -> Any:
        if v is None or (isinstance(v, str) and not v.strip()):
            return "iex"
        return v.strip().lower() if isinstance(v, str) else v

    @property
    def has_alpaca_credentials(self) -> bool:
        return bool(
            self.alpaca_api_key
            and self.alpaca_api_key.get_secret_value().strip()
            and self.alpaca_secret_key
            and self.alpaca_secret_key.get_secret_value().strip()
        )

    def get_explicit_secrets(self) -> List[str]:
        """Returns non-empty runtime secret values for startup SecretRedactingFilter registration."""
        candidates: List[str] = []
        for secret_val in (self.alpaca_api_key, self.alpaca_secret_key):
            if secret_val is not None:
                raw = secret_val.get_secret_value().strip()
                if raw:
                    candidates.append(raw)
        for plain_val in (
            self.telegram_bot_token,
            self.supabase_service_key,
        ):
            if plain_val and plain_val.strip():
                candidates.append(plain_val.strip())
        if self.jwt_secret_key and self.jwt_secret_key != DEFAULT_SANDBOX_JWT_SECRET:
            candidates.append(self.jwt_secret_key)
        return candidates

    @model_validator(mode="after")
    def resolve_paths_and_enforce_production_secrets(self) -> SystemSettings:
        """
        1. Enforces that production environments never run with default/placeholder JWT keys.
        2. Resolves relative paths against base_dir and ensures target directories exist.
        """
        if self.environment == "production":
            upper_secret = self.jwt_secret_key.upper()
            if "SANDBOX_DEFAULT" in upper_secret or "CHANGE_ME" in upper_secret:
                raise ValueError(
                    "CRITICAL SECURITY VIOLATION: Production environment requires a strong, "
                    "non-default JWT_SECRET_KEY (>= 32 characters). Default or placeholder keys "
                    "('SANDBOX_DEFAULT' / 'CHANGE_ME') are strictly prohibited in production."
                )

        # Resolve index_registry_path
        if not self.index_registry_path.is_absolute():
            object.__setattr__(
                self,
                "index_registry_path",
                (self.base_dir / self.index_registry_path).resolve(),
            )

        # Resolve parquet_data_dir
        if not self.parquet_data_dir.is_absolute():
            object.__setattr__(
                self,
                "parquet_data_dir",
                (self.base_dir / self.parquet_data_dir).resolve(),
            )

        # Resolve virtual_portfolio_path
        if not self.virtual_portfolio_path.is_absolute():
            object.__setattr__(
                self,
                "virtual_portfolio_path",
                (self.base_dir / self.virtual_portfolio_path).resolve(),
            )

        # Ensure local persistence directories exist
        self.ensure_directories()

        return self

    def ensure_directories(self) -> None:
        """
        Idempotently creates all configured local data, Parquet cache, state, and log
        directories. Also reconciles `parquet_data_dir` when a test overrides `base_dir`
        or `parquet_cache_dir` via `model_copy(update=...)`.
        """
        custom_parquet_cache = getattr(self, "parquet_cache_dir", None)
        if isinstance(custom_parquet_cache, Path):
            resolved_cache = (
                custom_parquet_cache
                if custom_parquet_cache.is_absolute()
                else (self.base_dir / custom_parquet_cache).resolve()
            )
            try:
                self.parquet_data_dir.relative_to(self.base_dir.resolve())
            except ValueError:
                object.__setattr__(self, "parquet_data_dir", resolved_cache)

        self.parquet_data_dir.mkdir(parents=True, exist_ok=True)
        self.virtual_portfolio_path.parent.mkdir(parents=True, exist_ok=True)

        for extra_dir_attr in ("data_dir", "parquet_cache_dir", "state_dir", "logs_dir"):
            extra_path = getattr(self, extra_dir_attr, None)
            if isinstance(extra_path, Path):
                target_dir = (
                    extra_path
                    if extra_path.is_absolute()
                    else (self.base_dir / extra_path).resolve()
                )
                target_dir.mkdir(parents=True, exist_ok=True)



def load_index_registry(registry_path: Path) -> Dict[str, IndexConfigSchema]:
    """
    Reads, parses, and validates the index registry JSON file.
    Validates each entry against IndexConfigSchema and ensures key consistency.
    """
    if not registry_path.exists():
        raise FileNotFoundError(
            f"Index registry configuration file not found at: {registry_path.resolve()}"
        )

    try:
        raw_text = registry_path.read_text(encoding="utf-8")
        data = json.loads(raw_text)
    except Exception as exc:
        raise ValueError(f"Failed to parse index registry JSON at {registry_path}: {exc}") from exc

    if not isinstance(data, dict) or not data:
        raise ValueError(
            f"Index registry at {registry_path} must be a non-empty JSON object mapping index IDs to configurations."
        )

    validated_registry: Dict[str, IndexConfigSchema] = {}
    for index_key, raw_cfg in data.items():
        if not isinstance(raw_cfg, dict):
            raise ValueError(f"Registry entry '{index_key}' must be a dictionary configuration.")

        cfg_schema = IndexConfigSchema.model_validate(raw_cfg)

        if cfg_schema.index_id != index_key:
            raise ValueError(
                f"Index registry key mismatch: Dictionary key '{index_key}' does not match schema index_id '{cfg_schema.index_id}'."
            )

        validated_registry[index_key] = cfg_schema

    if not validated_registry:
        raise ValueError(f"No valid index configurations found in registry at {registry_path}.")

    return validated_registry


@lru_cache(maxsize=1)
def get_settings() -> SystemSettings:
    """Returns a cached singleton instance of SystemSettings."""
    return SystemSettings()


def get_active_indices(settings: Optional[SystemSettings] = None) -> Dict[str, IndexConfigSchema]:
    """
    Loads the index registry and returns only indices configured with is_active=True.
    """
    cfg = settings or get_settings()
    registry = load_index_registry(cfg.index_registry_path)
    return {idx_id: index_cfg for idx_id, index_cfg in registry.items() if index_cfg.is_active}


class EngineSettings(BaseSettings):
    """
    Centralized, type-safe environment configuration per Step D.3 (Alpaca v2 Edition)
    using Pydantic v2 BaseSettings. All sensitive credentials are encapsulated in
    SecretStr to prevent accidental exposure in stack traces, logs, or serialized dicts.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        populate_by_name=True,
        extra="ignore",
        frozen=True,
    )

    # Operational Environment
    quant_env: Literal["development", "staging", "production", "test"] = Field(
        default="production", validation_alias="QUANT_ENV"
    )
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = Field(
        default="INFO", validation_alias="LOG_LEVEL"
    )

    # Storage & Cache Paths
    state_store_path: Path = Field(
        default=Path("data/state/virtual_portfolio.json"),
        validation_alias="STATE_STORE_PATH",
    )
    parquet_cache_path: Path = Field(
        default=Path("data/cache/market_data_window.parquet"),
        validation_alias="PARQUET_CACHE_PATH",
    )
    excluded_tickers_path: Path = Field(
        default=Path("config/excluded_tickers.txt"),
        validation_alias="EXCLUDED_TICKERS_PATH",
    )

    # Primary Market Data Provider Credentials (Step C.1 Alpaca Data API v2)
    alpaca_api_key: Optional[SecretStr] = Field(
        default=None, validation_alias="ALPACA_API_KEY"
    )
    alpaca_secret_key: Optional[SecretStr] = Field(
        default=None, validation_alias="ALPACA_SECRET_KEY"
    )
    alpaca_data_feed: Literal["iex", "sip"] = Field(
        default="iex", validation_alias="ALPACA_DATA_FEED"
    )

    # Encrypted Dispatch Credentials (Step E.1 Telegram Integration)
    telegram_bot_token: Optional[SecretStr] = Field(
        default=None, validation_alias="TELEGRAM_BOT_TOKEN"
    )
    telegram_chat_id: Optional[SecretStr] = Field(
        default=None, validation_alias="TELEGRAM_CHAT_ID"
    )

    # Phase 2 Multi-Tenant Database & JWT Signing Secrets
    database_url: Optional[SecretStr] = Field(
        default=None, validation_alias="DATABASE_URL"
    )
    jwt_secret_key: SecretStr = Field(
        default=SecretStr("change-me-in-production-min-32-bytes-cryptographic-key"),
        validation_alias="JWT_SECRET_KEY",
    )
    jwt_expiration_minutes: int = Field(
        default=60, ge=5, le=1440, validation_alias="JWT_EXPIRATION_MINUTES"
    )

    @field_validator(
        "alpaca_api_key",
        "alpaca_secret_key",
        "telegram_bot_token",
        "telegram_chat_id",
        "database_url",
        mode="before",
    )
    @classmethod
    def normalize_optional_secrets(cls, v: Any) -> Optional[SecretStr]:
        if v is None:
            return None
        if isinstance(v, SecretStr):
            raw = v.get_secret_value().strip()
            return SecretStr(raw) if raw else None
        if isinstance(v, str):
            stripped = v.strip()
            return SecretStr(stripped) if stripped else None
        coerced = str(v).strip()
        return SecretStr(coerced) if coerced else None

    @field_validator("alpaca_data_feed", mode="before")
    @classmethod
    def normalize_feed(cls, v: Any) -> Any:
        if v is None or (isinstance(v, str) and not v.strip()):
            return "iex"
        return v.strip().lower() if isinstance(v, str) else v

    @property
    def has_alpaca_credentials(self) -> bool:
        return bool(
            self.alpaca_api_key
            and self.alpaca_api_key.get_secret_value().strip()
            and self.alpaca_secret_key
            and self.alpaca_secret_key.get_secret_value().strip()
        )

    def get_explicit_secrets(self) -> List[str]:
        """Collects non-empty SecretStr raw values for SecretRedactingFilter registration."""
        values: List[str] = []
        for field_val in (
            self.alpaca_api_key,
            self.alpaca_secret_key,
            self.telegram_bot_token,
            self.database_url,
            self.jwt_secret_key,
        ):
            if field_val is not None:
                raw = field_val.get_secret_value().strip()
                if raw:
                    values.append(raw)
        return values

    @field_validator("jwt_secret_key")
    @classmethod
    def enforce_strong_jwt_secret_in_prod(cls, v: SecretStr, info: Any) -> SecretStr:
        env = info.data.get("quant_env", "production")
        raw_secret = v.get_secret_value()
        if env == "production" and len(raw_secret) < 32:
            raise ValueError(
                "SECURITY VIOLATION: JWT_SECRET_KEY must be at least 32 characters in production."
            )
        return v

    def ensure_directories(self) -> None:
        """Idempotently creates parent directories for state_store_path and parquet_cache_path."""
        self.state_store_path.parent.mkdir(parents=True, exist_ok=True)
        self.parquet_cache_path.parent.mkdir(parents=True, exist_ok=True)



class SecretRedactingFilter(logging.Filter):
    """
    Intercepts all Python log messages and masks sensitive credential patterns
    (Alpaca API Keys/Secrets, Telegram Bot Tokens, Bearer JWTs, and PostgreSQL URIs)
    before they can be written to stdout, GitHub Actions, or Cloud Run logs.
    """

    # Matches Alpaca Key IDs (PK... for Paper, AK... for Live)
    _ALPACA_KEY_REGEX = re.compile(r"\b[PA]K[A-Z0-9]{18,22}\b")
    # Matches Telegram Bot tokens (e.g., 123456789:ABCdefGHIjklMNOpqrSTUvwxYZ123456789)
    _TELEGRAM_TOKEN_REGEX = re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b")
    # Matches Bearer tokens
    _BEARER_REGEX = re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE)
    # Matches PostgreSQL connection credentials
    _PG_URI_REGEX = re.compile(r"(postgres(?:ql(?:\+psycopg)?)?://[^:]+:)([^@]+)(@)")

    def __init__(self, explicit_secrets: Optional[Sequence[str]] = None) -> None:
        super().__init__()
        cleaned = [
            s.strip()
            for s in (explicit_secrets or [])
            if isinstance(s, str) and len(s.strip()) >= 6
        ]
        # Sort longest-first so composite secrets redact cleanly before shorter substrings
        self.explicit_secrets: List[str] = sorted(set(cleaned), key=len, reverse=True)

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        redacted = self._redact_text(msg)
        if redacted != msg:
            record.msg = redacted
            record.args = ()
        elif isinstance(record.msg, str):
            redacted_template = self._redact_text(record.msg)
            if redacted_template != record.msg:
                record.msg = redacted_template

        if record.exc_text:
            record.exc_text = self._redact_text(record.exc_text)
        return True

    def _redact_text(self, text: str) -> str:
        sanitized = self._ALPACA_KEY_REGEX.sub("[REDACTED_ALPACA_KEY]", text)
        sanitized = self._TELEGRAM_TOKEN_REGEX.sub("[REDACTED_TELEGRAM_TOKEN]", sanitized)
        sanitized = self._BEARER_REGEX.sub(r"\1[REDACTED_JWT]", sanitized)
        sanitized = self._PG_URI_REGEX.sub(r"\1[REDACTED_DB_PASSWORD]\3", sanitized)
        for secret in self.explicit_secrets:
            if secret in sanitized:
                sanitized = sanitized.replace(secret, "[REDACTED_SECRET]")
        return sanitized

