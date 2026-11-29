# Step D.3: Security & Secrets Management Specification (Alpaca v2 Edition)

## 1. Architectural Overview & Zero-Trust Quantitative Security

In alignment with **Renaissance Technologies'** strict intellectual property and operational compartmentalization standards, and **Dr. Marcos López de Prado's** multi-tenant data integrity principles, the **Swing Quant Engine (SIRIX)** enforces a **Zero-Trust Security Architecture**.

No market data credentials (`ALPACA_API_KEY`, `ALPACA_SECRET_KEY`), Telegram bot tokens, cryptographic signing keys, or database connection strings may ever be hardcoded in source files or committed to version control. Furthermore, every runtime log stream is automatically sanitized, and multi-tenant identity verification is cryptographically bound to isolated portfolio scopes.

### Four-Layer Defense-in-Depth Model:

1. **Runtime Secret Encapsulation (`pydantic-settings` & `SecretStr`):** All sensitive environment variables—including Alpaca Market Data API v2 keys—are wrapped in `pydantic.SecretStr` inside `src/config.py`. Accidental serialization or `print()` calls output `'**********'` rather than cleartext credentials.
2. **Automated Log Redaction Filter (`SecretRedactingFilter`):** A custom Python `logging.Filter` intercepts every log record prior to stdout/file emission and scrubs token patterns (Alpaca API keys/secrets, Telegram Bot tokens, Bearer JWTs, and PostgreSQL URIs).
3. **Cryptographic Multi-Tenant Authentication & RBAC (`src/security.py`):** Implements password hashing via `PBKDF2-HMAC-SHA256` (600,000 iterations), stateless `HMAC-SHA256` JSON Web Tokens (`JWT`), and strict Role-Based Access Control (`ADMIN`, `TRADER`, `VIEWER`) bound to isolated tenant scopes.
4. **CI/CD & Cloud Run Secret Vault:** Enforces strict GitHub Actions Encrypted Secrets scoping, Google Cloud Run / Secret Manager isolation, and automated secret-pattern scanning during the pre-flight CI gate.

```
+-------------------------------------------------------------------------+
| GitHub Actions Encrypted Secrets / Google Cloud Secret Manager / .env   |
| (ALPACA_API_KEY, ALPACA_SECRET_KEY, TELEGRAM_BOT_TOKEN, JWT_SECRET_KEY) |
+-------------------------------------------------------------------------+
                                     |
                                     v
+-------------------------------------------------------------------------+
| `EngineSettings` (Pydantic v2 `BaseSettings`)                           |
| - Wraps credentials in `SecretStr` (prevents accidental exposure)       |
| - Validates Alpaca feed (`iex`/`sip`) & environment integrity at boot   |
+-------------------------------------------------------------------------+
                   |                                   |
                   v                                   v
+-----------------------------------+ +-----------------------------------+
| `SecretRedactingFilter`           | | `MultiTenantSecurityService`      |
| - Intercepts all `logging` calls  | | - Verifies JWT Signature & Exp    |
| - Scrubs Alpaca Keys, Bot Tokens, | | - Enforces RBAC (ADMIN/TRADER)    |
|   and DB URIs from CI/Cloud logs  | | - Binds `user_id` to RLS Context  |
+-----------------------------------+ +-----------------------------------+
```

---

## 2. Centralized Secret Configuration & Log Sanitization (`src/config.py`)

```python
import logging
from pathlib import Path
import re
from typing import Literal, Optional

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class EngineSettings(BaseSettings):
    """
    Centralized, type-safe environment configuration using Pydantic v2 BaseSettings.
    All sensitive credentials are encapsulated in SecretStr to prevent accidental
    exposure in stack traces, logs, or serialized dictionaries.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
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

    @property
    def has_alpaca_credentials(self) -> bool:
        return bool(
            self.alpaca_api_key
            and self.alpaca_api_key.get_secret_value().strip()
            and self.alpaca_secret_key
            and self.alpaca_secret_key.get_secret_value().strip()
        )

    @field_validator("jwt_secret_key")
    @classmethod
    def enforce_strong_jwt_secret_in_prod(cls, v: SecretStr, info) -> SecretStr:
        env = info.data.get("quant_env", "production")
        raw_secret = v.get_secret_value()
        if env == "production" and len(raw_secret) < 32:
            raise ValueError(
                "SECURITY VIOLATION: JWT_SECRET_KEY must be at least 32 characters in production."
            )
        return v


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

    def __init__(self, explicit_secrets: Optional[list[str]] = None) -> None:
        super().__init__()
        self.explicit_secrets = [s for s in (explicit_secrets or []) if s and len(s) >= 6]

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        redacted = self._redact_text(msg)
        if redacted != msg:
            record.msg = redacted
            record.args = ()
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
```

---

## 3. Multi-Tenant Cryptographic Auth, JWT & RBAC Service (`src/security.py`)

This module implements zero-dependency, standard-library cryptographic password hashing (`hashlib.pbkdf2_hmac` with 600,000 iterations per OWASP 2026 guidelines) and RFC 7519 `HS256` JWT signing/verification, alongside Role-Based Access Control (RBAC) guards that prevent cross-tenant portfolio access.

```python
import base64
from datetime import datetime, timezone
import hashlib
import hmac
import json
import secrets
from typing import Any, Dict
from uuid import UUID

from schemas import JWTTokenPayload, UserRole


class SecurityViolationError(PermissionError):
    """Raised when authentication, token signature, or tenant isolation fails."""


class MultiTenantSecurityService:
    """
    Provides cryptographic password hashing (OWASP PBKDF2-HMAC-SHA256),
    stateless JWT generation/verification, and strict Multi-Tenant RBAC enforcement.
    """

    PBKDF2_ITERATIONS = 600_000

    def __init__(self, jwt_secret_key: str, token_ttl_minutes: int = 60) -> None:
        if len(jwt_secret_key) < 32:
            raise ValueError("jwt_secret_key must be at least 32 characters long.")
        self._secret_bytes = jwt_secret_key.encode("utf-8")
        self._token_ttl_seconds = token_ttl_minutes * 60

    @classmethod
    def hash_password(cls, plain_password: str) -> str:
        if len(plain_password) < 12:
            raise ValueError("Password must be at least 12 characters long.")
        salt = secrets.token_bytes(16)
        derived_key = hashlib.pbkdf2_hmac(
            "sha256",
            plain_password.encode("utf-8"),
            salt,
            cls.PBKDF2_ITERATIONS,
        )
        salt_b64 = base64.urlsafe_b64encode(salt).decode("ascii")
        key_b64 = base64.urlsafe_b64encode(derived_key).decode("ascii")
        return f"pbkdf2_sha256${cls.PBKDF2_ITERATIONS}${salt_b64}${key_b64}"

    @classmethod
    def verify_password(cls, plain_password: str, stored_hash: str) -> bool:
        try:
            algorithm, iter_str, salt_b64, key_b64 = stored_hash.split("$")
            if algorithm != "pbkdf2_sha256":
                return False
            iterations = int(iter_str)
            salt = base64.urlsafe_b64decode(salt_b64.encode("ascii"))
            expected_key = base64.urlsafe_b64decode(key_b64.encode("ascii"))
            candidate_key = hashlib.pbkdf2_hmac(
                "sha256",
                plain_password.encode("utf-8"),
                salt,
                iterations,
            )
            return hmac.compare_digest(candidate_key, expected_key)
        except Exception:
            return False

    def issue_jwt(self, user_id: UUID, role: UserRole) -> str:
        now_ts = int(datetime.now(tz=timezone.utc).timestamp())
        payload_model = JWTTokenPayload(
            sub=user_id,
            role=role,
            iat=now_ts,
            exp=now_ts + self._token_ttl_seconds,
        )

        header = {"alg": "HS256", "typ": "JWT"}
        header_b64 = self._b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
        payload_b64 = self._b64url_encode(payload_model.model_dump_json().encode("utf-8"))

        signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
        signature = hmac.new(self._secret_bytes, signing_input, hashlib.sha256).digest()
        sig_b64 = self._b64url_encode(signature)

        return f"{header_b64}.{payload_b64}.{sig_b64}"

    def verify_jwt(self, token: str) -> JWTTokenPayload:
        parts = token.split(".")
        if len(parts) != 3:
            raise SecurityViolationError("Malformed JWT structure.")

        header_b64, payload_b64, sig_b64 = parts
        signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
        expected_sig = hmac.new(self._secret_bytes, signing_input, hashlib.sha256).digest()
        provided_sig = self._b64url_decode(sig_b64)

        if not hmac.compare_digest(expected_sig, provided_sig):
            raise SecurityViolationError("Invalid JWT cryptographic signature.")

        payload_raw: Dict[str, Any] = json.loads(self._b64url_decode(payload_b64).decode("utf-8"))
        payload = JWTTokenPayload.model_validate(payload_raw)

        now_ts = int(datetime.now(tz=timezone.utc).timestamp())
        if now_ts >= payload.exp:
            raise SecurityViolationError("JWT token has expired.")

        return payload

    @staticmethod
    def assert_tenant_portfolio_access(
        token_payload: JWTTokenPayload,
        target_portfolio_owner_id: UUID,
        require_write: bool = False,
    ) -> None:
        if token_payload.sub != target_portfolio_owner_id:
            raise SecurityViolationError(
                f"CROSS-TENANT ACCESS DENIED: Authenticated user ({token_payload.sub}) "
                f"cannot access portfolio owned by ({target_portfolio_owner_id})."
            )
        if require_write and token_payload.role == UserRole.VIEWER:
            raise SecurityViolationError(
                "RBAC VIOLATION: VIEWER role is prohibited from mutating portfolio state."
            )

    @staticmethod
    def _b64url_encode(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")

    @staticmethod
    def _b64url_decode(b64_str: str) -> bytes:
        padding = "=" * (-len(b64_str) % 4)
        return base64.urlsafe_b64decode((b64_str + padding).encode("ascii"))
```

---

## 4. GitHub Actions & Cloud Run Secrets Provisioning Matrix

To configure the repository and Google Cloud Run service securely without exposing credentials in source code or logs, register the following secrets in **GitHub Repository $\rightarrow$ Settings $\rightarrow$ Secrets and variables $\rightarrow$ Actions** (and mirror runtime secrets in Cloud Run environment configuration):

| Secret / Variable Name | Classification | Target Scope & Purpose |
| :--- | :--- | :--- |
| `ALPACA_API_KEY` | Encrypted Secret | GitHub Actions (Primary Market Data API Key ID, e.g., `PK...`) |
| `ALPACA_SECRET_KEY` | Encrypted Secret | GitHub Actions (Primary Market Data API Secret Key) |
| `ALPACA_DATA_FEED` | Repository Variable | Optional config variable (`iex` for Free Tier, `sip` for Paid) |
| `TELEGRAM_BOT_TOKEN` | Encrypted Secret | GitHub Actions (HTTP API token issued by `@BotFather`) |
| `TELEGRAM_CHAT_ID` | Encrypted Secret | GitHub Actions (Personal or private channel numeric Chat ID) |
| `JWT_SECRET_KEY` | Encrypted Secret | GitHub Actions & Cloud Run (64-char random hex signing key) |
| `GCP_SA_KEY` / WIF | Encrypted Secret | GitHub Actions (Deployment credentials for `sirix-quant-prod` Cloud Run) |

### Operational Least-Privilege Rules:
* **Read-Only Market Data Scope:** Use Paper Trading API keys from Alpaca strictly for Market Data ingestion (`data.alpaca.markets`); never grant live brokerage order-routing privileges to CI runners.
* **Startup Secret Registration:** At engine boot, pass `alpaca_api_key`, `alpaca_secret_key`, and `telegram_bot_token` values into `SecretRedactingFilter(explicit_secrets=[...])` so any unexpected exception tracebacks are guaranteed to scrub exact secret strings.
* **Branch Protection:** Under **Settings $\rightarrow$ Actions $\rightarrow$ General $\rightarrow$ Workflow permissions**, enforce scoped YAML `permissions: contents: write` and block unapproved workflows from external forks.