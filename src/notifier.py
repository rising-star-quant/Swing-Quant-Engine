from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
import html
import logging
import time
from typing import Any, Dict, List, Optional, Union

import httpx

try:
    from src.config import EngineSettings, SystemSettings, get_settings
    from src.schemas import (
        ClosedTradeAuditSchema,
        ExitReason,
        MetaLabeledSignalSchema,
        TripleBarrierPositionSchema,
        VirtualPortfolioLedgerSchema,
    )
except ImportError:
    from config import EngineSettings, SystemSettings, get_settings  # type: ignore[no-redef]
    from schemas import (  # type: ignore[no-redef]
        ClosedTradeAuditSchema,
        ExitReason,
        MetaLabeledSignalSchema,
        TripleBarrierPositionSchema,
        VirtualPortfolioLedgerSchema,
    )

logger = logging.getLogger("SwingQuantEngine.Notifier")


def _unwrap_secret(secret_val: Any) -> str:
    if secret_val is None:
        return ""
    if hasattr(secret_val, "get_secret_value"):
        return str(secret_val.get_secret_value()).strip()
    return str(secret_val).strip()


@dataclass(frozen=True)
class TenantDailyReportPayload:
    """
    Immutable telemetry payload encapsulating a single tenant's EOD portfolio state,
    newly allocated positions, closed Triple-Barrier trades, and approved/vetoed signals.
    """

    as_of_date: date
    ledger: VirtualPortfolioLedgerSchema
    opened_positions: List[TripleBarrierPositionSchema] = field(default_factory=list)
    closed_trades: List[ClosedTradeAuditSchema] = field(default_factory=list)
    approved_signals: List[MetaLabeledSignalSchema] = field(default_factory=list)
    vetoed_signals: List[MetaLabeledSignalSchema] = field(default_factory=list)
    dry_run: bool = False
    evaluated_count: int = 0
    passed_tests_count: int = 0
    final_stage_count: Optional[int] = None
    active_data_provider: str = "alpaca"
    alpaca_data_feed: str = "iex"


class TelegramHTMLFormatter:
    """
    Pure HTML formatter and line-aware message chunker for Telegram Bot API
    (`parse_mode="HTML"`), guaranteeing safe entity escaping and <= 4,000-char payloads.
    """

    MAX_MESSAGE_LENGTH = 4000

    @staticmethod
    def format_exit_reason_badge(reason: ExitReason) -> str:
        if reason == ExitReason.UPPER_BARRIER_TP:
            return "✅ <b>TAKE-PROFIT BARRIER</b>"
        if reason == ExitReason.LOWER_BARRIER_SL:
            return "🛑 <b>TRAILING STOP BARRIER</b>"
        if reason == ExitReason.VERTICAL_BARRIER_TIME:
            return "⏱️ <b>14-DAY TIME BARRIER</b>"
        if reason == ExitReason.EPOCH_RESET_LIQUIDATION:
            return "🔄 <b>EPOCH RESET LIQUIDATION</b>"
        return "⚠️ <b>CIRCUIT BREAKER EXIT</b>"

    @staticmethod
    def format_data_provider_badge(
        active_data_provider: str = "alpaca",
        alpaca_data_feed: str = "iex",
    ) -> str:
        """
        Formats the active market data provider badge per Step E.1:
        - `ALPACA (IEX)` or `ALPACA (SIP)` when Alpaca v2 primary feed is active.
        - `YFINANCE (FALLBACK)` when yfinance fallback is used.
        """
        provider_norm = (active_data_provider or "").strip().lower()
        feed_norm = (alpaca_data_feed or "iex").strip().upper() or "IEX"
        if provider_norm == "alpaca":
            return f"ALPACA ({feed_norm})"
        return "YFINANCE (FALLBACK)"

    @classmethod
    def format_tenant_report(cls, payload: TenantDailyReportPayload) -> List[str]:
        """
        Formats a `TenantDailyReportPayload` into one or more line-broken HTML chunks.
        """
        full_html = cls.format_daily_portfolio_report_html(
            portfolio=payload.ledger,
            opened_positions=payload.opened_positions,
            closed_trades=payload.closed_trades,
            approved_signals=payload.approved_signals,
            as_of_date=payload.as_of_date,
            dry_run=payload.dry_run,
            evaluated_count=payload.evaluated_count,
            passed_tests_count=payload.passed_tests_count,
            final_stage_count=payload.final_stage_count,
            active_data_provider=payload.active_data_provider,
            alpaca_data_feed=payload.alpaca_data_feed,
        )
        return cls.chunk_html_message(full_html, max_length=cls.MAX_MESSAGE_LENGTH)

    @classmethod
    def format_daily_portfolio_report_html(
        cls,
        portfolio: VirtualPortfolioLedgerSchema,
        opened_positions: List[TripleBarrierPositionSchema],
        closed_trades: List[ClosedTradeAuditSchema],
        approved_signals: List[MetaLabeledSignalSchema],
        as_of_date: date,
        dry_run: bool = False,
        evaluated_count: int = 0,
        passed_tests_count: int = 0,
        final_stage_count: Optional[int] = None,
        active_data_provider: str = "alpaca",
        alpaca_data_feed: str = "iex",
    ) -> str:
        mode_badge = "🧪 SANDBOX DRY-RUN" if dry_run else "⚡ EOD PRODUCTION LEDGER"
        safe_name = html.escape(portfolio.portfolio_name)
        heat_pct = portfolio.current_portfolio_heat_pct * 100.0
        max_heat_pct = portfolio.max_portfolio_heat_pct * 100.0
        safe_evaluated = max(0, int(evaluated_count))
        safe_passed = max(0, int(passed_tests_count))
        safe_final = (
            max(0, int(final_stage_count))
            if final_stage_count is not None
            else len({s.primary_signal.ticker for s in approved_signals})
        )
        provider_label = cls.format_data_provider_badge(
            active_data_provider=active_data_provider,
            alpaca_data_feed=alpaca_data_feed,
        )

        lines: List[str] = [
            f"🏛️ <b>SWING QUANT ENGINE | {mode_badge}</b>",
            f"<b>Portfolio:</b> {safe_name} (<code>{str(portfolio.portfolio_id)[:8]}</code>)",
            f"<b>Tenant User:</b> <code>{str(portfolio.user_id)[:8]}</code>",
            f"<b>Market Date:</b> <code>{as_of_date.isoformat()}</code> | <b>Data Feed:</b> <code>{html.escape(provider_label)}</code>",
            "━━━━━━━━━━━━━━━━━━",
            "📊 <b>EXECUTIVE PORTFOLIO TELEMETRY</b>",
            f"• <b>Total Equity:</b> <code>${portfolio.total_equity:,.2f}</code>",
            f"• <b>Cash Balance:</b> <code>${portfolio.cash_balance:,.2f}</code>",
            f"• <b>Active Capacity:</b> <code>{len(portfolio.open_positions)} / {portfolio.max_concurrent_positions} Slots</code>",
            f"• <b>Portfolio Heat:</b> <code>{heat_pct:.2f}% / {max_heat_pct:.2f}% Max</code>",
            "━━━━━━━━━━━━━━━━━━",
            "🔍 <b>PIPELINE SCAN FUNNEL</b>",
            f"• <b>Tickers Evaluated:</b> <code>{safe_evaluated:,}</code>",
            f"• <b>Passed Screening Gates:</b> <code>{safe_passed:,}</code>",
            f"• <b>Reached Final Stage (Approved):</b> <code>{safe_final:,}</code>",
            "━━━━━━━━━━━━━━━━━━",
        ]

        lines.append(f"🎯 <b>TRIPLE-BARRIER EXITS ({len(closed_trades)})</b>")
        if not closed_trades:
            lines.append("<i>No barrier exits triggered during today's session.</i>")
        else:
            for trade in closed_trades:
                badge = cls.format_exit_reason_badge(trade.exit_reason)
                pnl_sign = "+" if trade.realized_pnl_dollars >= 0 else ""
                r_sign = "+" if trade.realized_r_multiple >= 0 else ""
                lines.append(
                    f"• <b>{html.escape(trade.ticker)}</b> [{html.escape(trade.index_id)}] — {badge}\n"
                    f"  Exit: <code>${trade.exit_price:,.2f}</code> (Entry: <code>${trade.entry_price:,.2f}</code> | Held: <code>{trade.bars_held}d</code>)\n"
                    f"  Realized: <code>{pnl_sign}${trade.realized_pnl_dollars:,.2f}</code> (<b>{r_sign}{trade.realized_r_multiple:.2f}R</b>)"
                )
        lines.append("━━━━━━━━━━━━━━━━━━")

        lines.append(f"🚀 <b>NEW META-LABELED ENTRIES ({len(opened_positions)})</b>")
        if not opened_positions:
            lines.append("<i>No new positions allocated (filtered by Meta-Labeling or Heat Gate).</i>")
        else:
            sig_lookup: Dict[str, MetaLabeledSignalSchema] = {
                s.primary_signal.ticker: s for s in approved_signals
            }
            for pos in opened_positions:
                meta_info = sig_lookup.get(pos.ticker)
                score_str = (
                    f"Score: {meta_info.primary_signal.primary_score:.1f} | "
                    f"φ: {meta_info.meta_conviction_scalar:.2f}x | "
                    f"EV: +{meta_info.historical_ev_r_multiple:.2f}R"
                    if meta_info
                    else "Meta-Validated"
                )
                notional = pos.shares * pos.entry_price
                lines.append(
                    f"• <b>{html.escape(pos.ticker)}</b> [{html.escape(pos.index_id)}] — <code>{pos.shares} sh</code> @ <code>${pos.entry_price:,.2f}</code> (<code>${notional:,.0f}</code>)\n"
                    f"  <i>{score_str}</i>\n"
                    f"  Cage: SL <code>${pos.initial_stop_price:,.2f}</code> | TP <code>${pos.take_profit_price:,.2f}</code> | Max <code>{pos.max_holding_bars}d</code>"
                )
        lines.append("━━━━━━━━━━━━━━━━━━")

        lines.append(f"🛡️ <b>ACTIVE TRIPLE-BARRIER BOOK ({len(portfolio.open_positions)})</b>")
        if not portfolio.open_positions:
            lines.append("<i>Portfolio is currently 100% in cash.</i>")
        else:
            for ticker, pos in sorted(portfolio.open_positions.items()):
                locked_profit_flag = (
                    "🔒 <i>(Risk-Free / Stop >= Entry)</i>"
                    if pos.trailing_stop_price >= pos.entry_price
                    else f"Open Risk: <code>${pos.open_dollar_risk:,.0f}</code>"
                )
                lines.append(
                    f"• <b>{html.escape(ticker)}</b> (<code>{pos.bars_held}/{pos.max_holding_bars}d</code>) — "
                    f"Entry: <code>${pos.entry_price:,.2f}</code> | "
                    f"Ratchet SL: <code>${pos.trailing_stop_price:,.2f}</code> | "
                    f"TP: <code>${pos.take_profit_price:,.2f}</code> | {locked_profit_flag}"
                )

        return "\n".join(lines)

    @staticmethod
    def format_critical_alert(
        error_message: str,
        stage: str = "QuantPipelineOrchestrator",
        as_of_date: Optional[date] = None,
    ) -> str:
        dt_str = as_of_date.isoformat() if as_of_date else "N/A"
        safe_stage = html.escape(stage)
        safe_err = html.escape(error_message[:1200])
        return (
            f"🚨 <b>CRITICAL: SWING QUANT ENGINE CIRCUIT BREAKER</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"<b>Date:</b> <code>{dt_str}</code>\n"
            f"<b>Failed Stage:</b> <code>{safe_stage}</code>\n"
            f"<b>Error Detail:</b>\n<pre>{safe_err}</pre>\n"
            f"<i>Zero-Override Protection: Portfolio state was left untouched.</i>"
        )

    @classmethod
    def format_epoch_reset_summary(
        cls,
        closed_epoch_id: int,
        closed_epoch_alias: str,
        closing_equity_before_reset: float,
        closed_epoch_return_pct: float,
        new_epoch_id: int,
        new_epoch_alias: str,
        starting_equity: float,
        cumulative_algo_return_pct: float,
        liquidated_trades: List[ClosedTradeAuditSchema],
        state_revision_id: str,
        reset_timestamp_utc: str,
        triggered_by: str = "GITHUB_ACTIONS_MANUAL",
    ) -> str:
        """
        Formats the structured E.1 Section 3.2(6) Telegram Epoch Reset Summary Card.
        """
        ret_sign = "+" if closed_epoch_return_pct >= 0 else ""
        twr_sign = "+" if cumulative_algo_return_pct >= 0 else ""
        lines: List[str] = [
            "🔄 <b>SIRIX PORTFOLIO EPOCH RESET COMPLETED</b>",
            "━━━━━━━━━━━━━━━━━━",
            f"📦 <b>Closed Epoch:</b> <code>#{closed_epoch_id}</code> — {html.escape(closed_epoch_alias)}",
            f"• <b>Closing Equity:</b> <code>${closing_equity_before_reset:,.2f}</code>",
            f"• <b>Epoch Final Return:</b> <code>{ret_sign}{closed_epoch_return_pct:.2f}%</code>",
            f"• <b>Positions Liquidated:</b> <code>{len(liquidated_trades)}</code>",
            "━━━━━━━━━━━━━━━━━━",
            f"🚀 <b>New Active Epoch:</b> <code>#{new_epoch_id}</code> — {html.escape(new_epoch_alias)}",
            f"• <b>Starting Capital:</b> <code>${starting_equity:,.2f}</code> (100% Cash)",
            "• <b>Portfolio Heat:</b> <code>0.00%</code>",
            "• <b>Kill-Switch Status:</b> <code>ARMED_READY</code>",
            f"• <b>Continuous Algo TWR:</b> <code>{twr_sign}{cumulative_algo_return_pct:.2f}%</code> (Unbroken)",
            f"• <b>State Revision:</b> <code>{html.escape(state_revision_id)}</code>",
            f"• <b>Triggered By:</b> <code>{html.escape(triggered_by)}</code>",
            f"• <b>Timestamp (UTC):</b> <code>{html.escape(reset_timestamp_utc)}</code>",
        ]

        if liquidated_trades:
            lines.append("━━━━━━━━━━━━━━━━━━")
            lines.append("🧾 <b>FORCE-LIQUIDATED POSITIONS (EPOCH_RESET_LIQUIDATION)</b>")
            for trade in liquidated_trades:
                pnl_sign = "+" if trade.realized_pnl_dollars >= 0 else ""
                lines.append(
                    f"• <b>{html.escape(trade.ticker)}</b> [{html.escape(trade.index_id)}] — "
                    f"<code>{trade.shares} sh</code> @ <code>${trade.exit_price:,.2f}</code> "
                    f"(<code>{pnl_sign}${trade.realized_pnl_dollars:,.2f}</code>)"
                )

        lines.append("━━━━━━━━━━━━━━━━━━")
        lines.append("<i>4-Layer Cache Invalidation propagated across GCS, Cloud Run, SW &amp; PWA.</i>")
        return "\n".join(lines)

    @staticmethod
    def chunk_html_message(html_text: str, max_length: int = 4000) -> List[str]:
        if len(html_text) <= max_length:
            return [html_text]

        chunks: List[str] = []
        current_lines: List[str] = []
        current_len = 0

        for line in html_text.split("\n"):
            line_len = len(line) + 1
            if current_len + line_len > max_length and current_lines:
                chunks.append("\n".join(current_lines))
                current_lines = [line]
                current_len = line_len
            else:
                current_lines.append(line)
                current_len += line_len

        if current_lines:
            chunks.append("\n".join(current_lines))

        return chunks


class TelegramNotifier:
    """
    Resilient, multi-tenant HTML telemetry dispatcher for the Telegram Bot API
    built on httpx. Enforces HTML entity escaping, line-aware 4,096-character
    smart chunking, HTTP 429 exponential backoff, and multi-tenant chat routing.
    """

    TELEGRAM_API_BASE = "https://api.telegram.org"
    MAX_MESSAGE_LENGTH = 4000

    def __init__(
        self,
        settings: Optional[Union[SystemSettings, EngineSettings]] = None,
        max_retries: int = 3,
        base_backoff_sec: float = 2.0,
        request_timeout_sec: float = 10.0,
    ) -> None:
        self.settings: Union[SystemSettings, EngineSettings] = settings or get_settings()
        self.max_retries = max_retries
        self.base_backoff_sec = base_backoff_sec
        self.request_timeout_sec = request_timeout_sec
        self.formatter = TelegramHTMLFormatter()
        self._dispatched_idempotency_keys: set[str] = set()

    @property
    def is_configured(self) -> bool:
        token = _unwrap_secret(getattr(self.settings, "telegram_bot_token", None))
        chat_id = _unwrap_secret(getattr(self.settings, "telegram_chat_id", None))
        return bool(token and chat_id)

    @property
    def _configured_alpaca_feed(self) -> str:
        return str(getattr(self.settings, "alpaca_data_feed", "iex") or "iex").strip().lower()

    def format_daily_portfolio_report_html(
        self,
        portfolio: VirtualPortfolioLedgerSchema,
        opened_positions: List[TripleBarrierPositionSchema],
        closed_trades: List[ClosedTradeAuditSchema],
        approved_signals: List[MetaLabeledSignalSchema],
        as_of_date: date,
        dry_run: bool = False,
        active_data_provider: str = "alpaca",
        evaluated_count: int = 0,
        passed_tests_count: int = 0,
        final_stage_count: Optional[int] = None,
        alpaca_data_feed: Optional[str] = None,
    ) -> str:
        """
        Formats the daily EOD executive HTML report including the active market
        data provider badge (`ALPACA (IEX)` / `ALPACA (SIP)` / `YFINANCE (FALLBACK)`).
        """
        feed_tier = alpaca_data_feed or self._configured_alpaca_feed
        return TelegramHTMLFormatter.format_daily_portfolio_report_html(
            portfolio=portfolio,
            opened_positions=opened_positions,
            closed_trades=closed_trades,
            approved_signals=approved_signals,
            as_of_date=as_of_date,
            dry_run=dry_run,
            evaluated_count=evaluated_count,
            passed_tests_count=passed_tests_count,
            final_stage_count=final_stage_count,
            active_data_provider=active_data_provider,
            alpaca_data_feed=feed_tier,
        )

    def _chunk_html_message(self, html_text: str) -> List[str]:
        return TelegramHTMLFormatter.chunk_html_message(
            html_text, max_length=self.MAX_MESSAGE_LENGTH
        )

    def dispatch_tenant_report(
        self,
        payload: TenantDailyReportPayload,
        tenant_chat_id_override: Optional[str] = None,
    ) -> bool:
        """
        Formats and dispatches a `TenantDailyReportPayload` to Telegram.
        """
        return self.dispatch_tenant_daily_report(
            portfolio=payload.ledger,
            opened_positions=payload.opened_positions,
            closed_trades=payload.closed_trades,
            approved_signals=payload.approved_signals,
            as_of_date=payload.as_of_date,
            dry_run=payload.dry_run,
            active_data_provider=payload.active_data_provider,
            tenant_chat_id_override=tenant_chat_id_override,
            evaluated_count=payload.evaluated_count,
            passed_tests_count=payload.passed_tests_count,
            final_stage_count=payload.final_stage_count,
            alpaca_data_feed=payload.alpaca_data_feed,
        )

    def dispatch_critical_alert(
        self,
        error_message: str,
        stage: str = "QuantPipelineOrchestrator",
        as_of_date: Optional[date] = None,
    ) -> bool:
        """
        Dispatches an urgent operational circuit-breaker alert to Telegram.
        """
        return self.dispatch_system_circuit_breaker_alert(
            stage=stage,
            error_summary=error_message,
            as_of_date=as_of_date,
        )

    def dispatch_tenant_daily_report(
        self,
        portfolio: VirtualPortfolioLedgerSchema,
        opened_positions: List[TripleBarrierPositionSchema],
        closed_trades: List[ClosedTradeAuditSchema],
        approved_signals: List[MetaLabeledSignalSchema],
        as_of_date: date,
        dry_run: bool = False,
        active_data_provider: str = "alpaca",
        tenant_chat_id_override: Optional[str] = None,
        evaluated_count: int = 0,
        passed_tests_count: int = 0,
        final_stage_count: Optional[int] = None,
        alpaca_data_feed: Optional[str] = None,
    ) -> bool:
        """
        Formats and dispatches the daily EOD executive report for a single isolated
        tenant portfolio. Strictly non-blocking: never raises unhandled exceptions.
        """
        try:
            if not self.is_configured and not tenant_chat_id_override:
                logger.info(
                    "Telegram credentials not configured; skipping EOD telemetry dispatch."
                )
                return False

            target_chat_id = (
                tenant_chat_id_override
                if tenant_chat_id_override
                else _unwrap_secret(getattr(self.settings, "telegram_chat_id", None))
            )

            report_html = self.format_daily_portfolio_report_html(
                portfolio=portfolio,
                opened_positions=opened_positions,
                closed_trades=closed_trades,
                approved_signals=approved_signals,
                as_of_date=as_of_date,
                dry_run=dry_run,
                active_data_provider=active_data_provider,
                evaluated_count=evaluated_count,
                passed_tests_count=passed_tests_count,
                final_stage_count=final_stage_count,
                alpaca_data_feed=alpaca_data_feed,
            )

            chunks = self._chunk_html_message(report_html)
            all_succeeded = True

            for idx, chunk in enumerate(chunks, start=1):
                header_prefix = (
                    f"<i>[Part {idx}/{len(chunks)}]</i>\n" if len(chunks) > 1 else ""
                )
                ok = self._send_html_payload(
                    chat_id=target_chat_id,
                    text=f"{header_prefix}{chunk}",
                )
                if not ok:
                    all_succeeded = False

            return all_succeeded
        except Exception as exc:
            logger.error(
                f"Non-blocking Telegram telemetry dispatch error (state preserved): {exc}"
            )
            return False

    def dispatch_system_circuit_breaker_alert(
        self,
        stage: str,
        error_summary: str,
        as_of_date: Optional[date] = None,
    ) -> bool:
        if not self.is_configured:
            return False

        target_chat_id = _unwrap_secret(getattr(self.settings, "telegram_chat_id", None))
        alert_html = TelegramHTMLFormatter.format_critical_alert(
            error_message=error_summary,
            stage=stage,
            as_of_date=as_of_date,
        )
        return self._send_html_payload(chat_id=target_chat_id, text=alert_html)

    def dispatch_epoch_reset_summary(
        self,
        closed_epoch_id: int,
        closed_epoch_alias: str,
        closing_equity_before_reset: float,
        closed_epoch_return_pct: float,
        new_epoch_id: int,
        new_epoch_alias: str,
        starting_equity: float,
        cumulative_algo_return_pct: float,
        liquidated_trades: List[ClosedTradeAuditSchema],
        state_revision_id: str,
        reset_timestamp_utc: str,
        triggered_by: str = "GITHUB_ACTIONS_MANUAL",
        idempotency_key: Optional[str] = None,
    ) -> bool:
        """
        Dispatches the E.1 Epoch Reset Summary Card via Telegram with idempotency protection.
        """
        dedup_key = idempotency_key or f"epoch_reset:{state_revision_id}"
        if dedup_key in self._dispatched_idempotency_keys:
            logger.info("Skipping duplicate Epoch Reset alert for idempotency key=%s", dedup_key)
            return True

        if not self.is_configured:
            logger.info("Telegram credentials not configured; skipping Epoch Reset Telegram card.")
            return False

        target_chat_id = _unwrap_secret(getattr(self.settings, "telegram_chat_id", None))
        card_html = TelegramHTMLFormatter.format_epoch_reset_summary(
            closed_epoch_id=closed_epoch_id,
            closed_epoch_alias=closed_epoch_alias,
            closing_equity_before_reset=closing_equity_before_reset,
            closed_epoch_return_pct=closed_epoch_return_pct,
            new_epoch_id=new_epoch_id,
            new_epoch_alias=new_epoch_alias,
            starting_equity=starting_equity,
            cumulative_algo_return_pct=cumulative_algo_return_pct,
            liquidated_trades=liquidated_trades,
            state_revision_id=state_revision_id,
            reset_timestamp_utc=reset_timestamp_utc,
            triggered_by=triggered_by,
        )
        chunks = TelegramHTMLFormatter.chunk_html_message(
            card_html, max_length=self.MAX_MESSAGE_LENGTH
        )
        all_ok = True
        for chunk in chunks:
            if not self._send_html_payload(chat_id=target_chat_id, text=chunk):
                all_ok = False
        if all_ok:
            self._dispatched_idempotency_keys.add(dedup_key)
        return all_ok

    def _send_html_payload(self, chat_id: str, text: str) -> bool:
        token = _unwrap_secret(getattr(self.settings, "telegram_bot_token", None))
        if not token or not chat_id:
            return False

        url = f"{self.TELEGRAM_API_BASE}/bot{token}/sendMessage"
        payload = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }

        with httpx.Client(timeout=self.request_timeout_sec) as client:
            for attempt in range(1, self.max_retries + 1):
                try:
                    response = client.post(url, json=payload)
                    if response.status_code == 200:
                        return True

                    if response.status_code == 429:
                        try:
                            retry_after = int(
                                response.json()
                                .get("parameters", {})
                                .get("retry_after", self.base_backoff_sec**attempt)
                            )
                        except Exception:
                            retry_after = int(self.base_backoff_sec**attempt)
                        logger.warning(
                            f"Telegram API rate limit hit (HTTP 429). Waiting {retry_after}s before retry..."
                        )
                        time.sleep(retry_after)
                        continue

                    logger.warning(
                        f"Telegram API returned HTTP {response.status_code} "
                        f"(Attempt {attempt}/{self.max_retries}): {response.text[:200]}"
                    )
                except Exception as exc:
                    logger.warning(
                        f"Telegram network transport error (Attempt {attempt}/{self.max_retries}): {exc}"
                    )

                if attempt < self.max_retries:
                    time.sleep(self.base_backoff_sec**attempt)

        logger.error("Exhausted all Telegram dispatch retries. Continuing without crashing.")
        return False


TelegramDispatchService = TelegramNotifier
NotificationHub = TelegramNotifier
