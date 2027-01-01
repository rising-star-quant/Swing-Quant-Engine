from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Iterator
from uuid import UUID

from fastapi.testclient import TestClient
import pytest

from api.main import (
    REFRESH_COOKIE_NAME,
    app,
    get_default_audit_log_seed,
    get_default_portfolio_seed,
    get_default_positions_seed,
    get_default_rejections_seed,
    get_storage_adapter,
)
from src.api_exporter import (
    PRIMARY_SIRIX_USER_ID,
    SirixCloudExporter,
    StateStorageAdapter,
    compute_timeline_phase,
    load_user_guardrails,
)
from src.schemas import VirtualPortfolioLedgerSchema


@pytest.fixture()
def isolated_storage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StateStorageAdapter:
    monkeypatch.delenv("SIRIX_GCS_BUCKET", raising=False)
    monkeypatch.delenv("GCS_BUCKET_NAME", raising=False)
    adapter = StateStorageAdapter(gcs_bucket_name=None, local_data_dir=tmp_path)

    # Verify the production cold-start seed is a clean Day-1 empty slate
    clean_day1_seed = get_default_portfolio_seed()
    assert clean_day1_seed["holdings"] == []
    assert clean_day1_seed["defensive_cash_mode"] is True
    assert clean_day1_seed["summary"]["cash_balance"] == 100000.0
    assert clean_day1_seed["summary"]["total_equity"] == 100000.0
    assert clean_day1_seed["summary"]["invested_value"] == 0.0
    assert clean_day1_seed["audit_badge"]["closed_trades_count"] == 0

    sample_holdings_fixture = {
        **clean_day1_seed,
        "defensive_cash_mode": False,
        "holdings": [
            {
                "ticker": tkr,
                "universe": "RUT",
                "current_price": 105.0,
                "position_value": 10500.0,
                "unrealized_pnl_pct": 5.0,
                "days_held": 3,
                "max_days": 14,
                "timeline_phase": "FRESH",
            }
            for tkr in ("SMCI", "DUOL", "CELH", "ONTO", "ELF")
        ],
    }

    for uid in (PRIMARY_SIRIX_USER_ID, "usr_sirix_pro", "usr_sirix_free"):
        adapter.write_user_json(uid, "portfolio_state.json", sample_holdings_fixture)
        adapter.write_user_json(uid, "positions_detail.json", get_default_positions_seed())
        adapter.write_user_json(uid, "audit_log.json", get_default_audit_log_seed())
        adapter.write_user_json(uid, "scan_rejections.json", get_default_rejections_seed())

    return adapter


@pytest.fixture()
def client(isolated_storage: StateStorageAdapter) -> Iterator[TestClient]:
    app.dependency_overrides[get_storage_adapter] = lambda: isolated_storage
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def _login_for_tier(client: TestClient, email: str) -> str:
    resp = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "SirixQuant#2026!"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == 900
    assert REFRESH_COOKIE_NAME in resp.cookies
    return str(body["access_token"])


# =============================================================================
# 1. HEALTHZ & AUTHENTICATION LIFECYCLE TESTS
# =============================================================================


def test_healthz_probe(client: TestClient) -> None:
    resp = client.get("/healthz")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert data["storage_mode"] == "local_fallback"
    assert data["zero_override_enforced"] is True


def test_jwt_auth_login_refresh_and_logout_lifecycle(client: TestClient) -> None:
    # 1. Invalid password rejected with unified error contract
    bad_resp = client.post(
        "/api/v1/auth/login",
        json={"email": "trader@sirix.quant", "password": "WrongPassword999!"},
    )
    assert bad_resp.status_code == 401
    assert bad_resp.json()["error_code"] == "AUTHENTICATION_FAILED"

    # 2. Valid login issues 15m access token and sets HttpOnly refresh cookie
    login_resp = client.post(
        "/api/v1/auth/login",
        json={"email": "trader@sirix.quant", "password": "SirixQuant#2026!"},
    )
    assert login_resp.status_code == 200
    login_data = login_resp.json()
    assert login_data["user"]["user_id"] == PRIMARY_SIRIX_USER_ID
    assert login_data["user"]["account_tier"] == "EXPERT"

    refresh_cookie_val = login_resp.cookies.get(REFRESH_COOKIE_NAME)
    assert refresh_cookie_val is not None

    # 3. Rotate refresh token via POST /api/v1/auth/refresh
    client.cookies.set(REFRESH_COOKIE_NAME, refresh_cookie_val)
    refresh_resp = client.post("/api/v1/auth/refresh")
    assert refresh_resp.status_code == 200
    assert "access_token" in refresh_resp.json()
    rotated_cookie_val = refresh_resp.cookies.get(REFRESH_COOKIE_NAME)
    assert rotated_cookie_val is not None
    assert rotated_cookie_val != refresh_cookie_val

    # 4. Logout revokes refresh session
    client.cookies.set(REFRESH_COOKIE_NAME, rotated_cookie_val)
    logout_resp = client.post("/api/v1/auth/logout")
    assert logout_resp.status_code == 200

    # Reusing revoked refresh token must fail with 401
    client.cookies.set(REFRESH_COOKIE_NAME, rotated_cookie_val)
    replay_resp = client.post("/api/v1/auth/refresh")
    assert replay_resp.status_code == 401
    assert replay_resp.json()["error_code"] == "TOKEN_REVOKED"


# =============================================================================
# 2. SERVER-SIDE TIER GATING TESTS (FREE vs PRO vs EXPERT)
# =============================================================================


def test_free_tier_gating_restrictions(client: TestClient) -> None:
    token = _login_for_tier(client, "free@sirix.quant")
    headers = {"Authorization": f"Bearer {token}"}

    # 1. Portfolio limited to max 3 holdings with truncated_count > 0
    port_resp = client.get("/api/v1/portfolio", headers=headers)
    assert port_resp.status_code == 200
    port_data = port_resp.json()
    assert len(port_data["holdings"]) == 3
    assert port_data["truncated_count"] == 2

    # 2. Deep-Dive Inspector masks ATR, Conviction, and Risk Contribution as null
    pos_resp = client.get("/api/v1/positions/SMCI", headers=headers)
    assert pos_resp.status_code == 200
    pos_data = pos_resp.json()
    qm = pos_data["quant_metrics"]
    assert qm["atr_14"] is None
    assert qm["atr_pct"] is None
    assert qm["conviction_score"] is None
    assert qm["portfolio_risk_contribution_pct"] is None
    assert len(pos_data["ohlc_7d"]) == 7

    # 3. Search returns REJECTED status without rejection_reasons
    search_resp = client.get("/api/v1/search/NVAX", headers=headers)
    assert search_resp.status_code == 200
    search_data = search_resp.json()
    assert search_data["status"] == "REJECTED"
    assert search_data["rejection_reasons"] is None

    # 4. Audit log truncated to latest 5 closed trades
    audit_resp = client.get("/api/v1/audit-log", headers=headers)
    assert audit_resp.status_code == 200
    audit_data = audit_resp.json()
    assert audit_data["total_count"] == 6
    assert len(audit_data["items"]) == 5

    # 5. PATCH /preferences guardrails blocked with 403 Forbidden
    patch_resp = client.patch(
        "/api/v1/preferences",
        headers=headers,
        json={"guardrails": {"max_portfolio_heat_pct": 5.0}},
    )
    assert patch_resp.status_code == 403
    assert patch_resp.json()["error_code"] == "TIER_RESTRICTED"


def test_pro_tier_entitlements_and_guardrail_protection(client: TestClient) -> None:
    token = _login_for_tier(client, "pro@sirix.quant")
    headers = {"Authorization": f"Bearer {token}"}

    # Unlimited holdings
    port_resp = client.get("/api/v1/portfolio", headers=headers)
    assert port_resp.status_code == 200
    assert len(port_resp.json()["holdings"]) == 5
    assert port_resp.json()["truncated_count"] == 0

    # Full quant metrics visible
    pos_resp = client.get("/api/v1/positions/SMCI", headers=headers)
    assert pos_resp.status_code == 200
    qm = pos_resp.json()["quant_metrics"]
    assert qm["atr_14"] == 2.70
    assert qm["conviction_score"] == 0.84

    # Full search rejection reasons visible
    search_resp = client.get("/api/v1/search/NVAX", headers=headers)
    assert search_resp.status_code == 200
    reasons = search_resp.json()["rejection_reasons"]
    assert isinstance(reasons, list) and len(reasons) == 2
    assert reasons[0]["code"] == "EARNINGS_BLACKOUT"

    # Held ticker search returns HELD status
    held_search = client.get("/api/v1/search/SMCI", headers=headers)
    assert held_search.status_code == 200
    assert held_search.json()["status"] == "HELD"

    # Full audit log visible (all 6 items)
    audit_resp = client.get("/api/v1/audit-log", headers=headers)
    assert audit_resp.status_code == 200
    assert len(audit_resp.json()["items"]) == 6

    # Guardrail mutation still forbidden for PRO tier (403)
    patch_guardrails = client.patch(
        "/api/v1/preferences",
        headers=headers,
        json={"guardrails": {"max_portfolio_heat_pct": 5.5}},
    )
    assert patch_guardrails.status_code == 403
    assert patch_guardrails.json()["error_code"] == "TIER_RESTRICTED"

    # UI preferences update allowed for PRO tier
    patch_ui = client.patch(
        "/api/v1/preferences",
        headers=headers,
        json={"ui": {"language": "en", "theme": "midnight-sapphire"}},
    )
    assert patch_ui.status_code == 200
    assert patch_ui.json()["ui"]["theme"] == "midnight-sapphire"


def test_expert_tier_guardrail_bounds_and_zero_override_immutability(
    client: TestClient,
) -> None:
    token = _login_for_tier(client, "trader@sirix.quant")
    headers = {"Authorization": f"Bearer {token}"}

    # Valid EXPERT guardrail update
    valid_patch = client.patch(
        "/api/v1/preferences",
        headers=headers,
        json={
            "ui": {"language": "he", "theme": "sirius-ice-light"},
            "guardrails": {
                "max_portfolio_heat_pct": 7.5,
                "risk_per_trade_pct": 1.25,
                "time_barrier_days": 12,
                "earnings_blackout_days": 6,
                "zero_override_enforced": True,
                "kill_switch_active": True,
            },
        },
    )
    assert valid_patch.status_code == 200
    updated = valid_patch.json()
    assert updated["guardrails"]["max_portfolio_heat_pct"] == 7.5
    assert updated["guardrails"]["risk_per_trade_pct"] == 1.25
    assert updated["guardrails"]["kill_switch_active"] is True

    # Out-of-bounds max_portfolio_heat_pct (> 10.0) rejected
    oob_heat = client.patch(
        "/api/v1/preferences",
        headers=headers,
        json={"guardrails": {"max_portfolio_heat_pct": 12.0}},
    )
    assert oob_heat.status_code == 422
    assert oob_heat.json()["error_code"] == "VALIDATION_ERROR"

    # Attempt to disable zero_override_enforced rejected
    override_attempt = client.patch(
        "/api/v1/preferences",
        headers=headers,
        json={"guardrails": {"zero_override_enforced": False}},
    )
    assert override_attempt.status_code == 422
    assert override_attempt.json()["error_code"] == "VALIDATION_ERROR"


# =============================================================================
# 3. DEFENSIVE CASH MODE, TIMELINE PHASES & EXPORTER TESTS
# =============================================================================


def test_timeline_phase_boundaries() -> None:
    assert compute_timeline_phase(1, 14) == "FRESH"
    assert compute_timeline_phase(7, 14) == "FRESH"  # 50.0%
    assert compute_timeline_phase(8, 14) == "MATURING"
    assert compute_timeline_phase(11, 14) == "MATURING"  # 78.6% <= 80%
    assert compute_timeline_phase(12, 14) == "CRITICAL"  # 85.7% > 80%
    assert compute_timeline_phase(14, 14) == "CRITICAL"


def test_defensive_cash_mode_and_cloud_exporter(
    client: TestClient,
    isolated_storage: StateStorageAdapter,
) -> None:
    # Export a 100%-cash ledger via SirixCloudExporter
    empty_ledger = VirtualPortfolioLedgerSchema(
        portfolio_id=UUID("00000000-0000-4000-8000-000000000101"),
        user_id=UUID("00000000-0000-4000-8000-000000000001"),
        portfolio_name="Defensive Cash Portfolio",
        as_of_date=date(2026, 11, 13),
        cash_balance=100_000.0,
        total_equity=100_000.0,
        max_portfolio_heat_pct=0.06,
        max_concurrent_positions=10,
        subscribed_indices=["RUT_2000", "SP_400"],
        open_positions={},
        closed_trades_audit=[],
    )

    exporter = SirixCloudExporter(storage_adapter=isolated_storage)
    exported = exporter.export_all(
        ledger=empty_ledger,
        user_id=PRIMARY_SIRIX_USER_ID,
        as_of_date=date(2026, 11, 13),
    )
    assert exported["portfolio_state"]["defensive_cash_mode"] is True

    token = _login_for_tier(client, "trader@sirix.quant")
    port_resp = client.get(
        "/api/v1/portfolio",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert port_resp.status_code == 200
    body = port_resp.json()
    assert body["defensive_cash_mode"] is True
    assert body["holdings"] == []

    # Verify load_user_guardrails helper reads persisted preferences cleanly
    prefs = load_user_guardrails(
        user_id=PRIMARY_SIRIX_USER_ID,
        local_data_dir=isolated_storage.local_data_dir,
    )
    assert prefs.guardrails.zero_override_enforced is True


# =============================================================================
# 4. F04 MULTI-LENS STYLE PARLIAMENT API CONTRACT TESTS
# =============================================================================


def _sample_multi_lens_virtual_portfolio(sniper_as_of: str = "2026-12-09") -> dict:
    return {
        "schema_version": "1.0.0",
        "epoch_id": "EPOCH_001",
        "state_revision_id": "rev-multi-lens-test-001",
        "last_updated_utc": "2026-12-10T19:24:55Z",
        "tenant_portfolios": {
            "sniper": {
                "portfolio_id": "00000000-0000-4000-8000-000000000201",
                "user_id": "00000000-0000-4000-8000-000000000001",
                "portfolio_name": "Sniper Shadow Portfolio",
                "lens_id": "sniper",
                "as_of_date": sniper_as_of,
                "cash_balance": 100000.0,
                "total_equity": 100000.0,
                "max_portfolio_heat_pct": 0.05,
                "max_concurrent_positions": 4,
                "open_positions": {},
                "closed_trades_audit": [
                    {
                        "trade_id": "trd-sniper-1",
                        "ticker": "AMRX",
                        "index_id": "SP_400",
                        "lens_id": "sniper",
                        "entry_date": "2026-12-03",
                        "exit_date": "2026-12-09",
                        "entry_price": 20.0,
                        "exit_price": 23.0,
                        "shares": 100,
                        "bars_held": 4,
                        "exit_reason": "UPPER_BARRIER_TP",
                        "realized_pnl_dollars": 300.0,
                        "realized_pnl_pct": 0.15,
                        "realized_r_multiple": 2.33,
                    }
                ],
            },
            "balanced": {
                "portfolio_id": "00000000-0000-4000-8000-000000000101",
                "user_id": "00000000-0000-4000-8000-000000000001",
                "portfolio_name": "Balanced Shadow Portfolio",
                "lens_id": "balanced",
                "as_of_date": "2026-12-09",
                "cash_balance": 60000.0,
                "total_equity": 101200.0,
                "max_portfolio_heat_pct": 0.06,
                "max_concurrent_positions": 10,
                "open_positions": {
                    "IRWD": {
                        "ticker": "IRWD",
                        "index_id": "RUT_2000",
                        "lens_id": "balanced",
                        "entry_date": "2026-12-03",
                        "entry_price": 6.00,
                        "shares": 1500,
                        "entry_atr": 0.28,
                        "initial_stop_price": 5.44,
                        "trailing_stop_price": 5.44,
                        "highest_close_since_entry": 6.40,
                        "take_profit_price": 7.26,
                        "current_price": 6.40,
                        "bars_held": 4,
                        "max_holding_bars": 14,
                        "initial_risk_dollars": 840.0,
                        "meta_conviction_scalar": 1.15,
                    }
                },
                "closed_trades_audit": [],
            },
            "trend_rider": {
                "portfolio_id": "00000000-0000-4000-8000-000000000203",
                "user_id": "00000000-0000-4000-8000-000000000001",
                "portfolio_name": "Trend Rider Shadow Portfolio",
                "lens_id": "trend_rider",
                "as_of_date": "2026-12-09",
                "cash_balance": 70000.0,
                "total_equity": 102500.0,
                "max_portfolio_heat_pct": 0.06,
                "max_concurrent_positions": 8,
                "open_positions": {
                    "IRWD": {
                        "ticker": "IRWD",
                        "index_id": "RUT_2000",
                        "lens_id": "trend_rider",
                        "entry_date": "2026-12-03",
                        "entry_price": 6.00,
                        "shares": 1200,
                        "entry_atr": 0.28,
                        "initial_stop_price": 5.30,
                        "trailing_stop_price": 5.42,
                        "highest_close_since_entry": 6.40,
                        "take_profit_price": None,
                        "current_price": 6.40,
                        "bars_held": 12,
                        "max_holding_bars": 60,
                        "initial_risk_dollars": 840.0,
                        "meta_conviction_scalar": 1.15,
                    }
                },
                "closed_trades_audit": [],
            },
        },
    }


def test_multi_lens_switching_and_uncapped_trend_rider(
    client: TestClient,
    isolated_storage: StateStorageAdapter,
) -> None:
    isolated_storage.write_root_json(
        "state/virtual_portfolio.json", _sample_multi_lens_virtual_portfolio()
    )
    token = _login_for_tier(client, "trader@sirix.quant")
    headers = {"Authorization": f"Bearer {token}"}

    # Default lens is balanced
    bal_resp = client.get("/api/v1/portfolio/overview", headers=headers)
    assert bal_resp.status_code == 200
    bal = bal_resp.json()
    assert bal["active_lens"]["lens_id"] == "balanced"
    assert bal["active_lens"]["max_holding_days"] == 14
    assert bal["active_lens"]["profit_atr_mult"] == 4.5
    assert bal["max_positions_cap"] == 6
    assert bal["summary"]["max_portfolio_heat_pct"] == 6.0
    assert len(bal["holdings"]) == 1
    assert bal["holdings"][0]["max_days"] == 14

    # Sniper lens: 0 open positions clean empty state + 5.0% heat cap + 1 closed trade
    sniper_resp = client.get("/api/v1/portfolio/overview?lens=sniper", headers=headers)
    assert sniper_resp.status_code == 200
    sniper = sniper_resp.json()
    assert sniper["active_lens"]["lens_id"] == "sniper"
    assert sniper["active_lens"]["max_holding_days"] == 10
    assert sniper["max_positions_cap"] == 4
    assert sniper["summary"]["max_portfolio_heat_pct"] == 5.0
    assert sniper["defensive_cash_mode"] is True
    assert sniper["holdings"] == []
    assert sniper["audit_badge"]["closed_trades_count"] == 1

    # Trend Rider lens: 60d horizon + uncapped Take-Profit (None) in deep-dive inspector
    tr_resp = client.get("/api/v1/portfolio/overview?lens=trend_rider", headers=headers)
    assert tr_resp.status_code == 200
    tr = tr_resp.json()
    assert tr["active_lens"]["lens_id"] == "trend_rider"
    assert tr["active_lens"]["profit_atr_mult"] is None
    assert tr["holdings"][0]["max_days"] == 60
    assert tr["holdings"][0]["timeline_phase"] == "FRESH"  # 12/60 = 20% <= 50%

    dd_resp = client.get("/api/v1/positions/IRWD?lens=trend_rider", headers=headers)
    assert dd_resp.status_code == 200
    dd = dd_resp.json()
    assert dd["lens_id"] == "trend_rider"
    assert dd["barriers"]["take_profit"] is None
    assert dd["barriers"]["max_days"] == 60
    assert dd["barriers"]["chandelier_atr_mult"] == 3.5

    # Per-lens audit log isolation
    sniper_audit = client.get("/api/v1/audit-log?lens=sniper", headers=headers).json()
    assert sniper_audit["total_count"] == 1
    assert sniper_audit["items"][0]["ticker"] == "AMRX"
    assert sniper_audit["items"][0]["r_multiple"] == 2.33

    tr_audit = client.get("/api/v1/audit-log?lens=trend_rider", headers=headers).json()
    assert tr_audit["total_count"] == 0


def test_parliament_comparison_and_stale_epoch_clipping(
    client: TestClient,
    isolated_storage: StateStorageAdapter,
) -> None:
    # Sniper lags by 2 days (>24h drift) relative to balanced & trend_rider
    isolated_storage.write_root_json(
        "state/virtual_portfolio.json",
        _sample_multi_lens_virtual_portfolio(sniper_as_of="2026-12-07"),
    )
    token = _login_for_tier(client, "trader@sirix.quant")
    headers = {"Authorization": f"Bearer {token}"}

    comp_resp = client.get("/api/v1/parliament/comparison", headers=headers)
    assert comp_resp.status_code == 200
    comp = comp_resp.json()
    assert len(comp["lenses"]) == 3
    by_id = {c["lens_id"]: c for c in comp["lenses"]}
    assert by_id["sniper"]["is_stale_epoch"] is True
    assert by_id["balanced"]["is_stale_epoch"] is False
    assert by_id["trend_rider"]["is_stale_epoch"] is False
    # Equity series must clip to latest common date (2026-12-07)
    assert comp["aligned_equity_series"][-1]["date"] == "2026-12-07"


def test_legacy_single_portfolio_fallback_for_non_balanced_lenses(
    client: TestClient,
    isolated_storage: StateStorageAdapter,
) -> None:
    # Flat pre-E.2 virtual_portfolio.json without tenant_portfolios
    isolated_storage.write_root_json(
        "state/virtual_portfolio.json",
        {
            "as_of_date": "2026-12-09",
            "cash_balance": 100000.0,
            "total_equity": 100000.0,
            "open_positions": {},
            "closed_trades_audit": [],
        },
    )
    token = _login_for_tier(client, "trader@sirix.quant")
    headers = {"Authorization": f"Bearer {token}"}

    bal = client.get("/api/v1/portfolio/overview?lens=balanced", headers=headers)
    assert bal.status_code == 200
    assert bal.json()["lens_status"] == "ACTIVE"

    sniper = client.get("/api/v1/portfolio/overview?lens=sniper", headers=headers)
    assert sniper.status_code == 200
    assert sniper.json()["lens_status"] == "AWAITING_NEXT_EOD"

    tr = client.get("/api/v1/portfolio/overview?lens=trend_rider", headers=headers)
    assert tr.status_code == 200
    assert tr.json()["lens_status"] == "AWAITING_NEXT_EOD"


def test_pwa_static_cache_control_headers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Verifies SPA shell (/, /index.html) and /sw.js always emit no-cache headers
    so Cloud Run frontend deployments appear on first load, while content-hashed
    /assets/* files receive long-lived immutable caching.
    """
    import api.main as api_main

    static_dir = tmp_path / "static_gui"
    (static_dir / "assets").mkdir(parents=True)
    (static_dir / "index.html").write_text("<html><body>SIRIX</body></html>", encoding="utf-8")
    (static_dir / "sw.js").write_text("// sw v4", encoding="utf-8")
    (static_dir / "assets" / "index-abc123.js").write_text("console.log('ok');", encoding="utf-8")

    monkeypatch.setattr(api_main, "_STATIC_GUI_DIR", static_dir.resolve())
    client = TestClient(api_main.app)

    root_resp = client.get("/")
    assert root_resp.status_code == 200
    assert "no-cache" in root_resp.headers.get("cache-control", "")
    assert "no-store" in root_resp.headers.get("cache-control", "")

    sw_resp = client.get("/sw.js")
    assert sw_resp.status_code == 200
    assert "no-cache" in sw_resp.headers.get("cache-control", "")
    assert "no-store" in sw_resp.headers.get("cache-control", "")

    asset_resp = client.get("/assets/index-abc123.js")
    assert asset_resp.status_code == 200
    assert "immutable" in asset_resp.headers.get("cache-control", "")


# =============================================================================
# 6. GUI V2 MULTI-LENS DECISION DESK CONTRACTS (V2-07)
# =============================================================================


def _sample_v2_desk_virtual_portfolio() -> dict:
    return {
        "schema_version": "2.0.0",
        "epoch_id": "EPOCH_PROD_V2_1Y",
        "state_revision_id": "rev_v2_desk_test",
        "last_updated_utc": "2026-12-14T21:45:00Z",
        "tenant_portfolios": {
            "00000000-0000-4000-8000-000000000201": {
                "portfolio_id": "00000000-0000-4000-8000-000000000201",
                "lens_id": "sniper",
                "as_of_date": "2026-12-14",
                "cash_balance": 80000.0,
                "total_equity": 100000.0,
                "open_positions": {
                    "CSCO": {
                        "ticker": "CSCO",
                        "index_id": "SP_400",
                        "entry_date": "2026-12-14",
                        "entry_price": 100.0,
                        "current_price": 100.0,
                        "shares": 200,
                        "entry_atr": 3.0,
                        "initial_stop_price": 95.5,
                        "trailing_stop_price": 95.5,
                        "take_profit_price": 110.5,
                        "bars_held": 0,
                        "max_holding_bars": 10,
                        "meta_conviction_scalar": 1.15,
                    }
                },
                "closed_trades_audit": [
                    {
                        "trade_id": "sniper_sell_today",
                        "ticker": "PGNY",
                        "index_id": "SP_400",
                        "entry_date": "2026-12-01",
                        "exit_date": "2026-12-14",
                        "entry_price": 20.0,
                        "exit_price": 21.0,
                        "shares": 100,
                        "bars_held": 9,
                        "exit_reason": "LOWER_BARRIER_SL",
                        "realized_pnl_dollars": 100.0,
                        "realized_r_multiple": 0.5,
                    },
                    {
                        "trade_id": "sniper_epoch_reset",
                        "ticker": "SHV",
                        "index_id": "RUT_2000",
                        "entry_date": "2026-12-01",
                        "exit_date": "2026-12-14",
                        "entry_price": 110.0,
                        "exit_price": 110.0,
                        "shares": 10,
                        "bars_held": 1,
                        "exit_reason": "EPOCH_RESET_LIQUIDATION",
                        "realized_pnl_dollars": 0.0,
                        "realized_r_multiple": 0.0,
                    },
                ],
            },
            "00000000-0000-4000-8000-000000000101": {
                "portfolio_id": "00000000-0000-4000-8000-000000000101",
                "lens_id": "balanced",
                "as_of_date": "2026-12-14",
                "cash_balance": 90000.0,
                "total_equity": 100000.0,
                "open_positions": {
                    "CSCO": {
                        "ticker": "CSCO",
                        "index_id": "SP_400",
                        "entry_date": "2026-12-09",
                        "entry_price": 95.0,
                        "current_price": 100.0,
                        "shares": 100,
                        "entry_atr": 3.0,
                        "initial_stop_price": 89.0,
                        "trailing_stop_price": 94.0,
                        "take_profit_price": 108.5,
                        "bars_held": 4,
                        "max_holding_bars": 14,
                        "meta_conviction_scalar": 1.15,
                    }
                },
                "closed_trades_audit": [
                    {
                        "trade_id": "bal_older_close",
                        "ticker": "KRSA",
                        "index_id": "SP_400",
                        "entry_date": "2026-12-01",
                        "exit_date": "2026-12-08",
                        "entry_price": 50.0,
                        "exit_price": 45.0,
                        "shares": 100,
                        "bars_held": 5,
                        "exit_reason": "LOWER_BARRIER_SL",
                        "realized_pnl_dollars": -500.0,
                        "realized_r_multiple": -1.0,
                    }
                ],
            },
            "00000000-0000-4000-8000-000000000203": {
                "portfolio_id": "00000000-0000-4000-8000-000000000203",
                "lens_id": "trend_rider",
                "as_of_date": "2026-12-14",
                "cash_balance": 85000.0,
                "total_equity": 100000.0,
                "open_positions": {
                    "GKOS": {
                        "ticker": "GKOS",
                        "index_id": "SP_400",
                        "entry_date": "2026-11-01",
                        "entry_price": 140.0,
                        "current_price": 150.0,
                        "shares": 100,
                        "entry_atr": 4.0,
                        "initial_stop_price": 130.0,
                        "trailing_stop_price": 138.0,
                        "take_profit_price": None,
                        "bars_held": 30,
                        "max_holding_bars": 60,
                        "meta_conviction_scalar": 1.0,
                    }
                },
                "closed_trades_audit": [],
            },
        },
    }


def test_desk_endpoint_returns_all_three_lenses_percentages_consensus_and_today_orders(
    client: TestClient,
    isolated_storage: StateStorageAdapter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TARGET_ENVIRONMENT", "staging")
    isolated_storage.write_root_json(
        "state/virtual_portfolio.json", _sample_v2_desk_virtual_portfolio()
    )
    isolated_storage.write_root_json(
        "state/equity_history.json",
        {
            "points": [
                {
                    "date": "2026-12-10",
                    "sniper_nav": 100000.0,
                    "balanced_nav": 110000.0,
                    "trend_rider_nav": 105000.0,
                    "benchmark_iwm_norm": 100.0,
                    "benchmark_mdy_norm": 100.0,
                    "benchmark_spy_norm": 100.0,
                },
                {
                    "date": "2026-12-11",
                    "sniper_nav": 95000.0,
                    "balanced_nav": 99000.0,
                    "trend_rider_nav": 100000.0,
                    "benchmark_iwm_norm": 98.5,
                    "benchmark_mdy_norm": 99.0,
                    "benchmark_spy_norm": 99.2,
                },
                {
                    "date": "2026-12-14",
                    "sniper_nav": 100000.0,
                    "balanced_nav": 100000.0,
                    "trend_rider_nav": 100000.0,
                    "benchmark_iwm_norm": 101.2,
                    "benchmark_mdy_norm": 102.4,
                    "benchmark_spy_norm": 103.1,
                },
            ]
        },
    )

    token = _login_for_tier(client, "trader@sirix.quant")
    headers = {"Authorization": f"Bearer {token}"}

    resp = client.get("/api/v1/desk", headers=headers)
    assert resp.status_code == 200, resp.text
    desk = resp.json()

    assert desk["environment"] == "staging"
    assert desk["as_of_eod"] == "2026-12-14"
    assert set(desk["lenses"].keys()) == {"sniper", "balanced", "trend_rider"}

    # Sniper: 20% invested / 80% cash, 1 BUY today (CSCO), 1 SELL today (PGNY; SHV epoch reset excluded!)
    sniper = desk["lenses"]["sniper"]
    assert sniper["invested_pct"] == 20.0
    assert sniper["cash_pct"] == 80.0
    assert sniper["max_drawdown_pct"] == -5.0
    assert sniper["closed_trades_count"] == 1
    assert sniper["win_rate_pct"] == 100.0
    assert sniper["avg_winner_pct"] == 5.0
    assert len(sniper["today_orders"]["sell"]) == 1
    assert sniper["today_orders"]["sell"][0]["ticker"] == "PGNY"
    assert sniper["today_orders"]["sell"][0]["exit_reason"] == "Stop Loss"
    assert len(sniper["today_orders"]["buy"]) == 1
    assert sniper["today_orders"]["buy"][0]["ticker"] == "CSCO"
    assert sniper["today_orders"]["buy"][0]["weight_pct"] == 20.0
    assert sniper["today_orders"]["buy"][0]["stop_distance_pct"] == -4.5
    assert sniper["today_orders"]["buy"][0]["tp_distance_pct"] == 10.5
    assert sniper["today_orders"]["buy"][0]["consensus_lenses"] == ["balanced"]

    # Balanced: CSCO consensus with sniper, 0 today orders, MDD -10.0%
    bal = desk["lenses"]["balanced"]
    assert bal["invested_pct"] == 10.0
    assert bal["cash_pct"] == 90.0
    assert bal["max_drawdown_pct"] == -10.0
    assert bal["today_orders"]["sell"] == []
    assert bal["today_orders"]["buy"] == []
    assert bal["holdings"][0]["consensus_lenses"] == ["sniper"]

    # Trend Rider: uncapped TP (None), 0 today orders, no consensus peers for GKOS
    tr = desk["lenses"]["trend_rider"]
    assert tr["holdings"][0]["ticker"] == "GKOS"
    assert tr["holdings"][0]["take_profit_price"] is None
    assert tr["holdings"][0]["tp_distance_pct"] is None
    assert tr["holdings"][0]["consensus_lenses"] == []

    # Benchmarks preserved (IWM + MDY + SPY)
    assert len(desk["equity_series"]) == 3
    assert desk["equity_series"][-1]["benchmark_iwm_norm"] == 101.2
    assert desk["equity_series"][-1]["benchmark_mdy_norm"] == 102.4
    assert desk["equity_series"][-1]["benchmark_spy_norm"] == 103.1


def test_audit_log_unified_all_lenses_and_epoch_reset_filtering(
    client: TestClient,
    isolated_storage: StateStorageAdapter,
) -> None:
    isolated_storage.write_root_json(
        "state/virtual_portfolio.json", _sample_v2_desk_virtual_portfolio()
    )
    token = _login_for_tier(client, "trader@sirix.quant")
    headers = {"Authorization": f"Bearer {token}"}

    # Default lens=all excludes EPOCH_RESET_LIQUIDATION and merges sniper + balanced sorted DESC
    resp = client.get("/api/v1/audit-log?lens=all", headers=headers)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["lens_id"] == "all"
    assert data["total_count"] == 2
    assert [it["ticker"] for it in data["items"]] == ["PGNY", "KRSA"]
    assert [it["lens_id"] for it in data["items"]] == ["sniper", "balanced"]
    assert data["items"][0]["realized_pnl_pct"] == 5.0
    assert data["items"][1]["realized_pnl_pct"] == -10.0

    # Explicit include_epoch_resets=true reveals administrative SHV liquidation
    resp_all = client.get(
        "/api/v1/audit-log?lens=all&include_epoch_resets=true", headers=headers
    )
    assert resp_all.status_code == 200
    assert resp_all.json()["total_count"] == 3


def test_search_and_deep_dive_return_three_lens_decisions_and_consensus(
    client: TestClient,
    isolated_storage: StateStorageAdapter,
) -> None:
    isolated_storage.write_root_json(
        "state/virtual_portfolio.json", _sample_v2_desk_virtual_portfolio()
    )
    token = _login_for_tier(client, "trader@sirix.quant")
    headers = {"Authorization": f"Bearer {token}"}

    # Searching CSCO returns simultaneous 3-lens decisions (sniper HELD, balanced HELD, trend_rider REJECT)
    sr_csco = client.get("/api/v1/search/CSCO?lens=balanced", headers=headers)
    assert sr_csco.status_code == 200, sr_csco.text
    csco_data = sr_csco.json()
    assert csco_data["status"] == "HELD"
    assert csco_data["lens_decisions"]["sniper"]["status"] == "HELD"
    assert csco_data["lens_decisions"]["balanced"]["status"] == "HELD"
    assert csco_data["lens_decisions"]["trend_rider"]["status"] == "REJECT"

    # Searching GKOS (held only in trend_rider) still resolves cleanly even when lens=balanced
    sr_gkos = client.get("/api/v1/search/GKOS?lens=balanced", headers=headers)
    assert sr_gkos.status_code == 200, sr_gkos.text
    gkos_data = sr_gkos.json()
    assert gkos_data["lens_decisions"]["trend_rider"]["status"] == "HELD"
    assert gkos_data["lens_decisions"]["sniper"]["status"] == "REJECT"

    # Position deep dive for CSCO in sniper includes weight_pct, % barriers, and consensus_lenses
    dd = client.get("/api/v1/positions/CSCO?lens=sniper", headers=headers)
    assert dd.status_code == 200, dd.text
    dd_data = dd.json()
    assert dd_data["weight_pct"] == 20.0
    assert dd_data["stop_distance_pct"] == -4.5
    assert dd_data["tp_distance_pct"] == 10.5
    assert dd_data["consensus_lenses"] == ["balanced"]


def test_staging_gcs_prefix_strict_isolation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    Verifies that SIRIX_GCS_PREFIX='staging' isolates root state and user files
    strictly under the staging namespace and never reads or mutates unprefixed
    production state.
    """
    monkeypatch.delenv("SIRIX_GCS_BUCKET", raising=False)
    monkeypatch.delenv("GCS_BUCKET_NAME", raising=False)
    monkeypatch.delenv("SIRIX_GCS_PREFIX", raising=False)

    prod_adapter = StateStorageAdapter(gcs_bucket_name=None, local_data_dir=tmp_path)
    prod_adapter.write_root_json("state/virtual_portfolio.json", {"epoch_id": "PROD_ONLY"})
    prod_adapter.write_user_json(PRIMARY_SIRIX_USER_ID, "preferences.json", {"env": "prod"})

    staging_adapter = StateStorageAdapter(
        gcs_bucket_name=None,
        local_data_dir=tmp_path,
        gcs_prefix="staging",
    )
    assert staging_adapter.gcs_prefix == "staging"
    assert staging_adapter._prefix_key("state/virtual_portfolio.json") == "staging/state/virtual_portfolio.json"
    assert staging_adapter._object_key(PRIMARY_SIRIX_USER_ID, "preferences.json") == (
        f"staging/users/{PRIMARY_SIRIX_USER_ID}/preferences.json"
    )

    # Staging must NOT fall back to production files when staging files do not exist yet
    assert staging_adapter.read_root_json("state/virtual_portfolio.json") is None
    assert staging_adapter.read_user_json(PRIMARY_SIRIX_USER_ID, "preferences.json") is None

    # Writing to staging must NOT alter production state
    staging_adapter.write_root_json("state/virtual_portfolio.json", {"epoch_id": "ALPHA_6Y"})
    assert staging_adapter.read_root_json("state/virtual_portfolio.json") == {"epoch_id": "ALPHA_6Y"}
    assert prod_adapter.read_root_json("state/virtual_portfolio.json") == {"epoch_id": "PROD_ONLY"}

    # Invalid path traversal prefix must fail loud
    with pytest.raises(ValueError, match="Invalid SIRIX_GCS_PREFIX"):
        StateStorageAdapter(gcs_bucket_name=None, local_data_dir=tmp_path, gcs_prefix="../prod")


def test_publish_directory_to_staging_helper_and_safety_interlock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json
    from scripts.publish_to_staging_gcs import publish_directory_to_staging

    monkeypatch.delenv("SIRIX_GCS_BUCKET", raising=False)
    monkeypatch.delenv("GCS_BUCKET_NAME", raising=False)

    exp_dir = tmp_path / "exp_artifact"
    (exp_dir / "state").mkdir(parents=True)
    (exp_dir / "state" / "virtual_portfolio.json").write_text(
        json.dumps(_sample_v2_desk_virtual_portfolio()), encoding="utf-8"
    )
    (exp_dir / "state" / "equity_history.json").write_text(
        json.dumps(
            {
                "points": [
                    {
                        "date": "2021-01-04",
                        "sniper_nav": 100000.0,
                        "balanced_nav": 100000.0,
                        "trend_rider_nav": 100000.0,
                        "benchmark_iwm_norm": 100.0,
                    },
                    {
                        "date": "2026-12-14",
                        "sniper_nav": 145000.0,
                        "balanced_nav": 182000.0,
                        "trend_rider_nav": 210000.0,
                        "benchmark_iwm_norm": 124.5,
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    out_data_dir = tmp_path / "out_data"

    # Empty prefix MUST be refused to protect Production root
    with pytest.raises(ValueError, match="non-empty staging prefix"):
        publish_directory_to_staging(
            source_dir=exp_dir,
            bucket_name=None,
            gcs_prefix="",
            local_data_dir=out_data_dir,
        )

    summary = publish_directory_to_staging(
        source_dir=exp_dir,
        bucket_name=None,
        gcs_prefix="staging",
        local_data_dir=out_data_dir,
    )
    assert summary["gcs_prefix"] == "staging"
    assert summary["date_range"] == "2021-01-04 -> 2026-12-14"
    assert summary["bars_count"] == 2
    assert "staging/state/virtual_portfolio.json" in summary["uploaded_keys"]
    assert "staging/state/equity_history.json" in summary["uploaded_keys"]
    # Verify files landed ONLY under out_data/staging/state and NOT out_data/state
    assert (out_data_dir / "staging" / "state" / "virtual_portfolio.json").is_file()
    assert not (out_data_dir / "state" / "virtual_portfolio.json").exists()


def test_rocket_lens_exposed_in_desk_portfolio_and_rocket_endpoint(
    client: TestClient,
    isolated_storage: StateStorageAdapter,
) -> None:
    token = _login_for_tier(client, "trader@sirix.quant")
    headers = {"Authorization": f"Bearer {token}"}

    vp = _sample_v2_desk_virtual_portfolio()
    vp["rocket"] = {
        "lens_id": "rocket",
        "params_version": "rocket_v3",
        "satellite_weight": 0.15,
        "as_of_date": "2026-12-14",
        "equity": 190558.27,
        "cash": 142100.50,
        "exposure_state": "FULL",
        "max_slots": 4,
        "risk_scalar": 1.75,
        "open_positions": {
            "NVDA": {
                "ticker": "NVDA",
                "entry_date": "2026-12-08",
                "entry_price": 140.0,
                "remaining_shares": 150,
                "active_stop_price": 140.0,
                "bars_held": 5,
                "leg1_taken": True,
            }
        },
        "open_positions_count": 1,
        "closed_trades_count": 134,
    }
    isolated_storage.write_root_json("state/virtual_portfolio.json", vp)

    desk_resp = client.get("/api/v1/desk", headers=headers)
    assert desk_resp.status_code == 200
    desk_rocket = desk_resp.json()["rocket"]
    assert desk_rocket is not None
    assert desk_rocket["equity"] == 190558.27
    assert desk_rocket["cash"] == 142100.50
    assert desk_rocket["exposure_state"] == "FULL"
    assert desk_rocket["open_positions_count"] == 1
    assert "NVDA" in desk_rocket["open_positions"]
    assert desk_rocket["satellite_weight"] == 0.15
    assert desk_rocket["params_version"] == "rocket_v3"
    assert desk_rocket["as_of_date"] == "2026-12-14"

    port_resp = client.get("/api/v1/portfolio", headers=headers)
    assert port_resp.status_code == 200
    assert port_resp.json()["rocket"]["params_version"] == "rocket_v3"

    rocket_resp = client.get("/api/v1/rocket", headers=headers)
    assert rocket_resp.status_code == 200
    assert rocket_resp.json()["exposure_state"] == "FULL"


def test_rocket_lens_gracefully_null_on_legacy_state(
    client: TestClient,
    isolated_storage: StateStorageAdapter,
) -> None:
    token = _login_for_tier(client, "trader@sirix.quant")
    headers = {"Authorization": f"Bearer {token}"}

    vp = _sample_v2_desk_virtual_portfolio()
    assert "rocket" not in vp
    isolated_storage.write_root_json("state/virtual_portfolio.json", vp)

    desk_resp = client.get("/api/v1/desk", headers=headers)
    assert desk_resp.status_code == 200
    assert desk_resp.json()["rocket"] is None

    rocket_resp = client.get("/api/v1/rocket", headers=headers)
    assert rocket_resp.status_code == 200
    assert rocket_resp.json() is None


def test_rebalance_periodic_mode_net_cash_change_is_zero(
    client: TestClient,
    isolated_storage: StateStorageAdapter,
) -> None:
    token = _login_for_tier(client, "trader@sirix.quant")
    headers = {"Authorization": f"Bearer {token}"}

    vp = _sample_v2_desk_virtual_portfolio()
    for ledger in vp["tenant_portfolios"].values():
        if ledger.get("lens_id") == "balanced":
            ledger["total_equity"] = 60_000.0
        elif ledger.get("lens_id") == "trend_rider":
            ledger["total_equity"] = 30_000.0
    vp["rocket"] = {
        "equity": 10_000.0,
        "cash": 10_000.0,
        "exposure_state": "PILOT",
        "open_positions": {},
        "open_positions_count": 0,
        "satellite_weight": 0.15,
        "params_version": "rocket_v3",
    }
    isolated_storage.write_root_json("state/virtual_portfolio.json", vp)

    resp = client.post(
        "/api/v1/rebalance",
        headers=headers,
        json={"mode": "periodic"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["mode"] == "periodic"
    assert body["total_equity"] == 100_000.0
    assert body["new_total"] == 100_000.0
    assert body["deposit_amount"] == 0.0

    sleeves = {s["sleeve"]: s for s in body["sleeves"]}
    assert round(sum(s["amount"] for s in body["sleeves"]), 2) == 0.0
    assert sleeves["balanced"]["action"] == "SELL"
    assert sleeves["balanced"]["amount"] == -15_000.0
    assert sleeves["balanced"]["drift_alert"] is True
    assert sleeves["trend_rider"]["action"] == "BUY"
    assert sleeves["trend_rider"]["amount"] == 10_000.0
    assert sleeves["trend_rider"]["drift_alert"] is True
    assert sleeves["rocket"]["action"] == "BUY"
    assert sleeves["rocket"]["amount"] == 5_000.0
    assert sleeves["rocket"]["drift_alert"] is True


def test_rebalance_deposit_mode_zero_sells_and_underweight_only(
    client: TestClient,
    isolated_storage: StateStorageAdapter,
) -> None:
    token = _login_for_tier(client, "trader@sirix.quant")
    headers = {"Authorization": f"Bearer {token}"}

    vp = _sample_v2_desk_virtual_portfolio()
    for ledger in vp["tenant_portfolios"].values():
        if ledger.get("lens_id") == "balanced":
            ledger["total_equity"] = 60_000.0
        elif ledger.get("lens_id") == "trend_rider":
            ledger["total_equity"] = 30_000.0
    vp["rocket"] = {
        "equity": 10_000.0,
        "cash": 10_000.0,
        "exposure_state": "PILOT",
        "open_positions": {},
        "open_positions_count": 0,
        "satellite_weight": 0.15,
        "params_version": "rocket_v3",
    }
    isolated_storage.write_root_json("state/virtual_portfolio.json", vp)

    resp = client.post(
        "/api/v1/rebalance",
        headers=headers,
        json={"mode": "deposit", "deposit_amount": 10_000.0},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["mode"] == "deposit"
    assert body["total_equity"] == 100_000.0
    assert body["new_total"] == 110_000.0
    assert body["deposit_amount"] == 10_000.0

    sleeves = {s["sleeve"]: s for s in body["sleeves"]}
    assert all(s["action"] != "SELL" and s["amount"] >= 0.0 for s in body["sleeves"])
    assert sleeves["balanced"]["action"] == "HOLD"
    assert sleeves["balanced"]["amount"] == 0.0
    assert sleeves["trend_rider"]["action"] == "BUY"
    assert sleeves["rocket"]["action"] == "BUY"
    assert round(sum(s["amount"] for s in body["sleeves"]), 2) == 10_000.0


# =============================================================================
# F04 V2 — CALM UI & PROGRESSIVE DISCLOSURE API ALIGNMENT TESTS
# =============================================================================


def _sample_f04_v2_unified_portfolio() -> Dict[str, Any]:
    return {
        "schema_version": "2.0.0",
        "epoch_id": "EPOCH_STAGING_UNIFIED_30_35_35_LIVE",
        "regime_state": "CAUTION",
        "cash_parking_mode": "50_SPY_50_SGOV",
        "last_updated_utc": "2026-12-28T21:00:00Z",
        "tenant_portfolios": {
            "balanced": {
                "portfolio_id": "00000000-0000-4000-8000-000000000101",
                "lens_id": "balanced",
                "as_of_date": "2026-12-28",
                "initial_equity_usd": 30_000.0,
                "cash_balance": 21_000.0,
                "total_equity": 33_000.0,
                "open_positions": {
                    "CSCO": {
                        "ticker": "CSCO",
                        "index_id": "MID_CAP",
                        "entry_date": "2026-12-20",
                        "entry_price": 50.0,
                        "current_price": 60.0,
                        "shares": 200,
                        "entry_atr": 2.0,
                        "initial_stop_price": 46.0,
                        "trailing_stop_price": 54.0,
                        "take_profit_price": 68.0,
                        "bars_held": 5,
                        "max_holding_bars": 14,
                    }
                },
                "closed_trades_audit": [],
            },
            "trend_rider": {
                "portfolio_id": "00000000-0000-4000-8000-000000000203",
                "lens_id": "trend_rider",
                "as_of_date": "2026-12-28",
                "initial_equity_usd": 35_000.0,
                "cash_balance": 38_500.0,
                "total_equity": 38_500.0,
                "open_positions": {},
                "closed_trades_audit": [],
            },
        },
        "rocket": {
            "equity": 42_000.0,
            "cash": 27_000.0,
            "initial_equity_usd": 35_000.0,
            "exposure_state": "FULL",
            "as_of_date": "2026-12-28",
            "satellite_weight": 0.35,
            "params_version": "rocket_v3",
            "open_positions": {
                "NVDA": {
                    "ticker": "NVDA",
                    "entry_date": "2026-12-22",
                    "entry_price": 120.0,
                    "current_price": 150.0,
                    "shares": 100,
                    "trailing_stop_price": 144.75,
                    "bars_held": 3,
                }
            },
            "open_positions_count": 1,
        },
    }


def test_f04_v2_portfolio_summary_sleeves_denominators_and_default_lens(
    client: TestClient,
    isolated_storage: StateStorageAdapter,
) -> None:
    isolated_storage.write_root_json(
        "state/virtual_portfolio.json", _sample_f04_v2_unified_portfolio()
    )
    token = _login_for_tier(client, "trader@sirix.quant")
    headers = {"Authorization": f"Bearer {token}"}

    # Omitting ?lens= defaults strictly to "balanced" with $30k sleeve denominator
    bal_resp = client.get("/api/portfolio/summary", headers=headers)
    assert bal_resp.status_code == 200, bal_resp.text
    bal = bal_resp.json()
    assert bal["active_lens"]["lens_id"] == "balanced"
    assert bal["active_lens"]["initial_equity_usd"] == 30_000.0
    assert bal["active_lens"]["target_weight_pct"] == 30.0
    assert bal["initial_equity_usd"] == 30_000.0
    assert bal["total_equity_usd"] == 33_000.0
    assert bal["cumulative_return_pct"] == 10.0  # (33k - 30k) / 30k, NOT / 100k
    assert bal["regime_state"] == "CAUTION"
    assert bal["cash_parking_mode"] == "50_SPY_50_SGOV"
    assert bal["epoch_id"] == "EPOCH_STAGING_UNIFIED_30_35_35_LIVE"
    assert bal["lens_status"] == "ACTIVE"
    assert bal["open_positions_count"] == 1
    pos = bal["positions"][0]
    assert pos["ticker"] == "CSCO"
    assert pos["lens_id"] == "balanced"
    assert pos["weight_pct"] == round((12_000.0 / 33_000.0) * 100.0, 2)
    assert pos["stop_distance_pct"] == 10.0  # (60 - 54) / 60

    # TrendRider uses $35k sleeve denominator
    tr_resp = client.get("/api/portfolio/summary?lens=trend_rider", headers=headers)
    assert tr_resp.status_code == 200, tr_resp.text
    tr = tr_resp.json()
    assert tr["active_lens"]["lens_id"] == "trend_rider"
    assert tr["initial_equity_usd"] == 35_000.0
    assert tr["cumulative_return_pct"] == 10.0  # (38.5k - 35k) / 35k
    assert tr["open_positions_count"] == 0
    assert tr["positions"] == []

    # Rocket V3 hydrates from top-level rocket state with $35k denominator
    rk_resp = client.get("/api/portfolio/summary?lens=rocket", headers=headers)
    assert rk_resp.status_code == 200, rk_resp.text
    rk = rk_resp.json()
    assert rk["active_lens"]["lens_id"] == "rocket"
    assert rk["active_lens"]["stop_rule_label"] == "+3.5% Stop"
    assert rk["active_lens"]["max_holding_days"] is None
    assert rk["initial_equity_usd"] == 35_000.0
    assert rk["cumulative_return_pct"] == 20.0  # (42k - 35k) / 35k
    assert rk["open_positions_count"] == 1
    assert rk["positions"][0]["ticker"] == "NVDA"
    assert rk["positions"][0]["stop_distance_pct"] == 3.5

    # Strictly read-only Zero-Override mandate
    assert client.post("/api/portfolio/summary", headers=headers).status_code == 405


def test_f04_v2_parliament_comparison_cards_and_aligned_series(
    client: TestClient,
    isolated_storage: StateStorageAdapter,
) -> None:
    isolated_storage.write_root_json(
        "state/virtual_portfolio.json", _sample_f04_v2_unified_portfolio()
    )
    isolated_storage.write_root_json(
        "state/equity_history.json",
        [
            {
                "date": "2026-12-26",
                "portfolio_nav": 100_000.0,
                "balanced_nav": 30_000.0,
                "trend_rider_nav": 35_000.0,
                "rocket_nav": 35_000.0,
                "spy_norm": 100.0,
            },
            {
                "date": "2026-12-27",
                "portfolio_nav": 106_000.0,
                "balanced_nav": 31_500.0,
                "trend_rider_nav": 36_500.0,
                "rocket_nav": 38_000.0,
                "spy_norm": 101.2,
            },
        ],
    )
    token = _login_for_tier(client, "trader@sirix.quant")
    headers = {"Authorization": f"Bearer {token}"}

    resp = client.get("/api/parliament/comparison", headers=headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["regime_state"] == "CAUTION"
    assert [c["lens_id"] for c in body["lenses"]] == ["balanced", "trend_rider", "rocket"]

    by_id = {c["lens_id"]: c for c in body["lenses"]}
    assert by_id["balanced"]["initial_equity_usd"] == 30_000.0
    assert by_id["balanced"]["cumulative_return_pct"] == 10.0
    assert by_id["balanced"]["open_positions_count"] == 1
    assert by_id["balanced"]["volatility_label"] == "Low-Moderate Vol"
    assert by_id["balanced"]["sparkline_series"] == [30_000.0, 31_500.0, 33_000.0]

    assert by_id["trend_rider"]["initial_equity_usd"] == 35_000.0
    assert by_id["trend_rider"]["cumulative_return_pct"] == 10.0
    assert by_id["trend_rider"]["open_positions_count"] == 0
    assert len(by_id["trend_rider"]["sparkline_series"]) == 3

    assert by_id["rocket"]["initial_equity_usd"] == 35_000.0
    assert by_id["rocket"]["cumulative_return_pct"] == 20.0
    assert by_id["rocket"]["open_positions_count"] == 1
    assert by_id["rocket"]["volatility_label"] == "High Growth Vol"
    assert by_id["rocket"]["sparkline_series"] == [35_000.0, 38_000.0, 42_000.0]

    series = body["aligned_equity_series"]
    assert len(series) == 3
    for pt in series:
        for key in (
            "date",
            "portfolio_nav",
            "balanced_nav",
            "trend_rider_nav",
            "rocket_nav",
            "spy_norm",
        ):
            assert key in pt
    assert series[-1]["portfolio_nav"] == 113_500.0

    # Strictly read-only Zero-Override mandate
    assert client.post("/api/parliament/comparison", headers=headers).status_code == 405


def test_f04_v2_legacy_flat_fallback_without_500(
    client: TestClient,
    isolated_storage: StateStorageAdapter,
) -> None:
    isolated_storage.write_root_json(
        "state/virtual_portfolio.json",
        {
            "as_of_date": "2026-12-28",
            "cash_balance": 31_500.0,
            "total_equity": 31_500.0,
            "open_positions": {},
            "closed_trades_audit": [],
        },
    )
    token = _login_for_tier(client, "trader@sirix.quant")
    headers = {"Authorization": f"Bearer {token}"}

    # Summary: balanced hydrates from root, missing sleeves return AWAITING_NEXT_EOD (no 500)
    bal = client.get("/api/portfolio/summary", headers=headers)
    assert bal.status_code == 200
    assert bal.json()["lens_status"] == "ACTIVE"
    assert bal.json()["total_equity_usd"] == 31_500.0

    for missing in ("trend_rider", "rocket", "sniper"):
        res = client.get(f"/api/portfolio/summary?lens={missing}", headers=headers)
        assert res.status_code == 200
        assert res.json()["lens_status"] == "AWAITING_NEXT_EOD"
        assert res.json()["open_positions_count"] == 0

    # Parliament comparison: balanced ACTIVE, trend_rider & rocket AWAITING_NEXT_EOD
    comp = client.get("/api/parliament/comparison", headers=headers)
    assert comp.status_code == 200
    comp_body = comp.json()
    assert comp_body["is_legacy_fallback"] is True
    by_id = {c["lens_id"]: c for c in comp_body["lenses"]}
    assert by_id["balanced"]["status"] == "ACTIVE"
    assert by_id["trend_rider"]["status"] == "AWAITING_NEXT_EOD"
    assert by_id["rocket"]["status"] == "AWAITING_NEXT_EOD"







