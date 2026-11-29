from __future__ import annotations

import logging
from pathlib import Path

from pydantic import SecretStr, ValidationError
import pytest

from src.config import EngineSettings, SecretRedactingFilter, SystemSettings
from src.main import configure_logging


# =============================================================================
# 1. ENGINE SETTINGS & SYSTEM SETTINGS (ALPACA V2 SECRETSTR ENCAPSULATION)
# =============================================================================


def test_engine_settings_alpaca_secretstr_encapsulation_and_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ALPACA_API_KEY", raising=False)
    monkeypatch.delenv("ALPACA_SECRET_KEY", raising=False)
    monkeypatch.delenv("ALPACA_DATA_FEED", raising=False)

    empty_settings = EngineSettings(_env_file=None, quant_env="test")
    assert empty_settings.alpaca_api_key is None
    assert empty_settings.alpaca_secret_key is None
    assert empty_settings.alpaca_data_feed == "iex"
    assert empty_settings.has_alpaca_credentials is False

    paper_key = "PK" + "A1B2C3D4E5F6G7H8I9J0"
    paper_secret = "super-secret-alpaca-signing-material-987654"
    configured = EngineSettings(
        _env_file=None,
        quant_env="production",
        ALPACA_API_KEY=paper_key,
        ALPACA_SECRET_KEY=paper_secret,
        ALPACA_DATA_FEED="sip",
        JWT_SECRET_KEY="a" * 40,
    )

    assert isinstance(configured.alpaca_api_key, SecretStr)
    assert isinstance(configured.alpaca_secret_key, SecretStr)
    assert configured.alpaca_data_feed == "sip"
    assert configured.has_alpaca_credentials is True
    assert configured.alpaca_api_key.get_secret_value() == paper_key
    assert configured.alpaca_secret_key.get_secret_value() == paper_secret

    # Cleartext secrets must never appear in str() or repr()
    assert paper_key not in repr(configured)
    assert paper_secret not in repr(configured)
    assert paper_key not in str(configured.alpaca_api_key)
    assert paper_secret not in str(configured.alpaca_secret_key)


def test_engine_settings_rejects_invalid_feed_and_short_prod_jwt() -> None:
    with pytest.raises(ValidationError):
        EngineSettings(_env_file=None, quant_env="test", ALPACA_DATA_FEED="polygon")

    with pytest.raises(ValidationError, match="at least 32 characters"):
        EngineSettings(_env_file=None, quant_env="production", JWT_SECRET_KEY="too-short")


def test_system_settings_supports_alpaca_v2_secretstr_fields() -> None:
    live_key = "AK" + "Z9Y8X7W6V5U4T3S2R1Q0"
    live_secret = "live-alpaca-secret-value-abcdef123456"

    settings = SystemSettings(
        _env_file=None,
        environment="test",
        alpaca_api_key=live_key,
        alpaca_secret_key=live_secret,
        alpaca_data_feed="SIP",
    )
    assert settings.has_alpaca_credentials is True
    assert settings.alpaca_data_feed == "sip"
    assert isinstance(settings.alpaca_api_key, SecretStr)
    assert isinstance(settings.alpaca_secret_key, SecretStr)
    assert live_key in settings.get_explicit_secrets()
    assert live_secret in settings.get_explicit_secrets()
    assert live_key not in repr(settings)
    assert live_secret not in repr(settings)


# =============================================================================
# 2. SECRET REDACTING LOG FILTER (ALPACA PK/AK, EXPLICIT SECRETS, TELEGRAM, JWT, DB)
# =============================================================================


def test_secret_redacting_filter_masks_alpaca_paper_and_live_keys() -> None:
    paper_key = "PK1234567890ABCDEFGH"
    live_key = "AK9876543210ZYXWVUTSRQ"
    explicit_secret = "alpaca_secret_token_xyz_99887766"

    redactor = SecretRedactingFilter(explicit_secrets=[explicit_secret])

    record = logging.LogRecord(
        name="sirix.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Auth failed for paper=%s live=%s secret=%s",
        args=(paper_key, live_key, explicit_secret),
        exc_info=None,
    )
    assert redactor.filter(record) is True
    final_msg = record.getMessage()

    assert paper_key not in final_msg
    assert live_key not in final_msg
    assert explicit_secret not in final_msg
    assert "[REDACTED_ALPACA_KEY]" in final_msg
    assert "[REDACTED_SECRET]" in final_msg
    assert record.args == ()


def test_secret_redacting_filter_masks_telegram_bearer_and_postgres_credentials() -> None:
    tg_token = "123456789:ABCdefGHIjklMNOpqrSTUvwxYZ012345678"
    bearer_jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjMifQ.signatureTokenValue123"
    pg_uri = "postgresql+psycopg://sirix_admin:SuperSecretDbPass!@10.0.0.5:5432/sirix"

    redactor = SecretRedactingFilter()
    record = logging.LogRecord(
        name="sirix.test",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg=f"tg={tg_token} auth=Bearer {bearer_jwt} db={pg_uri}",
        args=(),
        exc_info=None,
    )
    assert redactor.filter(record) is True
    out = record.getMessage()

    assert tg_token not in out
    assert bearer_jwt not in out
    assert "SuperSecretDbPass!" not in out
    assert "[REDACTED_TELEGRAM_TOKEN]" in out
    assert "Bearer [REDACTED_JWT]" in out
    assert "postgresql+psycopg://sirix_admin:[REDACTED_DB_PASSWORD]@10.0.0.5:5432/sirix" in out


def test_secret_redacting_filter_preserves_benign_log_records() -> None:
    redactor = SecretRedactingFilter(explicit_secrets=["my-super-secret-value"])
    record = logging.LogRecord(
        name="sirix.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Evaluated %d tickers; %d passed screening gates.",
        args=(425, 12),
        exc_info=None,
    )
    assert redactor.filter(record) is True
    assert record.getMessage() == "Evaluated 425 tickers; 12 passed screening gates."


def test_configure_logging_attaches_secret_redacting_filter_without_duplicates() -> None:
    secret_val = "runtime-alpaca-secret-44556677"
    configure_logging("INFO", explicit_secrets=[secret_val])
    configure_logging("INFO", explicit_secrets=[secret_val])

    root_filters = [f for f in logging.getLogger().filters if isinstance(f, SecretRedactingFilter)]
    assert len(root_filters) == 1
    assert secret_val in root_filters[0].explicit_secrets


# =============================================================================
# 3. REQUIREMENTS.TXT DEPENDENCY VERIFICATION
# =============================================================================


def test_requests_dependency_present_in_requirements_txt() -> None:
    req_lines = [
        line.strip().lower()
        for line in Path("requirements.txt").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert any(
        line == "requests" or line.startswith(("requests=", "requests>", "requests<", "requests~"))
        for line in req_lines
    ), "requests must be present in requirements.txt"
