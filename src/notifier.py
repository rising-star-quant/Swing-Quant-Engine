from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timezone
import html
import logging
import time
from typing import Dict, List, Optional, Sequence, Tuple

import requests

try:
    from src.config import SystemSettings, get_settings
    from src.schemas import (
        DEFAULT_STYLE_POLICIES,
        STYLE_LENS_ORDER,
        ClosedTradeAuditSchema,
        ExitReason,
        MetaLabeledSignalSchema,
        StyleLensId,
        TripleBarrierPositionSchema,
        VirtualPortfolioLedgerSchema,
    )
except ImportError:
    from config import SystemSettings, get_settings  # type: ignore[no-redef]
    from schemas import (  # type: ignore[no-redef]
        DEFAULT_STYLE_POLICIES,
        STYLE_LENS_ORDER,
        ClosedTradeAuditSchema,
        ExitReason,
        MetaLabeledSignalSchema,
        StyleLensId,
        TripleBarrierPositionSchema,
        VirtualPortfolioLedgerSchema,
    )


# =============================================================================
# 1. DAILY REPORT PAYLOAD CONTAINER
# =============================================================================


@dataclass(frozen=True)
class TenantDailyReportPayload:
    """
    Immutable container aggregating all daily execution, portfolio mark-to-market,
    Style Parliament multi-lens summaries, and Meta-Labeling audit artifacts
    required to render a tenant's HTML report.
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
    active_data_provider: Optional[str] = None
    alpaca_data_feed: Optional[str] = None
    parliament_actions: List[
        Tuple[
            VirtualPortfolioLedgerSchema,
            List[TripleBarrierPositionSchema],
            List[ClosedTradeAuditSchema],
        ]
    ] = field(default_factory=list)
    initial_equity: float = 100_000.0


# =============================================================================
# 2. TELEGRAM HTML FORMATTER & SAFE MESSAGE CHUNKER
# =============================================================================


class TelegramHTMLFormatter:
    """
    Formats tenant daily quantitative reports into valid Telegram HTML messages.
    Enforces:
    - Strict HTML entity escaping (`&`, `<`, `>`) on all dynamic strings.
    - Style Parliament Multi-Lens Comparison Table at the top of the report when
      `parliament_actions` are provided, followed by full details for `balanced`
      and concise entry/exit summaries for `sniper` and `trend_rider`.
    - Clean rendering of uncapped Take-Profit levels (`take_profit_price is None` -> `∞ (Uncapped)`).
    - Safe message splitting below Telegram's 4,096-character limit without
      breaking across HTML tags or line boundaries.
    """

    TELEGRAM_HARD_CHAR_LIMIT: int = 4096
    SAFE_CHUNK_CHAR_LIMIT: int = 3800

    _EXIT_REASON_LABELS = {
        ExitReason.UPPER_BARRIER_TP: "🎯 Take-Profit Barrier",
        ExitReason.LOWER_BARRIER_SL: "🛡️ Stop-Loss / Chandelier Stop",
        ExitReason.VERTICAL_BARRIER_TIME: "⏱️ Vertical Time Barrier",
        ExitReason.CORPORATE_ACTION_INVALIDATION: "⚠️ Corporate Action Exit",
    }

    @staticmethod
    def escape(value: object) -> str:
        """Escapes dynamic values for safe inclusion inside Telegram HTML."""
        return html.escape(str(value), quote=True)

    @staticmethod
    def _format_tp_price(tp_price: Optional[float]) -> str:
        if tp_price is None:
            return "∞ (Uncapped)"
        return f"${tp_price:.2f}"

    @classmethod
    def _resolve_lens_display_name(cls, ledger: VirtualPortfolioLedgerSchema) -> str:
        if ledger.lens_id and ledger.lens_id in DEFAULT_STYLE_POLICIES:
            return DEFAULT_STYLE_POLICIES[ledger.lens_id].display_name
        return ledger.portfolio_name

    @classmethod
    def format_style_parliament_comparison_table(
        cls,
        parliament_actions: Sequence[
            Tuple[
                VirtualPortfolioLedgerSchema,
                Sequence[TripleBarrierPositionSchema],
                Sequence[ClosedTradeAuditSchema],
            ]
        ],
        initial_equity: float = 100_000.0,
    ) -> str:
        """
        Renders the concise Style Parliament comparison table across the three lenses
        (`🎯 Sniper`, `⚖️ Balanced`, `🌊 Trend Rider`):
        Total Equity, Cumulative Return %, Active Heat %, and Open Positions / Max Slots.
        """
        base_eq = initial_equity if initial_equity > 0.0 else 100_000.0
        lines: List[str] = [
            "🏛️ <b>STYLE PARLIAMENT — MULTI-LENS COMPARISON</b>",
            "━━━━━━━━━━━━━━━━━━",
        ]

        # Sort in canonical order: sniper -> balanced -> trend_rider
        order_index: Dict[str, int] = {
            lens: idx for idx, lens in enumerate(STYLE_LENS_ORDER)
        }
        sorted_items = sorted(
            parliament_actions,
            key=lambda item: order_index.get(str(item[0].lens_id or ""), 99),
        )

        for ledger, opened_list, closed_list in sorted_items:
            label = cls.escape(cls._resolve_lens_display_name(ledger))
            cum_ret_pct = ((ledger.total_equity / base_eq) - 1.0) * 100.0
            ret_sign = "+" if cum_ret_pct >= 0.0 else ""
            heat_pct = ledger.current_portfolio_heat_pct * 100.0
            max_heat_pct = ledger.max_portfolio_heat_pct * 100.0
            open_cnt = len(ledger.open_positions)
            max_slots = ledger.max_concurrent_positions
            lines.append(
                f"• <b>{label}:</b> <code>${ledger.total_equity:,.2f} ({ret_sign}{cum_ret_pct:.2f}%)</code> | "
                f"Heat: <code>{heat_pct:.2f}%/{max_heat_pct:.1f}%</code> | "
                f"Pos: <code>{open_cnt}/{max_slots}</code> "
                f"(<code>+{len(opened_list)}/-{len(closed_list)}</code>)"
            )

        return "\n".join(lines)

    @classmethod
    def _build_style_parliament_summary_section(
        cls, payload: TenantDailyReportPayload
    ) -> Optional[str]:
        if not payload.parliament_actions:
            return None
        return cls.format_style_parliament_comparison_table(
            parliament_actions=payload.parliament_actions,
            initial_equity=payload.initial_equity,
        )

    @classmethod
    def _build_style_parliament_auxiliary_movements_section(
        cls, payload: TenantDailyReportPayload
    ) -> Optional[str]:
        """
        Renders a concise summary of entries and exits for the non-primary lenses
        (`sniper` and `trend_rider`) after the full movement details of `balanced`.
        """
        if not payload.parliament_actions:
            return None

        aux_items = [
            (ledger, opened_list, closed_list)
            for ledger, opened_list, closed_list in payload.parliament_actions
            if ledger.portfolio_id != payload.ledger.portfolio_id
            and ledger.lens_id in ("sniper", "trend_rider")
        ]
        if not aux_items:
            return None

        lines: List[str] = [
            "🔭 <b>PARLIAMENT LENS MOVEMENTS (SNIPER &amp; TREND RIDER)</b>",
        ]
        for ledger, opened_list, closed_list in aux_items:
            label = cls.escape(cls._resolve_lens_display_name(ledger))
            if not opened_list and not closed_list:
                lines.append(f"• <b>{label}:</b> <i>No new entries or exits today.</i>")
                continue

            lines.append(
                f"• <b>{label}:</b> <code>+{len(opened_list)} Entries / -{len(closed_list)} Exits</code>"
            )
            for pos in opened_list:
                ticker = cls.escape(pos.ticker)
                tp_str = cls.escape(cls._format_tp_price(pos.take_profit_price))
                lines.append(
                    f"  🟢 BUY <b>{ticker}</b>: <code>{pos.shares} sh @ ${pos.entry_price:.2f}</code> "
                    f"(SL: <code>${pos.initial_stop_price:.2f}</code> | TP: <code>{tp_str}</code> | "
                    f"MaxBars: <code>{pos.max_holding_bars}d</code>)"
                )
            for trade in closed_list:
                ticker = cls.escape(trade.ticker)
                sign = "+" if trade.realized_pnl_dollars >= 0 else ""
                reason_label = cls._EXIT_REASON_LABELS.get(
                    trade.exit_reason, trade.exit_reason.value
                )
                lines.append(
                    f"  🔴 EXIT <b>{ticker}</b> ({cls.escape(reason_label)}): "
                    f"<code>{sign}${trade.realized_pnl_dollars:,.2f} ({trade.realized_r_multiple:+.2f}R)</code>"
                )

        return "\n".join(lines)

    @classmethod
    def _build_header_section(cls, payload: TenantDailyReportPayload) -> str:
        ledger = payload.ledger
        mode_badge = "🧪 [DRY-RUN] " if payload.dry_run else ""
        portfolio_title = cls.escape(ledger.portfolio_name)
        date_str = cls.escape(payload.as_of_date.isoformat())
        indices_str = cls.escape(", ".join(ledger.subscribed_indices))

        heat_pct = ledger.current_portfolio_heat_pct * 100.0
        max_heat_pct = ledger.max_portfolio_heat_pct * 100.0
        cash_pct = (
            (ledger.cash_balance / ledger.total_equity) * 100.0
            if ledger.total_equity > 0.0
            else 0.0
        )

        lines = [
            f"📊 <b>{mode_badge}SWING QUANT ENGINE — EOD REPORT</b>",
            f"<b>Date:</b> <code>{date_str}</code> | <b>Portfolio:</b> <b>{portfolio_title}</b>",
            f"<b>Active Indices:</b> <code>{indices_str}</code>",
        ]

        if payload.active_data_provider:
            raw_provider = payload.active_data_provider.strip().lower()
            feed_tier = (payload.alpaca_data_feed or "iex").strip().upper()
            if raw_provider == "alpaca":
                provider_badge = f"ALPACA ({feed_tier})"
            elif "yfinance" in raw_provider:
                provider_badge = "YFINANCE (FALLBACK)"
            else:
                provider_badge = raw_provider.upper()
            lines.append(
                f"<b>Data Feed:</b> <code>{cls.escape(provider_badge)}</code>"
            )

        lines.extend(
            [
                "━━━━━━━━━━━━━━━━━━",
                f"💰 <b>Total Equity (NAV):</b> <code>${ledger.total_equity:,.2f}</code>",
                f"💵 <b>Uninvested Cash:</b> <code>${ledger.cash_balance:,.2f} ({cash_pct:.1f}%)</code>",
                f"📈 <b>Open Positions Value:</b> <code>${ledger.open_positions_market_value:,.2f}</code> "
                f"(<code>{len(ledger.open_positions)}/{ledger.max_concurrent_positions}</code> slots)",
                f"🔥 <b>Portfolio Heat:</b> <code>{heat_pct:.2f}% / {max_heat_pct:.2f}%</code> "
                f"(Open Risk: <code>${ledger.total_open_risk_dollars:,.2f}</code>)",
            ]
        )
        return "\n".join(lines)

    @classmethod
    def _build_funnel_section(cls, payload: TenantDailyReportPayload) -> str:
        evaluated_cnt = max(0, int(payload.evaluated_count))
        passed_cnt = max(0, int(payload.passed_tests_count))
        final_cnt = (
            max(0, int(payload.final_stage_count))
            if payload.final_stage_count is not None
            else len(payload.approved_signals)
        )
        lines = [
            "🔎 <b>PIPELINE SCAN FUNNEL</b>",
            f"• <b>Tickers Evaluated:</b> <code>{evaluated_cnt:,}</code>",
            f"• <b>Passed Screening Gates:</b> <code>{passed_cnt:,}</code>",
            f"• <b>Reached Final Stage (Approved):</b> <code>{final_cnt:,}</code>",
        ]
        return "\n".join(lines)

    @classmethod
    def _build_new_entries_section(cls, payload: TenantDailyReportPayload) -> str:
        if not payload.opened_positions:
            return "🟢 <b>NEW TRIPLE-BARRIER ENTRIES (0)</b>\n<i>No new positions opened today.</i>"

        lines = [f"🟢 <b>NEW TRIPLE-BARRIER ENTRIES ({len(payload.opened_positions)})</b>"]
        for pos in payload.opened_positions:
            ticker = cls.escape(pos.ticker)
            idx_id = cls.escape(pos.index_id)
            tp_str = cls.escape(cls._format_tp_price(pos.take_profit_price))
            lines.append(
                f"• <b>{ticker}</b> (<code>{idx_id}</code>) — <b>{pos.shares} sh</b> @ <code>${pos.entry_price:.2f}</code>\n"
                f"  ├ Cost: <code>${pos.cost_basis:,.2f}</code> | Risk: <code>${pos.initial_risk_dollars:,.2f}</code>\n"
                f"  └ Stop: <code>${pos.initial_stop_price:.2f}</code> | TP: <code>{tp_str}</code> | "
                f"Max Hold: <code>{pos.max_holding_bars}d</code>"
            )
        return "\n".join(lines)

    @classmethod
    def _build_closed_trades_section(cls, payload: TenantDailyReportPayload) -> str:
        if not payload.closed_trades:
            return "🔴 <b>CLOSED POSITIONS TODAY (0)</b>\n<i>No positions exited today.</i>"

        lines = [f"🔴 <b>CLOSED POSITIONS TODAY ({len(payload.closed_trades)})</b>"]
        for trade in payload.closed_trades:
            ticker = cls.escape(trade.ticker)
            reason_label = cls._EXIT_REASON_LABELS.get(
                trade.exit_reason, trade.exit_reason.value
            )
            pnl_sign = "+" if trade.realized_pnl_dollars >= 0 else ""
            pct_val = trade.realized_pnl_pct * 100.0
            lines.append(
                f"• <b>{ticker}</b> — {cls.escape(reason_label)}\n"
                f"  ├ Exit: <code>${trade.exit_price:.2f}</code> (Entry: <code>${trade.entry_price:.2f}</code>, Held: <code>{trade.bars_held}d</code>)\n"
                f"  └ Realized P&amp;L: <code>{pnl_sign}${trade.realized_pnl_dollars:,.2f} ({pnl_sign}{pct_val:.2f}% / {trade.realized_r_multiple:+.2f}R)</code>"
            )
        return "\n".join(lines)

    @classmethod
    def _build_open_positions_section(cls, payload: TenantDailyReportPayload) -> str:
        open_positions = list(payload.ledger.open_positions.values())
        if not open_positions:
            return "📂 <b>ACTIVE PORTFOLIO HOLDINGS (0)</b>\n<i>100% Cash — awaiting high-conviction institutional breakouts.</i>"

        open_positions.sort(key=lambda p: p.unrealized_r_multiple, reverse=True)
        lines = [f"📂 <b>ACTIVE PORTFOLIO HOLDINGS ({len(open_positions)})</b>"]
        for pos in open_positions:
            ticker = cls.escape(pos.ticker)
            pnl_sign = "+" if pos.unrealized_pnl_dollars >= 0 else ""
            pct_val = pos.unrealized_pnl_pct * 100.0
            tp_str = cls.escape(cls._format_tp_price(pos.take_profit_price))
            lines.append(
                f"• <b>{ticker}</b>: <code>${pos.current_price:.2f}</code> "
                f"(<code>{pnl_sign}{pct_val:.2f}% / {pos.unrealized_r_multiple:+.2f}R</code>)\n"
                f"  └ Trail Stop: <code>${pos.trailing_stop_price:.2f}</code> | "
                f"TP: <code>{tp_str}</code> | "
                f"Days: <code>{pos.bars_held}/{pos.max_holding_bars}</code>"
            )
        return "\n".join(lines)

    @classmethod
    def _build_approved_signals_section(cls, payload: TenantDailyReportPayload) -> str:
        if not payload.approved_signals:
            return "✅ <b>500D META-LABELING APPROVED SIGNALS (0)</b>\n<i>Zero candidates passed the 500-day positive-EV gate today.</i>"

        lines = [
            f"✅ <b>500D META-LABELING APPROVED SIGNALS ({len(payload.approved_signals)})</b>"
        ]
        for sig in payload.approved_signals[:10]:
            p = sig.primary_signal
            ticker = cls.escape(p.ticker)
            idx_id = cls.escape(p.index_id)
            tp_str = cls.escape(cls._format_tp_price(sig.take_profit_price))
            lines.append(
                f"• <b>{ticker}</b> (<code>{idx_id}</code>) — Score: <code>{p.primary_score:.1f}</code> | "
                f"EV: <code>{sig.historical_ev_r_multiple:+.2f}R</code> | "
                f"WinRate: <code>{sig.historical_win_rate * 100.0:.1f}%</code> "
                f"(n=<code>{sig.historical_sample_size}</code>)\n"
                f"  └ Entry: <code>${p.close_price:.2f}</code> | "
                f"Stop: <code>${sig.initial_stop_price:.2f}</code> | "
                f"TP: <code>{tp_str}</code>"
            )
        return "\n".join(lines)

    @classmethod
    def _build_vetoed_signals_section(cls, payload: TenantDailyReportPayload) -> str:
        if not payload.vetoed_signals:
            return "🛡️ <b>500D META-LABELING VETO AUDIT (0)</b>\n<i>No primary candidates required veto today.</i>"

        lines = [
            f"🛡️ <b>500D META-LABELING VETO AUDIT ({len(payload.vetoed_signals)})</b>"
        ]
        for sig in payload.vetoed_signals[:8]:
            p = sig.primary_signal
            ticker = cls.escape(p.ticker)
            reason = cls.escape(sig.veto_reason or "Negative 500d Expected Value")
            lines.append(
                f"• <b>{ticker}</b> (Score <code>{p.primary_score:.1f}</code>, EV <code>{sig.historical_ev_r_multiple:+.2f}R</code>): "
                f"<i>{reason}</i>"
            )
        return "\n".join(lines)

    @classmethod
    def split_html_into_chunks(
        cls,
        sections: Sequence[str],
        max_len: int = SAFE_CHUNK_CHAR_LIMIT,
    ) -> List[str]:
        """
        Combines report sections into one or more valid Telegram HTML messages,
        ensuring no message exceeds `max_len` (<= 4096 chars) and never splitting
        mid-line or mid-HTML tag.
        """
        chunks: List[str] = []
        current_lines: List[str] = []
        current_len = 0

        for section in sections:
            for line in section.split("\n"):
                line_len = len(line) + 1
                if current_lines and (current_len + line_len > max_len):
                    chunks.append("\n".join(current_lines))
                    current_lines = [line]
                    current_len = len(line)
                else:
                    current_lines.append(line)
                    current_len += line_len

            # Blank separator line between sections if space permits
            if current_lines and (current_len + 1 <= max_len):
                current_lines.append("")
                current_len += 1

        if current_lines:
            final_text = "\n".join(current_lines).strip()
            if final_text:
                chunks.append(final_text)

        return chunks

    @classmethod
    def format_tenant_report(cls, payload: TenantDailyReportPayload) -> List[str]:
        """
        Renders the complete daily report for a tenant (and optional Style Parliament
        comparison table + auxiliary lens summary) and returns a list of
        HTML-safe message chunks ready for the Telegram Bot API.
        """
        sections: List[str] = []

        parliament_top = cls._build_style_parliament_summary_section(payload)
        if parliament_top is not None:
            sections.append(parliament_top)

        sections.extend(
            [
                cls._build_header_section(payload),
                cls._build_funnel_section(payload),
                cls._build_new_entries_section(payload),
                cls._build_closed_trades_section(payload),
                cls._build_open_positions_section(payload),
                cls._build_approved_signals_section(payload),
                cls._build_vetoed_signals_section(payload),
            ]
        )

        parliament_aux = cls._build_style_parliament_auxiliary_movements_section(payload)
        if parliament_aux is not None:
            sections.append(parliament_aux)

        return cls.split_html_into_chunks(sections)


# =============================================================================
# 3. TELEGRAM BOT API DISPATCHER WITH EXPONENTIAL BACKOFF
# =============================================================================


class TelegramNotifier:
    """
    Resilient Telegram Bot API client (`sendMessage`, `parse_mode="HTML"`).
    Degrades gracefully to structured logging when `telegram_bot_token` or
    `telegram_chat_id` are not configured (e.g., local sandbox or CI dry runs).
    """

    MAX_MESSAGE_LENGTH: int = TelegramHTMLFormatter.SAFE_CHUNK_CHAR_LIMIT

    def __init__(self, settings: Optional[SystemSettings] = None) -> None:
        self.settings: SystemSettings = (
            settings if settings is not None else get_settings()
        )
        self.logger = logging.getLogger("SwingQuantEngine.Notifier")

    @property
    def _bot_token(self) -> Optional[str]:
        if self.settings.telegram_bot_token is None:
            return None
        tok = self.settings.telegram_bot_token
        raw = (
            tok.get_secret_value().strip()
            if hasattr(tok, "get_secret_value")
            else str(tok).strip()
        )
        return raw if raw else None

    @property
    def is_configured(self) -> bool:
        return bool(self._bot_token and self.settings.telegram_chat_id)

    def format_daily_portfolio_report_html(
        self,
        portfolio: VirtualPortfolioLedgerSchema,
        opened_positions: Sequence[TripleBarrierPositionSchema],
        closed_trades: Sequence[ClosedTradeAuditSchema],
        approved_signals: Sequence[MetaLabeledSignalSchema],
        as_of_date: date,
        dry_run: bool = False,
        active_data_provider: Optional[str] = None,
        alpaca_data_feed: Optional[str] = None,
        vetoed_signals: Optional[Sequence[MetaLabeledSignalSchema]] = None,
        evaluated_count: int = 0,
        passed_tests_count: int = 0,
        final_stage_count: Optional[int] = None,
        parliament_actions: Optional[
            Sequence[
                Tuple[
                    VirtualPortfolioLedgerSchema,
                    List[TripleBarrierPositionSchema],
                    List[ClosedTradeAuditSchema],
                ]
            ]
        ] = None,
    ) -> str:
        """
        Formats a single combined HTML string for the given portfolio report.
        """
        feed = alpaca_data_feed or str(
            getattr(self.settings, "alpaca_data_feed", "iex") or "iex"
        )
        payload = TenantDailyReportPayload(
            as_of_date=as_of_date,
            ledger=portfolio,
            opened_positions=list(opened_positions),
            closed_trades=list(closed_trades),
            approved_signals=list(approved_signals),
            vetoed_signals=list(vetoed_signals or []),
            dry_run=dry_run,
            evaluated_count=evaluated_count,
            passed_tests_count=passed_tests_count,
            final_stage_count=final_stage_count,
            active_data_provider=active_data_provider,
            alpaca_data_feed=feed,
            parliament_actions=list(parliament_actions or []),
        )
        chunks = TelegramHTMLFormatter.format_tenant_report(payload)
        return "\n\n".join(chunks)

    def _chunk_html_text(self, html_text: str) -> List[str]:
        max_len = min(
            int(self.MAX_MESSAGE_LENGTH),
            TelegramHTMLFormatter.TELEGRAM_HARD_CHAR_LIMIT,
        )
        if len(html_text) <= max_len:
            return [html_text]
        raw_chunks = TelegramHTMLFormatter.split_html_into_chunks(
            [html_text], max_len=max(120, max_len - 32)
        )
        if len(raw_chunks) <= 1:
            return raw_chunks
        total = len(raw_chunks)
        return [
            f"<b>[Part {idx}/{total}]</b>\n{chunk}"
            for idx, chunk in enumerate(raw_chunks, start=1)
        ]

    def _send_html_payload(self, chat_id: str, text: str) -> bool:
        """
        Sends a single HTML message chunk via Telegram Bot API `sendMessage`
        with exponential backoff retries on HTTP 429 / 5xx transient errors.
        Supports both `httpx.Client` (if available) and `requests.post`.
        """
        token = self._bot_token
        if not token or not chat_id:
            self.logger.info(
                "Telegram credentials not configured; skipping HTTP dispatch (logged report locally)."
            )
            return False

        url = f"https://api.telegram.org/bot{token}/sendMessage"
        payload = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }

        try:
            import httpx  # type: ignore[import-not-found]
        except ImportError:
            httpx = None  # type: ignore[assignment]

        max_retries = self.settings.telegram_max_retries
        for attempt in range(1, max_retries + 1):
            try:
                if httpx is not None:
                    with httpx.Client(
                        timeout=self.settings.telegram_timeout_seconds
                    ) as client:
                        response = client.post(url, json=payload)
                else:
                    response = requests.post(
                        url,
                        json=payload,
                        timeout=self.settings.telegram_timeout_seconds,
                    )

                if response.status_code == 200:
                    return True

                if (
                    response.status_code in (429, 500, 502, 503, 504)
                    and attempt < max_retries
                ):
                    backoff = 1.5**attempt
                    self.logger.warning(
                        f"Telegram API transient HTTP {response.status_code} "
                        f"(attempt {attempt}/{max_retries}). Retrying in {backoff:.1f}s..."
                    )
                    time.sleep(backoff)
                    continue

                self.logger.error(
                    f"Telegram API permanent failure (HTTP {response.status_code}): {response.text[:300]}"
                )
                return False

            except Exception as exc:
                if attempt < max_retries:
                    backoff = 1.5**attempt
                    self.logger.warning(
                        f"Telegram network exception (attempt {attempt}/{max_retries}): {exc}. "
                        f"Retrying in {backoff:.1f}s..."
                    )
                    time.sleep(backoff)
                else:
                    self.logger.error(
                        f"Telegram dispatch failed after {max_retries} attempts: {exc}"
                    )
                    return False

        return False

    def send_html_message(
        self,
        html_text: str,
        chat_id: Optional[str] = None,
    ) -> bool:
        """
        Public helper that dispatches an arbitrary pre-formatted HTML message
        (automatically chunked to Telegram's 4096-char limit) to `chat_id` or the
        configured default `settings.telegram_chat_id`.
        """
        target_chat = (chat_id or self.settings.telegram_chat_id or "").strip()
        if not target_chat:
            self.logger.info(
                "Telegram chat_id not configured; skipping send_html_message dispatch."
            )
            return False
        chunks = self._split_html_chunks(html_text)
        all_ok = True
        for chunk in chunks:
            if not self._send_html_payload(target_chat, chunk):
                all_ok = False
        return all_ok

    def dispatch_tenant_daily_report(
        self,
        portfolio: VirtualPortfolioLedgerSchema,
        opened_positions: Sequence[TripleBarrierPositionSchema],
        closed_trades: Sequence[ClosedTradeAuditSchema],
        approved_signals: Sequence[MetaLabeledSignalSchema],
        as_of_date: date,
        dry_run: bool = False,
        active_data_provider: Optional[str] = None,
        alpaca_data_feed: Optional[str] = None,
        tenant_chat_id_override: Optional[str] = None,
    ) -> bool:
        """
        Formats, chunks, and dispatches a daily portfolio report via Telegram Bot API.
        """
        full_html = self.format_daily_portfolio_report_html(
            portfolio=portfolio,
            opened_positions=opened_positions,
            closed_trades=closed_trades,
            approved_signals=approved_signals,
            as_of_date=as_of_date,
            dry_run=dry_run,
            active_data_provider=active_data_provider,
            alpaca_data_feed=alpaca_data_feed,
        )
        chunks = self._chunk_html_text(full_html)
        target_chat_id = (
            tenant_chat_id_override or self.settings.telegram_chat_id or ""
        ).strip()
        if not self._bot_token or not target_chat_id:
            return True

        all_ok = True
        for chunk in chunks:
            if not self._send_html_payload(chat_id=target_chat_id, text=chunk):
                all_ok = False
        return all_ok

    def dispatch_tenant_report(
        self,
        payload: TenantDailyReportPayload,
        tenant_chat_id_override: Optional[str] = None,
    ) -> bool:
        """
        Formats and dispatches the daily HTML report for a tenant portfolio.
        Returns True if all chunks were delivered (or logged cleanly in dry-run/unconfigured mode).
        """
        chunks = TelegramHTMLFormatter.format_tenant_report(payload)
        target_chat_id = (
            tenant_chat_id_override or self.settings.telegram_chat_id or ""
        ).strip()

        if not self._bot_token or not target_chat_id:
            self.logger.info(
                f"Rendered daily report for '{payload.ledger.portfolio_name}' "
                f"({len(chunks)} chunk(s), Telegram HTTP skipped — unconfigured credentials)."
            )
            return True

        all_ok = True
        for chunk in chunks:
            sent = self._send_html_payload(chat_id=target_chat_id, text=chunk)
            if not sent:
                all_ok = False
        return all_ok

    def dispatch_critical_alert(
        self,
        error_message: str,
        stage: str = "Daily Quant Pipeline",
        as_of_date: Optional[date] = None,
        run_url: Optional[str] = None,
    ) -> bool:
        """
        Dispatches a high-priority critical failure alert (`🚨 CRITICAL EOD PIPELINE FAILURE`)
        to the admin Telegram channel if an unhandled exception or data corruption event aborts the EOD run.
        """
        target_chat_id = (self.settings.telegram_chat_id or "").strip()
        date_label = (
            as_of_date.isoformat()
            if as_of_date is not None
            else date.today().isoformat()
        )
        now_utc_str = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        safe_stage = TelegramHTMLFormatter.escape(stage)
        safe_error = TelegramHTMLFormatter.escape(error_message[:1200])

        lines = [
            "🚨 <b>CRITICAL EOD PIPELINE FAILURE</b>",
            "━━━━━━━━━━━━━━━━━━",
            f"<b>UTC Timestamp:</b> <code>{TelegramHTMLFormatter.escape(now_utc_str)}</code>",
            f"<b>Settlement Date (T_0):</b> <code>{TelegramHTMLFormatter.escape(date_label)}</code>",
            f"<b>Failed Stage:</b> <code>{safe_stage}</code>",
            f"<b>Error Detail:</b>\n<pre>{safe_error}</pre>",
        ]
        if run_url and run_url.strip():
            safe_url = TelegramHTMLFormatter.escape(run_url.strip())
            lines.append(
                f'🔗 <b>GitHub Actions Run:</b> <a href="{safe_url}">View Workflow Logs</a>'
            )

        html_alert = "\n".join(lines)

        if not self._bot_token or not target_chat_id:
            self.logger.error(
                f"Critical pipeline alert ({stage}): {error_message} (Telegram credentials not configured)."
            )
            return False

        return self._send_html_payload(chat_id=target_chat_id, text=html_alert)


NotificationHub = TelegramNotifier
TelegramDispatchService = TelegramNotifier


__all__ = [
    "NotificationHub",
    "TelegramDispatchService",
    "TelegramHTMLFormatter",
    "TelegramNotifier",
    "TenantDailyReportPayload",
]
