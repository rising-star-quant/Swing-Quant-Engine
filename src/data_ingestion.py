from __future__ import annotations

from abc import ABC, abstractmethod
import csv
from dataclasses import dataclass
from datetime import date, datetime, time as dt_time, timedelta
from html.parser import HTMLParser
from io import StringIO
import json
import logging
import os
from pathlib import Path
import random
import re
import tempfile
import time
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple
from zoneinfo import ZoneInfo

import httpx
import numpy as np
import pandas as pd
import requests
import yfinance as yf

try:
    from src.config import SystemSettings, get_settings
    from src.schemas import IndexConfigSchema, IndexTier, MultiTenantStateStoreSchema
    from src.storage import (
        CorporateActionSplitDetectedError,
        MarketDataRepository,
        ParquetMarketDataRepository,
        StorageError,
    )
except ImportError:
    from config import SystemSettings, get_settings  # type: ignore[no-redef]
    from schemas import IndexConfigSchema, IndexTier, MultiTenantStateStoreSchema  # type: ignore[no-redef]
    from storage import (  # type: ignore[no-redef]
        CorporateActionSplitDetectedError,
        MarketDataRepository,
        ParquetMarketDataRepository,
        StorageError,
    )

logger = logging.getLogger("SwingQuantEngine.DataIngestion")
NY_TZ = ZoneInfo("America/New_York")
UTC_TZ = ZoneInfo("UTC")


def _configure_yfinance_tz_cache() -> None:
    """
    Safely relocates the yfinance SQLite timezone cache to an isolated temporary directory
    to prevent `[Errno 17] File exists: '/home/runner/.cache/py-yfinance'` race conditions
    on ephemeral GitHub Actions runners.
    """
    try:
        tz_cache_dir = os.path.join(tempfile.gettempdir(), "py-yfinance")
        os.makedirs(tz_cache_dir, exist_ok=True)
        if hasattr(yf, "set_tz_cache_location"):
            yf.set_tz_cache_location(tz_cache_dir)
    except Exception as exc:
        logger.debug(f"yfinance timezone cache setup skipped: {exc}")


_configure_yfinance_tz_cache()

CANONICAL_OHLCV_COLS: tuple[str, ...] = ("Open", "High", "Low", "Close", "Volume")


# =============================================================================
# 1. CUSTOM INGESTION EXCEPTIONS
# =============================================================================


class DataIngestionError(Exception):
    """Base exception for provider failures, rate-limiting exhaustion, or invalid market data feeds."""


@dataclass(frozen=True)
class ETFConstituentHolding:
    """Normalized constituent holding parsed from a live ETF holdings table (e.g. StockAnalysis IWM)."""

    symbol: str
    name: str = ""
    rank: Optional[int] = None
    weight_pct: Optional[float] = None
    shares: Optional[float] = None
    price: Optional[float] = None
    market_value: Optional[float] = None


class _HTMLTableExtractor(HTMLParser):
    """Lightweight stdlib HTML table parser used as a zero-dependency fallback when lxml is absent."""

    def __init__(self) -> None:
        super().__init__()
        self._in_table = False
        self._in_row = False
        self._in_cell = False
        self._current_cell_parts: List[str] = []
        self._current_row: List[str] = []
        self._current_table: List[List[str]] = []
        self.tables: List[List[List[str]]] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        tag_l = tag.lower()
        if tag_l == "table":
            self._in_table = True
            self._current_table = []
        elif self._in_table and tag_l == "tr":
            self._in_row = True
            self._current_row = []
        elif self._in_row and tag_l in ("td", "th"):
            self._in_cell = True
            self._current_cell_parts = []

    def handle_data(self, data: str) -> None:
        if self._in_cell:
            self._current_cell_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        if tag_l in ("td", "th") and self._in_cell:
            self._current_row.append("".join(self._current_cell_parts).strip())
            self._in_cell = False
        elif tag_l == "tr" and self._in_row:
            if self._current_row:
                self._current_table.append(self._current_row)
            self._in_row = False
        elif tag_l == "table" and self._in_table:
            if self._current_table:
                self.tables.append(self._current_table)
            self._in_table = False


# =============================================================================
# 2. ABSTRACT MARKET DATA PROVIDER INTERFACE
# =============================================================================


class MarketDataProvider(ABC):
    """
    Abstract contract decoupling external market data APIs (yfinance in Phase 1;
    FMP, Polygon.io, or IBKR in Phase 2) from the quantitative engine core.
    """

    @abstractmethod
    def fetch_daily_ohlcv_batch(
        self,
        tickers: Sequence[str],
        start_date: date,
        end_date: date,
    ) -> Dict[str, pd.DataFrame]:
        """
        Fetches daily adjusted OHLCV bars for a sequence of tickers between
        start_date and end_date (inclusive), returning a mapping of
        `ticker -> DataFrame` with columns `["Open", "High", "Low", "Close", "Volume"]`.
        """

    @abstractmethod
    def fetch_index_constituents(self, index_config: IndexConfigSchema) -> List[str]:
        """Resolves and returns the normalized constituent ticker roster for an index."""

    @abstractmethod
    def fetch_current_quotes_spread_proxy(self, tickers: Sequence[str]) -> Dict[str, float]:
        """
        Returns the relative bid-ask spread `(Ask - Bid) / Mid` per ticker,
        or `0.0` if unavailable in EOD-only fallback mode.
        """


# =============================================================================
# 3. DETERMINISTIC INSTRUMENT HYGIENE CLASSIFIER (ETF / MMF / BOND FUND FILTER)
#    AND RESILIENT YFINANCE MARKET DATA PROVIDER IMPLEMENTATION
# =============================================================================

KNOWN_MONEY_MARKET_FUND_TICKERS: Set[str] = {
    "SGOV",
    "BIL",
    "SHV",
    "USFR",
    "TFLO",
    "GBIL",
    "CLIP",
    "TBIL",
    "XBIL",
    "OBIL",
    "MINT",
    "JPST",
    "PULS",
    "ICSH",
    "NEAR",
    "VRIG",
    "FTSM",
    "GSY",
    "ULST",
    "VNLA",
    "FLRN",
    "FLOT",
    "SPAXX",
    "FDRXX",
    "VMMXX",
    "VMFXX",
    "SWVXX",
    "FZFXX",
    "SPRXX",
    "SNAXX",
    "TTTXX",
    "BFAXX",
    "TSTXX",
    "GVMXX",
    "FNSXX",
    "FDLXX",
    "FZDXX",
    "FMPXX",
    "VMRXX",
    "VUSXX",
    "TMSXX",
    "TFDXX",
    "TMCXX",
    "DGCXX",
    "MVRXX",
    "FGTXX",
    "FRGXX",
    "FTIXX",
    "GOIXX",
    "FEDXX",
}

KNOWN_BOND_FUND_TICKERS: Set[str] = {
    "TLT",
    "IEF",
    "SHY",
    "IEI",
    "TLH",
    "EDV",
    "ZROZ",
    "GOVT",
    "VGSH",
    "VGIT",
    "VGLT",
    "SCHO",
    "SCHR",
    "SPTL",
    "SPTS",
    "SPTI",
    "AGG",
    "BND",
    "BNDX",
    "BNDW",
    "IUSB",
    "FBND",
    "BIV",
    "BSV",
    "BLV",
    "BKAG",
    "SPAB",
    "SCHZ",
    "LQD",
    "VCSH",
    "VCIT",
    "VCLT",
    "IGIB",
    "IGSB",
    "IGLB",
    "USIG",
    "SPSB",
    "SPIB",
    "SPLB",
    "SLQD",
    "QLTA",
    "CORP",
    "HYG",
    "JNK",
    "USHY",
    "SHYG",
    "SJNK",
    "HYLB",
    "HYGH",
    "SPHY",
    "ANGL",
    "FALN",
    "PHB",
    "HYDB",
    "BKLN",
    "SRLN",
    "FTSL",
    "SNLN",
    "TIP",
    "VTIP",
    "STIP",
    "SCHP",
    "SPIP",
    "TDTT",
    "WIP",
    "TIPX",
    "LTPZ",
    "MUB",
    "VTEB",
    "TFI",
    "HYD",
    "HYMB",
    "SHM",
    "SUB",
    "ITM",
    "CMF",
    "NYF",
    "PWZ",
    "SMB",
    "MLN",
    "MUNI",
    "EMB",
    "VWOB",
    "EMLC",
    "PCY",
    "EBND",
    "EMHY",
    "LEMB",
    "BWX",
    "IGOV",
    "ISHG",
    "MBB",
    "VMBS",
    "SPMB",
    "GNMA",
    "CMBS",
    "JMBS",
    "PFF",
    "PGX",
    "PFFD",
    "PGF",
    "SPFF",
    "FPE",
    "VRP",
    "CWB",
    "ICVT",
    "BOND",
    "TOTL",
    "PTLC",
    "PYLD",
    "JPIE",
    "JCPB",
    "BINC",
    "CGCP",
    "TBBB",
    "TMF",
    "TMV",
    "TBT",
    "TBF",
    "TTT",
    "TYD",
    "TYO",
    "UBT",
    "PST",
    "PDI",
    "PDO",
    "PTY",
    "PCN",
    "PHK",
    "PFL",
    "PFN",
    "BKT",
    "BBN",
    "BTZ",
    "HYT",
    "DSL",
    "DSU",
    "FRA",
    "EFR",
    "VVR",
    "BGH",
    "ISD",
    "KIO",
    "NEA",
    "NVG",
    "NZF",
    "NAD",
    "NUV",
    "NQP",
    "MYI",
    "MQY",
    "MHD",
    "MUA",
}

KNOWN_ETF_TICKERS: Set[str] = {
    "SPY",
    "IVV",
    "VOO",
    "VTI",
    "QQQ",
    "QQQM",
    "QQQI",
    "DIA",
    "IWM",
    "IJR",
    "IJH",
    "MDY",
    "RSP",
    "SCHD",
    "VUG",
    "VTV",
    "VIG",
    "VYM",
    "QUAL",
    "MTUM",
    "USMV",
    "VLUE",
    "SIZE",
    "IWF",
    "IWD",
    "IWO",
    "IWN",
    "IWP",
    "IWS",
    "IWV",
    "IWB",
    "OEF",
    "VV",
    "VO",
    "VB",
    "VBK",
    "VBR",
    "VOE",
    "VOT",
    "VXF",
    "SCHB",
    "SCHX",
    "SCHM",
    "SCHA",
    "SCHG",
    "SCHV",
    "SCHF",
    "SCHE",
    "SCZ",
    "VEA",
    "VWO",
    "VXUS",
    "VTWO",
    "VYMI",
    "EFA",
    "IEFA",
    "EEM",
    "IEMG",
    "EFG",
    "EFV",
    "EMXC",
    "ACWI",
    "ACWX",
    "IXUS",
    "VT",
    "EWJ",
    "EWZ",
    "EWY",
    "EWT",
    "EWG",
    "EWU",
    "EWC",
    "EWA",
    "EWH",
    "EWW",
    "EWL",
    "EWQ",
    "EWP",
    "EWI",
    "EWD",
    "EWN",
    "EWS",
    "EWV",
    "FXI",
    "KWEB",
    "MCHI",
    "ASHR",
    "INDA",
    "ILF",
    "SMH",
    "SOXX",
    "SOXL",
    "SOXS",
    "SOXQ",
    "XLF",
    "XLK",
    "XLE",
    "XLV",
    "XLI",
    "XLP",
    "XLY",
    "XLU",
    "XLB",
    "XLRE",
    "XLC",
    "XBI",
    "IBB",
    "XOP",
    "OIH",
    "XHB",
    "ITB",
    "XRT",
    "XME",
    "XAR",
    "ITA",
    "IGV",
    "SKYY",
    "HACK",
    "CIBR",
    "BOTZ",
    "BUG",
    "ARKK",
    "ARKW",
    "ARKG",
    "ARKF",
    "ARKQ",
    "ARKX",
    "VNQ",
    "IYR",
    "SCHH",
    "REM",
    "MORT",
    "KRE",
    "KBE",
    "IAI",
    "KIE",
    "VGT",
    "VHT",
    "VFH",
    "VDE",
    "VIS",
    "VDC",
    "VCR",
    "VPU",
    "VAW",
    "VOX",
    "GLD",
    "IAU",
    "GLDM",
    "SLV",
    "SIVR",
    "PSLV",
    "GDX",
    "GDXJ",
    "SIL",
    "USO",
    "UNG",
    "DBC",
    "PDBC",
    "DBA",
    "DBB",
    "GSG",
    "COMT",
    "COPX",
    "URA",
    "URNM",
    "LIT",
    "TAN",
    "ICLN",
    "PBW",
    "QCLN",
    "JETS",
    "PAVE",
    "GRID",
    "MOAT",
    "COWZ",
    "CALF",
    "AVUV",
    "AVLV",
    "AVMV",
    "AVDV",
    "AVEM",
    "DFAC",
    "DFAT",
    "DFAS",
    "DFAI",
    "JEPI",
    "JEPQ",
    "DIVO",
    "XYLD",
    "QYLD",
    "SVOL",
    "TQQQ",
    "SQQQ",
    "SPXL",
    "SPXS",
    "UPRO",
    "SPXU",
    "SSO",
    "SDS",
    "SH",
    "PSQ",
    "QLD",
    "QID",
    "TNA",
    "TZA",
    "UDOW",
    "SDOW",
    "LABU",
    "LABD",
    "FAS",
    "FAZ",
    "TECL",
    "TECS",
    "FNGU",
    "FNGD",
    "NUGT",
    "DUST",
    "JNUG",
    "JDST",
    "BOIL",
    "KOLD",
    "UCO",
    "SCO",
    "UVXY",
    "SVXY",
    "VXX",
    "VIXY",
    "DOG",
    "RWM",
    "SPDN",
    "ERY",
    "ERX",
    "KORU",
    "BITO",
    "IBIT",
    "FBTC",
    "ARKB",
    "BITB",
    "HODL",
    "GBTC",
    "ETHE",
    "ETHA",
    "BTCZ",
    "CONL",
    "NVDL",
    "NVDU",
    "TSLL",
    "TSLQ",
    "TSLG",
    "MSTU",
    "MSTX",
    "MSTZ",
    "AMDL",
    "AMZD",
    "MSFU",
    "GGLL",
    "METU",
    "PLTD",
    "MAGS",
    "BAI",
    "BBUS",
    "FENI",
    "QLTY",
    "SNDQ",
    "SPCX",
    "SPHQ",
    "SPYM",
    "SPLG",
}

KNOWN_NON_EQUITY_FUND_TICKERS: Set[str] = (
    KNOWN_MONEY_MARKET_FUND_TICKERS | KNOWN_BOND_FUND_TICKERS | KNOWN_ETF_TICKERS
)

_MONEY_MARKET_TYPE_TOKENS: Set[str] = {
    "money market",
    "money_market",
    "moneymarket",
    "money market fund",
    "mmf",
    "cash",
    "cash and/or derivatives",
    "cash_equivalent",
    "cash equivalent",
    "liquidity_fund",
    "liquidity fund",
}

_BOND_FUND_TYPE_TOKENS: Set[str] = {
    "bond",
    "bonds",
    "bond_fund",
    "bond fund",
    "fixed income",
    "fixed_income",
    "fixed-income",
    "fixed_income_fund",
    "fixed income fund",
    "debt",
    "debt fund",
    "treasury",
    "treasury fund",
    "municipal",
    "municipal bond",
    "muni",
    "corporate_bond",
    "corporate bond",
    "sovereign_debt",
}

_ETF_TYPE_TOKENS: Set[str] = {
    "etf",
    "etfs",
    "etn",
    "etns",
    "etp",
    "etps",
    "exchange_traded_fund",
    "exchange traded fund",
    "exchange-traded fund",
    "exchange_traded_note",
    "exchange traded note",
    "exchange-traded note",
    "mutualfund",
    "mutual_fund",
    "mutual fund",
    "closed_end_fund",
    "closed-end fund",
    "cef",
    "index_fund",
    "index fund",
    "fund",
    "trust_fund",
}

_MONEY_MARKET_NAME_PHRASES: Tuple[str, ...] = (
    " MONEY MARKET ",
    " MONEY MKT ",
    " CASH RESERVES ",
    " LIQUIDITY FUND",
    " LIQUIDITY SERIES",
    " CASH FUND",
    " CSH FND ",
    " TREASURY SL AGENCY",
    " CASH MANAGEMENT FUND",
    " CASH COLLATERAL",
    " GOVERNMENT CASH",
    " TREASURY CASH",
    " INSTITUTIONAL LIQUID",
    " FEDERAL MONEY ",
    " PRIME MONEY ",
    " MONEY FUND",
    " GOVT CASH ",
    " 0-3 MONTH TREASURY",
    " 1-3 MONTH T-BILL",
    " 3 MONTH BILL ETF",
    " ULTRA-SHORT INCOME",
    " ULTRA SHORT INCOME",
    " ULTRA-SHORT BOND",
    " ULTRA SHORT BOND",
    " ULTRA SHORT-TERM BOND",
    " SHORT MATURITY ACTIVE ETF",
    " ENHANCED SHORT MATURITY",
    " FLOATING RATE TREASURY FUND",
)

_BOND_FUND_NAME_PHRASES: Tuple[str, ...] = (
    " BOND FUND",
    " BOND ETF",
    " BOND INDEX",
    " BOND TRUST",
    " BOND PORTFOLIO",
    " BOND ACTIVE ETF",
    " FIXED INCOME",
    " FIXED-INCOME",
    " TREASURY BOND",
    " TREASURY BILL",
    " TREASURY NOTE",
    " TREASURY FUND",
    " TREASURY ETF",
    " TREASURY INDEX",
    " T-BILL ",
    " MUNICIPAL BOND",
    " MUNICIPAL FUND",
    " MUNICIPAL INCOME",
    " MUNICIPAL ETF",
    " MUNI BOND",
    " MUNI FUND",
    " MUNI ETF",
    " TAX-EXEMPT BOND",
    " CORPORATE BOND",
    " HIGH YIELD BOND",
    " HIGH YIELD FUND",
    " HIGH YIELD ETF",
    " HIGH-YIELD BOND",
    " HIGH-YIELD FUND",
    " INCOME FUND",
    " DEBT FUND",
    " CREDIT FUND",
    " SOVEREIGN DEBT",
    " SENIOR LOAN",
    " FLOATING RATE FUND",
    " FLOATING RATE ETF",
    " FLOATING RATE BOND",
    " MORTGAGE-BACKED",
    " MORTGAGE BACKED BOND",
    " MBS ETF",
    " MBS FUND",
    " TIPS ETF",
    " TIPS BOND",
    " TIPS FUND",
    " INFLATION-PROTECTED SECURITIES ETF",
    " INFLATION PROTECTED SECURITIES ETF",
    " AGGREGATE BOND",
    " TOTAL BOND",
    " FALLEN ANGEL",
    " CONVERTIBLE BOND",
    " CONVERTIBLE SECURITIES ETF",
    " CLO ETF",
    " CLO FUND",
    " MULTISECTOR BOND",
)

_ETF_NAME_PHRASES: Tuple[str, ...] = (
    " ETF ",
    " ETFS ",
    " ETN ",
    " ETNS ",
    " ETP ",
    " ETPS ",
    " UCITS ",
    " EXCHANGE TRADED FUND",
    " EXCHANGE-TRADED FUND",
    " EXCHANGE TRADED NOTE",
    " EXCHANGE-TRADED NOTE",
    " EXCHANGE TRADED PRODUCT",
    " EXCHANGE-TRADED PRODUCT",
    " INDEX FUND",
    " SECTOR SPDR",
    " SPDR ",
    " ISHARES ",
    " PROSHARES ",
    " DIREXION ",
    " VANECK ",
    " GLOBAL X ",
    " GRANITESHARES ",
    " YIELDMAX ",
    " DEFIANCE ",
    " KRANESHARES ",
    " XTRACKERS ",
    " INVESCO QQQ",
    " INVESCO DB ",
    " INVESCO EXCHANGE-TRADED",
    " INVESCO S&P ",
    " INVESCO NASDAQ ",
    " INVESCO PHLX ",
    " VANGUARD INDEX",
    " VANGUARD SCOTTSDALE",
    " VANGUARD WORLD",
    " VANGUARD WHITEHALL",
    " VANGUARD MALVERN",
    " VANGUARD STAR",
    " VANGUARD CHARLOTTE",
    " VANGUARD CHESTER",
    " VANGUARD FENWAY",
    " VANGUARD HORIZON",
    " VANGUARD VALLEY FORGE",
    " VANGUARD WELLINGTON",
    " VANGUARD WINDSOR",
    " VANGUARD S&P ",
    " VANGUARD TOTAL ",
    " VANGUARD FTSE ",
    " VANGUARD RUSSELL ",
    " VANGUARD GROWTH",
    " VANGUARD VALUE",
    " VANGUARD DIVIDEND",
    " VANGUARD HIGH DIVIDEND",
    " VANGUARD REAL ESTATE",
    " VANGUARD INFORMATION TECHNOLOGY",
    " SCHWAB STRATEGIC TRUST",
    " SCHWAB U.S. ",
    " SCHWAB INTERNATIONAL ",
    " FIRST TRUST EXCHANGE",
    " FIRST TRUST NASDAQ",
    " FIRST TRUST DORSEY",
    " FIRST TRUST S&P",
    " FIRST TRUST DOW",
    " ARK INNOVATION",
    " ARK NEXT GENERATION",
    " ARK GENOMIC",
    " ARK FINTECH",
    " ARK AUTONOMOUS",
    " ARK SPACE",
    " SPROTT PHYSICAL ",
    " GRAYSCALE BITCOIN TRUST",
    " GRAYSCALE ETHEREUM TRUST",
    " BULL 2X",
    " BEAR 2X",
    " BULL 3X",
    " BEAR 3X",
    " BEAR 1X",
    " BULL 1X",
    " 2X LONG ",
    " 2X SHORT ",
    " 2X INVERSE ",
    " 3X LONG ",
    " 3X SHORT ",
    " ULTRAPRO ",
    " ULTRASHORT ",
)

_OPERATING_COMPANY_ISSUER_EXEMPTIONS: Set[str] = {
    "BLK",
    "IVZ",
    "WT",
    "SCHW",
    "STT",
    "TROW",
    "BEN",
    "JPM",
    "GS",
    "MS",
    "NTRS",
    "BK",
    "AMP",
    "SEIC",
    "APAM",
    "VRTS",
    "AB",
    "FHI",
    "JHG",
    "CG",
    "BX",
    "KKR",
    "APO",
    "ARES",
    "OWL",
    "TPG",
    "STEP",
    "HLNE",
    "LAZ",
    "EVR",
    "PJT",
    "MC",
    "HLI",
    "PIPR",
    "RJF",
    "SF",
    "JEF",
    "LPLA",
    "IBKR",
    "HOOD",
    "COIN",
    "NDAQ",
    "ICE",
    "CME",
    "CBOE",
    "MSCI",
    "SPGI",
    "MCO",
    "FDS",
    "MORN",
    "ETN",
    "BILL",
    "FND",
    "O",
    "DLR",
    "ESS",
    "FRT",
}


def _clean_optional_metadata_str(raw_val: Any) -> str:
    """Safely converts optional metadata fields (`None`, `np.nan`, `pd.NA`, strings) into a stripped string."""
    if raw_val is None or isinstance(raw_val, bool):
        return ""
    if isinstance(raw_val, (int, float)):
        if np.isnan(raw_val) or np.isinf(raw_val):
            return ""
        return str(raw_val).strip()
    if not isinstance(raw_val, str):
        try:
            if pd.isna(raw_val):
                return ""
        except Exception:
            pass
    text = str(raw_val).strip()
    if text.lower() in ("", "nan", "none", "null", "n/a", "<na>", "-", "--"):
        return ""
    return text


def classify_excluded_instrument(
    symbol: Optional[str] = None,
    name: Optional[str] = None,
    asset_class: Optional[str] = None,
    security_type: Optional[str] = None,
) -> Optional[str]:
    """
    Deterministically classifies an instrument at the Data Ingestion stage into one of:
    - `"MONEY_MARKET_FUND"` (Money market mutual funds, cash sweep funds, ultra-short T-bill/cash ETFs)
    - `"BOND_FUND"` (Treasury, municipal, corporate debt, high-yield, TIPS, MBS, and fixed-income funds)
    - `"ETF"` (Exchange-Traded Funds, ETNs, ETPs, index funds, sector/commodity/leveraged ETFs)
    - `None` (Eligible common equity / operating company)

    Safely handles missing or `None` metadata fields and protects legitimate operating companies
    (e.g., `ETN` Eaton Corp, `BILL` BILL Holdings, `FND` Floor & Decor, `BLK` BlackRock Inc.,
    `IVZ` Invesco Ltd., `WT` WisdomTree Inc., `O` Realty Income Corp., `NTRS` Northern Trust Corp.)
    against false positives.
    """
    clean_symbol_raw = _clean_optional_metadata_str(symbol)
    normalized_symbol = ""
    if clean_symbol_raw:
        normalized_symbol = YFinanceMarketDataProvider._normalize_symbol(clean_symbol_raw)

    clean_asset_class = _clean_optional_metadata_str(asset_class).lower()
    clean_sec_type = _clean_optional_metadata_str(security_type).lower()

    # 1. Explicit asset_class / security_type metadata check
    for meta_type in (clean_asset_class, clean_sec_type):
        if not meta_type or meta_type in ("equity", "us_equity", "common stock", "common_stock", "stock", "cs"):
            continue
        if meta_type in _MONEY_MARKET_TYPE_TOKENS or "money market" in meta_type or "money_market" in meta_type:
            return "MONEY_MARKET_FUND"
        if (
            meta_type in _BOND_FUND_TYPE_TOKENS
            or "fixed income" in meta_type
            or "fixed_income" in meta_type
            or "bond" in meta_type
            or "treasury" in meta_type
            or "municipal" in meta_type
        ):
            return "BOND_FUND"
        if (
            meta_type in _ETF_TYPE_TOKENS
            or "etf" in meta_type
            or "exchange traded" in meta_type
            or "exchange-traded" in meta_type
            or "mutual fund" in meta_type
            or "mutual_fund" in meta_type
        ):
            return "ETF"

    # 2. Symbol-level deterministic classification
    if normalized_symbol:
        if normalized_symbol in KNOWN_MONEY_MARKET_FUND_TICKERS:
            return "MONEY_MARKET_FUND"
        # Standard 5-letter NASDAQ money market mutual fund symbol convention ending in "XX" (e.g., SPAXX, FDRXX, VMMXX)
        if (
            len(normalized_symbol) == 5
            and normalized_symbol.isalpha()
            and normalized_symbol.endswith("XX")
        ):
            return "MONEY_MARKET_FUND"
        if normalized_symbol in KNOWN_BOND_FUND_TICKERS:
            return "BOND_FUND"
        if normalized_symbol in KNOWN_ETF_TICKERS:
            return "ETF"

    # 3. Security / fund name inspection (when name metadata is available)
    clean_name = _clean_optional_metadata_str(name)
    if not clean_name:
        return None

    # Normalize punctuation (replace commas, periods, parentheses, and semicolons with spaces)
    normalized_upper_name = re.sub(r"[,.;:()\[\]/]+", " ", clean_name.upper())
    padded_name = f" {' '.join(normalized_upper_name.split())} "

    # Check Money Market Fund name signals first
    if any(phrase in padded_name for phrase in _MONEY_MARKET_NAME_PHRASES):
        return "MONEY_MARKET_FUND"

    # Check Bond / Fixed-Income Fund name signals second
    if any(phrase in padded_name for phrase in _BOND_FUND_NAME_PHRASES):
        return "BOND_FUND"

    # Protect known publicly traded asset-manager & operating company common stocks
    # unless their security name explicitly denotes an ETF / Fund / Note vehicle.
    if normalized_symbol in _OPERATING_COMPANY_ISSUER_EXEMPTIONS:
        if not any(
            explicit_tok in padded_name
            for explicit_tok in (
                " ETF ",
                " ETN ",
                " ETP ",
                " EXCHANGE TRADED FUND ",
                " EXCHANGE-TRADED FUND ",
                " INDEX FUND ",
                " BOND FUND ",
                " MONEY MARKET ",
            )
        ):
            return None

    # Check ETF / Exchange-Traded Product name signals
    if any(phrase in padded_name for phrase in _ETF_NAME_PHRASES):
        return "ETF"

    # Additional issuer + fund/trust combination checks for mutual/closed-end/exchange-traded funds
    if any(
        issuer in padded_name
        for issuer in (
            " WISDOMTREE ",
            " VANGUARD ",
            " INVESCO ",
            " FIRST TRUST ",
            " FIDELITY ",
            " SCHWAB ",
            " BLACKROCK ",
            " PIMCO ",
            " NUVEEN ",
            " JPMORGAN ",
            " GOLDMAN SACHS ",
            " STATE STREET ",
        )
    ) and any(
        vehicle in padded_name
        for vehicle in (
            " FUND ",
            " FUNDS ",
            " TRUST ",
            " PORTFOLIO ",
            " PORTFOLIOS ",
            " SHARES ",
            " SERIES ",
            " INDEX ",
            " MUNICIPAL ",
            " TREASURY ",
            " INCOME ",
            " BOND ",
        )
    ):
        # Prevent false positive on operating company parent names (e.g. "BLACKROCK INC", "WISDOMTREE INC", "INVESCO LTD")
        if not any(
            corp_suffix in padded_name
            for corp_suffix in (
                " INC ",
                " CORP ",
                " CORPORATION ",
                " LTD ",
                " LIMITED ",
                " PLC ",
                " CO ",
                " COMPANY ",
                " GROUP ",
                " HOLDINGS ",
                " BANCORP ",
            )
        ):
            return "ETF"

    return None


def is_excluded_non_equity_instrument(
    symbol: Optional[str] = None,
    name: Optional[str] = None,
    asset_class: Optional[str] = None,
    security_type: Optional[str] = None,
) -> bool:
    """
    Returns `True` if the candidate security is an ETF, Money Market Fund, or
    Bond / Fixed-Income Fund that must be excluded at the Data Ingestion stage.
    """
    return (
        classify_excluded_instrument(
            symbol=symbol,
            name=name,
            asset_class=asset_class,
            security_type=security_type,
        )
        is not None
    )


class YFinanceMarketDataProvider(MarketDataProvider):
    """
    Production Yahoo Finance market data provider featuring:
    - Chunked batch downloading (`settings.yfinance_batch_size`) with SLA-optimized
      inter-batch jitter (`0.15s - 0.35s`).
    - Exponential backoff retry loops.
    - Point-in-Time (PiT) date boundary truncation and OHLCV bar sanity checks.
    - Dynamic live web constituent resolution (StockAnalysis live `IWM` ETF holdings table for
      `RUT_2000` with zero local CSV fallback; Wikipedia HTML tables for `SP_400` and `SP_500`).
    - Ingestion-stage hygiene filtering excluding ETFs, money market funds, and bond/fixed-income funds.
    """

    provider_name: str = "yfinance"
    WIKIPEDIA_SP500_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"
    WIKIPEDIA_SP400_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_400_companies"
    STOCKANALYSIS_IWM_HOLDINGS_URL = "https://stockanalysis.com/etf/iwm/holdings/"
    STOCKANALYSIS_IWM_DATA_URL = "https://stockanalysis.com/etf/iwm/holdings/__data.json"
    ISHARES_IWM_HOLDINGS_CSV_URL = (
        "https://www.ishares.com/us/products/239710/ishares-russell-2000-etf/latest-holdings.csv"
    )
    MIN_RUT_2000_CONSTITUENTS: int = 1500
    HTTP_USER_AGENT = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    )

    FORBIDDEN_TICKER_TOKENS: Set[str] = {
        "-",
        "--",
        "USD",
        "MARGIN",
        "CASH",
        "FUTURES",
        "SWAP",
        "N/A",
        "NAN",
        "NONE",
    }

    _SPACE_SHARE_CLASS_RE = re.compile(r"^([A-Z]{1,4})\s+([A-Z])$")

    def __init__(self, settings: Optional[SystemSettings] = None) -> None:
        self.settings: SystemSettings = settings or get_settings()
        self._stockanalysis_iwm_cache: Optional[List[ETFConstituentHolding]] = None

    @classmethod
    def classify_excluded_instrument(
        cls,
        symbol: Optional[str] = None,
        name: Optional[str] = None,
        asset_class: Optional[str] = None,
        security_type: Optional[str] = None,
    ) -> Optional[str]:
        return classify_excluded_instrument(
            symbol=symbol,
            name=name,
            asset_class=asset_class,
            security_type=security_type,
        )

    @classmethod
    def is_excluded_non_equity_instrument(
        cls,
        symbol: Optional[str] = None,
        name: Optional[str] = None,
        asset_class: Optional[str] = None,
        security_type: Optional[str] = None,
    ) -> bool:
        return is_excluded_non_equity_instrument(
            symbol=symbol,
            name=name,
            asset_class=asset_class,
            security_type=security_type,
        )

    @classmethod
    def _normalize_symbol(cls, symbol: str) -> str:
        """
        Normalizes an equity ticker symbol for Alpaca, Yahoo Finance, and SIRIX compatibility:
        - Strips whitespace and leading `$` prefixes (as emitted by StockAnalysis JSON payloads).
        - Converts space-separated single-letter share classes (`MOG A` -> `MOG-A`, as emitted by iShares CSV).
        - Converts share-class separators `.` and `/` to `-` (e.g., `$MOG.A` -> `MOG-A`, `BRK.B` -> `BRK-B`).
        """
        cleaned = symbol.strip().lstrip("$").upper()
        space_match = cls._SPACE_SHARE_CLASS_RE.match(cleaned)
        if space_match:
            cleaned = f"{space_match.group(1)}-{space_match.group(2)}"
        return cleaned.replace(".", "-").replace("/", "-")

    @classmethod
    def _is_valid_equity_symbol(cls, raw_symbol: str) -> bool:
        """
        Validates that a raw ticker string represents a legitimate US equity symbol:
        - Non-empty, no internal spaces (other than single-letter share classes like `MOG A`),
          no exchange colon prefixes (e.g., `OTCPK:`), starts with a letter, not digits-only
        - Not in FORBIDDEN_TICKER_TOKENS ('-', 'USD', 'MARGIN', 'N/A', etc.)
        - Length <= 6 characters after stripping leading `$`
        - Alphanumeric (allowing hyphen for share classes like `MOG-A` / `BRK-B`)
        """
        s = raw_symbol.strip().lstrip("$").upper()
        space_match = cls._SPACE_SHARE_CLASS_RE.match(s)
        if space_match:
            s = f"{space_match.group(1)}-{space_match.group(2)}"
        if not s or " " in s or ":" in s or len(s) > 6:
            return False
        if s in cls.FORBIDDEN_TICKER_TOKENS or s.isdigit():
            return False
        if "USD" in s or "MARGIN" in s:
            return False
        normalized = cls._normalize_symbol(s)
        if not normalized or not normalized[0].isalpha():
            return False
        if normalized.startswith("-") or normalized.endswith("-"):
            return False
        alnum_part = normalized.replace("-", "")
        return bool(alnum_part) and alnum_part.isalnum()

    @staticmethod
    def _deduplicate_preserving_order(symbols: Sequence[str]) -> List[str]:
        return list(dict.fromkeys(symbols))

    def _sanitize_ohlcv_frame(
        self,
        ticker: str,
        df: pd.DataFrame,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
    ) -> Optional[pd.DataFrame]:
        """
        Enforces strict OHLCV structural and Point-in-Time invariants:
        - Columns exact: ["Open", "High", "Low", "Close", "Volume"]
        - Timezone-naive UTC date-normalized DatetimeIndex, sorted ascending, unique
        - High >= Low, High >= Open, High >= Close, Low <= Open, Low <= Close
        - Close > 0, Open > 0, Low > 0, Volume >= 0
        - Returns None if fewer than 5 valid trading bars remain.
        """
        if df is None or not isinstance(df, pd.DataFrame) or df.empty:
            return None

        working = df.copy()

        col_map: Dict[str, str] = {}
        lower_lookup = {c.lower(): c for c in CANONICAL_OHLCV_COLS}
        for col in working.columns:
            col_lower = str(col).strip().lower()
            if col_lower in lower_lookup:
                col_map[col] = lower_lookup[col_lower]
        if col_map:
            working = working.rename(columns=col_map)

        if any(c not in working.columns for c in CANONICAL_OHLCV_COLS):
            return None

        working = working.loc[:, list(CANONICAL_OHLCV_COLS)].copy()

        try:
            dt_idx = pd.to_datetime(working.index)
        except Exception:
            return None

        if not isinstance(dt_idx, pd.DatetimeIndex):
            return None

        if dt_idx.tz is not None:
            dt_idx = dt_idx.tz_convert("UTC").tz_localize(None)

        working.index = dt_idx.normalize()
        working.index.name = "Date"

        working = working.loc[~working.index.isna()]
        if working.index.has_duplicates:
            working = working[~working.index.duplicated(keep="last")]
        working = working.sort_index(ascending=True)

        if start_date is not None:
            working = working.loc[working.index >= pd.Timestamp(start_date)]
        if end_date is not None:
            working = working.loc[working.index <= pd.Timestamp(end_date)]

        if working.empty:
            return None

        for col in CANONICAL_OHLCV_COLS:
            working[col] = pd.to_numeric(working[col], errors="coerce")

        working = working.replace([np.inf, -np.inf], np.nan).dropna(
            subset=list(CANONICAL_OHLCV_COLS)
        )
        if working.empty:
            return None

        working = working.astype(np.float64)

        sanity_mask = (
            (working["Close"] > 0.0)
            & (working["Open"] > 0.0)
            & (working["High"] > 0.0)
            & (working["Low"] > 0.0)
            & (working["Volume"] >= 0.0)
            & (working["High"] >= working["Low"])
            & (working["High"] >= working["Open"])
            & (working["High"] >= working["Close"])
            & (working["Low"] <= working["Open"])
            & (working["Low"] <= working["Close"])
        )
        working = working.loc[sanity_mask].copy()

        if len(working) < 5:
            logger.debug(
                f"Ticker '{ticker}' discarded by sanity check: only {len(working)} valid bars (< 5 required)."
            )
            return None

        return working

    def _extract_ticker_frames_from_yf_download(
        self,
        raw_df: pd.DataFrame,
        batch_tickers: List[str],
        start_date: date,
        end_date: date,
    ) -> Dict[str, pd.DataFrame]:
        """
        Normalizes both single-ticker and multi-ticker `yfinance.download` DataFrames
        into clean per-ticker DataFrames keyed by ticker symbol.
        """
        extracted: Dict[str, pd.DataFrame] = {}
        if raw_df is None or raw_df.empty:
            return extracted

        if isinstance(raw_df.columns, pd.MultiIndex):
            level_0_values = {str(v).upper() for v in raw_df.columns.get_level_values(0)}
            level_1_values = {str(v).upper() for v in raw_df.columns.get_level_values(1)}

            for ticker in batch_tickers:
                ticker_upper = ticker.upper()
                sub_df: Optional[pd.DataFrame] = None

                if ticker_upper in level_0_values:
                    sub_df = raw_df[ticker].copy()
                elif ticker_upper in level_1_values:
                    sub_df = raw_df.xs(ticker, axis=1, level=1).copy()

                if sub_df is not None:
                    clean_df = self._sanitize_ohlcv_frame(
                        ticker=ticker_upper,
                        df=sub_df,
                        start_date=start_date,
                        end_date=end_date,
                    )
                    if clean_df is not None:
                        extracted[ticker_upper] = clean_df
        else:
            if len(batch_tickers) == 1:
                only_ticker = batch_tickers[0].upper()
                clean_df = self._sanitize_ohlcv_frame(
                    ticker=only_ticker,
                    df=raw_df,
                    start_date=start_date,
                    end_date=end_date,
                )
                if clean_df is not None:
                    extracted[only_ticker] = clean_df

        return extracted

    def fetch_daily_ohlcv_batch(
        self,
        tickers: Sequence[str],
        start_date: date,
        end_date: date,
    ) -> Dict[str, pd.DataFrame]:
        """
        Downloads daily adjusted OHLCV data in chunks of `settings.yfinance_batch_size` (default 50)
        with SLA-optimized inter-batch sleep jitter (`random.uniform(0.15, 0.35)` seconds) and
        exponential backoff retries (`settings.yfinance_max_retries`).
        """
        if start_date > end_date:
            raise DataIngestionError(
                f"Invalid date range: start_date ({start_date}) > end_date ({end_date})."
            )

        normalized_tickers = self._deduplicate_preserving_order(
            [self._normalize_symbol(t) for t in tickers if t and t.strip()]
        )
        if not normalized_tickers:
            return {}

        batch_size = max(1, self.settings.yfinance_batch_size)
        max_retries = max(1, self.settings.yfinance_max_retries)
        base_backoff = self.settings.yfinance_base_backoff_sec

        # yfinance `end` is exclusive; add 1 calendar day to include `end_date` EOD bar
        yf_end_exclusive = end_date + timedelta(days=1)

        batches: List[List[str]] = [
            normalized_tickers[i : i + batch_size]
            for i in range(0, len(normalized_tickers), batch_size)
        ]

        results: Dict[str, pd.DataFrame] = {}

        for batch_idx, batch in enumerate(batches):
            if batch_idx > 0:
                time.sleep(random.uniform(0.15, 0.35))

            batch_success = False
            last_error: Optional[Exception] = None

            for attempt in range(max_retries):
                try:
                    raw_df = yf.download(
                        tickers=batch,
                        start=start_date.isoformat(),
                        end=yf_end_exclusive.isoformat(),
                        interval="1d",
                        auto_adjust=True,
                        group_by="ticker",
                        threads=True,
                        progress=False,
                    )
                    batch_frames = self._extract_ticker_frames_from_yf_download(
                        raw_df=raw_df,
                        batch_tickers=batch,
                        start_date=start_date,
                        end_date=end_date,
                    )
                    results.update(batch_frames)
                    batch_success = True
                    break
                except Exception as exc:
                    last_error = exc
                    delay = base_backoff * (2**attempt) + random.uniform(0.0, 0.35)
                    logger.warning(
                        f"yfinance batch {batch_idx + 1}/{len(batches)} failed on attempt "
                        f"{attempt + 1}/{max_retries}: {exc}. Retrying in {delay:.2f}s..."
                    )
                    if attempt < max_retries - 1:
                        time.sleep(delay)

            if not batch_success and last_error is not None:
                raise DataIngestionError(
                    f"Exhausted {max_retries} retries fetching OHLCV batch {batch_idx + 1}/{len(batches)}: {last_error}"
                ) from last_error

        return results

    @staticmethod
    def _is_iwm_small_cap_index(index_config: IndexConfigSchema) -> bool:
        index_id = index_config.index_id.strip().upper()
        return index_id in ("RUT_2000", "RUT", "IWM") or index_config.tier == IndexTier.SMALL_CAP

    def fetch_index_constituents(self, index_config: IndexConfigSchema) -> List[str]:
        """
        Resolves constituent tickers for `index_config.index_id`:
        - `RUT_2000` / `IWM` (Small-Cap): Fetches live holdings from StockAnalysis with
          automatic live secondary fallback to the official iShares IWM CSV holdings endpoint
          (`ISHARES_IWM_HOLDINGS_CSV_URL`) whenever StockAnalysis is blocked, unreachable, or
          returns a truncated/paginated table (< `MIN_RUT_2000_CONSTITUENTS`). Enforces a hard
          minimum constituent count (`>= 1500`) and never reads or falls back to a local CSV file.
        - `SP_400` / `SP_500`: Fetches live Wikipedia constituent tables, with optional local
          fallback only for non-IWM indices when Wikipedia is unreachable.
        """
        index_id = index_config.index_id.strip().upper()

        if self._is_iwm_small_cap_index(index_config):
            holdings = self.fetch_iwm_holdings_from_stockanalysis(
                min_constituents=self.MIN_RUT_2000_CONSTITUENTS,
            )
            live_tickers = self._deduplicate_preserving_order([h.symbol for h in holdings])
            if len(live_tickers) < self.MIN_RUT_2000_CONSTITUENTS:
                error_msg = (
                    f"CRITICAL: Live IWM/RUT_2000 constituent fetch returned only {len(live_tickers)} "
                    f"valid equity symbols for '{index_id}' (minimum required: "
                    f"{self.MIN_RUT_2000_CONSTITUENTS}; local CSV fallback is disabled)."
                )
                logger.error(error_msg)
                raise DataIngestionError(error_msg)
            logger.info(
                f"Loaded {len(live_tickers)} live constituents for '{index_id}' "
                f"(minimum threshold {self.MIN_RUT_2000_CONSTITUENTS} verified)."
            )
            return live_tickers

        try:
            if index_id in ("SP_400", "MID", "MDY") or index_config.tier == IndexTier.MID_CAP:
                live_tickers = self._fetch_wikipedia_table_tickers(
                    self.WIKIPEDIA_SP400_URL, "Symbol"
                )
                logger.info(
                    f"Loaded {len(live_tickers)} live constituents for '{index_id}' from Wikipedia S&P 400 table."
                )
                return live_tickers

            if index_id in ("SP_500", "SPX", "SPY") or index_config.tier == IndexTier.LARGE_CAP:
                live_tickers = self._fetch_wikipedia_table_tickers(
                    self.WIKIPEDIA_SP500_URL, "Symbol"
                )
                logger.info(
                    f"Loaded {len(live_tickers)} live constituents for '{index_id}' from Wikipedia S&P 500 table."
                )
                return live_tickers

            raise DataIngestionError(
                f"Unrecognized index_id '{index_id}' and tier '{index_config.tier}' for live HTTP fetch."
            )
        except Exception as live_exc:
            logger.warning(
                f"Live HTTP constituent fetch for index '{index_id}' failed ({live_exc}). "
                "Searching for local fallback file..."
            )

        fallback_tickers = self._load_local_fallback_constituents(index_config)
        if fallback_tickers:
            return fallback_tickers

        error_msg = (
            f"CRITICAL: Live constituent fetch failed for index '{index_id}' and no valid local "
            f"fallback file was found under '{self.settings.base_dir / 'config'}'."
        )
        logger.error(error_msg)
        raise DataIngestionError(error_msg)

    def _load_local_fallback_constituents(self, index_config: IndexConfigSchema) -> List[str]:
        """
        Searches for local constituent fallback files under `config/constituents/` and `config/`
        strictly for non-IWM indices (`SP_400`, `SP_500`). Local CSV fallback is explicitly
        disabled for `IWM` / `RUT_2000`.
        """
        if self._is_iwm_small_cap_index(index_config):
            raise DataIngestionError(
                f"Local CSV fallback is disabled for '{index_config.index_id}'; "
                "IWM holdings must be retrieved live from StockAnalysis."
            )

        index_id = index_config.index_id.strip().upper()
        alias_prefix = index_id.split("_")[0]
        tier_alias = "MID" if index_config.tier == IndexTier.MID_CAP else "SPX"
        base_dir = self.settings.base_dir

        csv_candidates: List[Path] = [
            base_dir / "config" / "constituents" / f"{index_id}.csv",
            base_dir / "config" / "constituents" / f"{alias_prefix}.csv",
            base_dir / "config" / "constituents" / f"{tier_alias}.csv",
        ]
        for csv_path in csv_candidates:
            if csv_path.is_file():
                try:
                    df_csv = pd.read_csv(csv_path)
                    if not df_csv.empty:
                        cols_lower = {str(c).strip().lower(): c for c in df_csv.columns}
                        col_name = (
                            cols_lower["ticker"]
                            if "ticker" in cols_lower
                            else (
                                cols_lower["symbol"]
                                if "symbol" in cols_lower
                                else str(df_csv.columns[0])
                            )
                        )
                        name_col = next(
                            (
                                cols_lower[k]
                                for k in ("name", "security", "company", "description")
                                if k in cols_lower
                            ),
                            None,
                        )
                        asset_class_col = next(
                            (
                                cols_lower[k]
                                for k in ("asset_class", "asset class", "assetclass", "class")
                                if k in cols_lower
                            ),
                            None,
                        )
                        sec_type_col = next(
                            (
                                cols_lower[k]
                                for k in (
                                    "security_type",
                                    "security type",
                                    "type",
                                    "instrument_type",
                                    "category",
                                    "sector",
                                )
                                if k in cols_lower
                            ),
                            None,
                        )
                        raw_symbols: List[str] = []
                        for _, rec in df_csv.iterrows():
                            raw_val = rec.get(col_name)
                            if raw_val is None or pd.isna(raw_val):
                                continue
                            raw_str = str(raw_val).strip()
                            if not self._is_valid_equity_symbol(raw_str):
                                continue
                            norm_sym = self._normalize_symbol(raw_str)
                            row_name = rec.get(name_col) if name_col is not None else None
                            row_asset_class = (
                                rec.get(asset_class_col) if asset_class_col is not None else None
                            )
                            row_sec_type = (
                                rec.get(sec_type_col) if sec_type_col is not None else None
                            )
                            if self.is_excluded_non_equity_instrument(
                                symbol=norm_sym,
                                name=row_name,
                                asset_class=row_asset_class,
                                security_type=row_sec_type,
                            ):
                                continue
                            raw_symbols.append(norm_sym)
                        tickers = self._deduplicate_preserving_order(raw_symbols)
                        if tickers:
                            logger.info(
                                f"Loaded {len(tickers)} fallback constituents for '{index_id}' from {csv_path}."
                            )
                            return tickers
                except Exception as csv_exc:
                    logger.warning(f"Failed reading local fallback CSV {csv_path}: {csv_exc}")

        txt_candidates: List[Path] = [
            base_dir / "config" / f"constituents_{index_id.lower()}.txt",
            base_dir / "config" / f"constituents_{alias_prefix.lower()}.txt",
            base_dir / "config" / "constituents" / f"{index_id.lower()}.txt",
            base_dir / "config" / "constituents" / f"{alias_prefix.lower()}.txt",
        ]
        for txt_path in txt_candidates:
            if txt_path.is_file():
                try:
                    raw_lines = txt_path.read_text(encoding="utf-8").splitlines()
                    tickers = self._deduplicate_preserving_order(
                        [
                            self._normalize_symbol(line)
                            for line in raw_lines
                            if line.strip()
                            and not line.strip().startswith("#")
                            and self._is_valid_equity_symbol(line)
                            and not self.is_excluded_non_equity_instrument(
                                symbol=self._normalize_symbol(line)
                            )
                        ]
                    )
                    if tickers:
                        logger.info(
                            f"Loaded {len(tickers)} fallback constituents for '{index_id}' from {txt_path}."
                        )
                        return tickers
                except Exception as txt_exc:
                    logger.warning(f"Failed reading local fallback TXT {txt_path}: {txt_exc}")

        return []

    @staticmethod
    def _parse_numeric_field(raw_val: Any) -> Optional[float]:
        """Parses formatted numeric values such as `0.53%`, `$264.06`, `1,513,486`, or floats."""
        if raw_val is None or isinstance(raw_val, bool):
            return None
        if isinstance(raw_val, (int, float)):
            if np.isnan(raw_val) or np.isinf(raw_val):
                return None
            return float(raw_val)
        cleaned = (
            str(raw_val)
            .strip()
            .replace(",", "")
            .replace("%", "")
            .replace("$", "")
            .strip()
        )
        if not cleaned or cleaned in ("-", "--", "N/A", "n/a", "nan", "None"):
            return None
        try:
            parsed = float(cleaned)
            return None if (np.isnan(parsed) or np.isinf(parsed)) else parsed
        except ValueError:
            return None

    @classmethod
    def _decode_sveltekit_devalue(cls, pool: Sequence[Any], value: Any, depth: int = 0) -> Any:
        """
        Recursively resolves SvelteKit `__data.json` devalue index-encoded structures
        into plain Python dicts, lists, and primitives.
        """
        if depth > 25:
            return None
        resolved = value
        if isinstance(value, int):
            if value < 0 or value >= len(pool):
                return None
            resolved = pool[value]
        if isinstance(resolved, list):
            return [cls._decode_sveltekit_devalue(pool, item, depth + 1) for item in resolved]
        if isinstance(resolved, dict):
            return {
                str(k): cls._decode_sveltekit_devalue(pool, v, depth + 1)
                for k, v in resolved.items()
            }
        return resolved

    @classmethod
    def _parse_stockanalysis_data_json(cls, payload: Dict[str, Any]) -> List[ETFConstituentHolding]:
        """
        Extracts and normalizes `IWM` holdings records from StockAnalysis's SvelteKit
        `https://stockanalysis.com/etf/iwm/holdings/__data.json` response.
        """
        nodes = payload.get("nodes")
        if not isinstance(nodes, list):
            raise DataIngestionError("StockAnalysis __data.json missing top-level 'nodes' list.")

        raw_rows: Optional[List[Dict[str, Any]]] = None
        for node in nodes:
            if not isinstance(node, dict):
                continue
            data_pool = node.get("data")
            if not isinstance(data_pool, list) or not data_pool:
                continue
            decoded_root = cls._decode_sveltekit_devalue(data_pool, 0)
            if not isinstance(decoded_root, dict):
                continue
            holdings_table = decoded_root.get("holdingsTable")
            if isinstance(holdings_table, dict) and isinstance(holdings_table.get("data"), list):
                raw_rows = holdings_table["data"]
                break
            if isinstance(holdings_table, list):
                raw_rows = holdings_table
                break

        if not raw_rows:
            raise DataIngestionError(
                "StockAnalysis __data.json did not contain a populated 'holdingsTable.data' array."
            )

        holdings: List[ETFConstituentHolding] = []
        seen_symbols: Set[str] = set()
        for row in raw_rows:
            if not isinstance(row, dict):
                continue
            raw_symbol = str(row.get("s") or row.get("symbol") or row.get("ticker") or "").strip()
            if not cls._is_valid_equity_symbol(raw_symbol):
                continue
            normalized_symbol = cls._normalize_symbol(raw_symbol)
            if normalized_symbol in seen_symbols:
                continue
            raw_name = _clean_optional_metadata_str(row.get("n") or row.get("name"))
            raw_asset_class = _clean_optional_metadata_str(
                row.get("assetClass") or row.get("asset_class") or row.get("class")
            )
            raw_sec_type = _clean_optional_metadata_str(
                row.get("type") or row.get("securityType") or row.get("security_type")
            )
            if cls.is_excluded_non_equity_instrument(
                symbol=normalized_symbol,
                name=raw_name,
                asset_class=raw_asset_class,
                security_type=raw_sec_type,
            ):
                continue
            seen_symbols.add(normalized_symbol)

            rank_num = cls._parse_numeric_field(row.get("no"))
            weight_pct = cls._parse_numeric_field(row.get("holdingWeight") or row.get("weight"))
            shares = cls._parse_numeric_field(row.get("holdingShares") or row.get("shares"))
            price = cls._parse_numeric_field(row.get("price"))
            market_value = (
                round(shares * price, 2)
                if (shares is not None and price is not None)
                else cls._parse_numeric_field(row.get("marketValue"))
            )
            holdings.append(
                ETFConstituentHolding(
                    symbol=normalized_symbol,
                    name=raw_name,
                    rank=int(rank_num) if rank_num is not None else None,
                    weight_pct=weight_pct,
                    shares=shares,
                    price=price,
                    market_value=market_value,
                )
            )

        if not holdings:
            raise DataIngestionError(
                "StockAnalysis __data.json parsed 0 valid equity holdings after symbol validation."
            )
        return holdings

    @classmethod
    def _parse_stockanalysis_holdings_html(cls, html_text: str) -> List[ETFConstituentHolding]:
        """
        Extracts and normalizes `IWM` holdings records from the HTML holdings table at
        `https://stockanalysis.com/etf/iwm/holdings/` using pandas `read_html` with a
        stdlib `HTMLParser` fallback.
        """
        candidate_rows: List[Dict[str, Any]] = []

        try:
            tables = pd.read_html(StringIO(html_text))
            for tbl in tables:
                cols_lower = {str(c).strip().lower(): c for c in tbl.columns}
                symbol_col = next(
                    (
                        cols_lower[key]
                        for key in ("symbol", "ticker", "ticker symbol")
                        if key in cols_lower
                    ),
                    None,
                )
                if symbol_col is None:
                    continue
                name_col = cols_lower.get("name")
                rank_col = cols_lower.get("no.") or cols_lower.get("no")
                weight_col = next(
                    (cols_lower[k] for k in cols_lower if "weight" in k),
                    None,
                )
                shares_col = next(
                    (cols_lower[k] for k in cols_lower if "shares" in k),
                    None,
                )
                price_col = next(
                    (cols_lower[k] for k in cols_lower if "price" in k),
                    None,
                )
                for _, rec in tbl.iterrows():
                    candidate_rows.append(
                        {
                            "symbol": rec.get(symbol_col),
                            "name": rec.get(name_col) if name_col is not None else "",
                            "rank": rec.get(rank_col) if rank_col is not None else None,
                            "weight": rec.get(weight_col) if weight_col is not None else None,
                            "shares": rec.get(shares_col) if shares_col is not None else None,
                            "price": rec.get(price_col) if price_col is not None else None,
                        }
                    )
                if candidate_rows:
                    break
        except Exception as pd_exc:
            logger.debug(
                f"pandas.read_html fallback to stdlib HTMLParser for StockAnalysis HTML: {pd_exc}"
            )

        if not candidate_rows:
            extractor = _HTMLTableExtractor()
            extractor.feed(html_text)
            for table in extractor.tables:
                if len(table) < 2:
                    continue
                headers = [h.strip().lower() for h in table[0]]
                symbol_idx = next(
                    (
                        idx
                        for idx, h in enumerate(headers)
                        if h in ("symbol", "ticker", "ticker symbol")
                    ),
                    None,
                )
                if symbol_idx is None:
                    continue
                name_idx = next((idx for idx, h in enumerate(headers) if "name" in h), None)
                rank_idx = next((idx for idx, h in enumerate(headers) if h in ("no.", "no")), None)
                weight_idx = next((idx for idx, h in enumerate(headers) if "weight" in h), None)
                shares_idx = next((idx for idx, h in enumerate(headers) if "shares" in h), None)
                price_idx = next((idx for idx, h in enumerate(headers) if "price" in h), None)

                for raw_cells in table[1:]:
                    if symbol_idx >= len(raw_cells):
                        continue
                    candidate_rows.append(
                        {
                            "symbol": raw_cells[symbol_idx],
                            "name": raw_cells[name_idx] if (name_idx is not None and name_idx < len(raw_cells)) else "",
                            "rank": raw_cells[rank_idx] if (rank_idx is not None and rank_idx < len(raw_cells)) else None,
                            "weight": raw_cells[weight_idx] if (weight_idx is not None and weight_idx < len(raw_cells)) else None,
                            "shares": raw_cells[shares_idx] if (shares_idx is not None and shares_idx < len(raw_cells)) else None,
                            "price": raw_cells[price_idx] if (price_idx is not None and price_idx < len(raw_cells)) else None,
                        }
                    )
                if candidate_rows:
                    break

        holdings: List[ETFConstituentHolding] = []
        seen_symbols: Set[str] = set()
        for row in candidate_rows:
            raw_symbol = str(row.get("symbol") or "").strip()
            if not cls._is_valid_equity_symbol(raw_symbol):
                continue
            normalized_symbol = cls._normalize_symbol(raw_symbol)
            if normalized_symbol in seen_symbols:
                continue
            raw_name = _clean_optional_metadata_str(row.get("name"))
            if cls.is_excluded_non_equity_instrument(
                symbol=normalized_symbol,
                name=raw_name,
            ):
                continue
            seen_symbols.add(normalized_symbol)

            rank_num = cls._parse_numeric_field(row.get("rank"))
            weight_pct = cls._parse_numeric_field(row.get("weight"))
            shares = cls._parse_numeric_field(row.get("shares"))
            price = cls._parse_numeric_field(row.get("price"))
            market_value = (
                round(shares * price, 2) if (shares is not None and price is not None) else None
            )
            holdings.append(
                ETFConstituentHolding(
                    symbol=normalized_symbol,
                    name=raw_name,
                    rank=int(rank_num) if rank_num is not None else None,
                    weight_pct=weight_pct,
                    shares=shares,
                    price=price,
                    market_value=market_value,
                )
            )

        if not holdings:
            raise DataIngestionError(
                "StockAnalysis IWM HTML holdings page parsed 0 valid equity holdings."
            )
        return holdings

    def _http_get_with_retry(
        self,
        url: str,
        headers: Dict[str, str],
        timeout_sec: float = 20.0,
        max_retries: Optional[int] = None,
        base_backoff_sec: Optional[float] = None,
    ) -> httpx.Response:
        """Executes an HTTP GET with exponential backoff + jitter for transient network/429/5xx failures."""
        attempts = max(1, int(max_retries if max_retries is not None else min(3, self.settings.yfinance_max_retries)))
        backoff = float(base_backoff_sec if base_backoff_sec is not None else min(1.0, self.settings.yfinance_base_backoff_sec))
        last_exc: Optional[Exception] = None

        with httpx.Client(timeout=timeout_sec, follow_redirects=True, headers=headers) as client:
            for attempt in range(attempts):
                try:
                    response = client.get(url)
                    if response.status_code in (429, 500, 502, 503, 504):
                        raise httpx.HTTPStatusError(
                            f"Transient HTTP {response.status_code} from {url}",
                            request=response.request,
                            response=response,
                        )
                    response.raise_for_status()
                    return response
                except Exception as exc:
                    last_exc = exc
                    if attempt < attempts - 1:
                        sleep_sec = backoff * (2**attempt) + random.uniform(0.0, 0.25)
                        logger.warning(
                            f"HTTP GET {url} failed on attempt {attempt + 1}/{attempts} ({exc}); "
                            f"retrying in {sleep_sec:.2f}s..."
                        )
                        time.sleep(sleep_sec)

        raise DataIngestionError(
            f"HTTP GET failed for '{url}' after {attempts} attempt(s): {last_exc}"
        ) from last_exc

    @classmethod
    def _parse_ishares_holdings_csv(cls, csv_text: str) -> List[ETFConstituentHolding]:
        """
        Parses the official iShares IWM CSV holdings download
        (`https://www.ishares.com/us/products/239710/ishares-russell-2000-etf/latest-holdings.csv`),
        skipping the BlackRock metadata preamble, filtering strictly to `Asset Class == "Equity"`,
        normalizing space-separated share classes (`MOG A` -> `MOG-A`), and excluding cash,
        ETFs, money market funds, bond funds, futures, CUSIPs, and trailing legal disclaimers.
        """
        cleaned_text = csv_text.lstrip("\ufeff")
        head_sample = cleaned_text[:512].lstrip().lower()
        if head_sample.startswith("<!doctype html") or head_sample.startswith("<html"):
            raise DataIngestionError(
                "Official iShares IWM holdings endpoint returned an HTML page instead of CSV."
            )

        lines = cleaned_text.splitlines()
        header_idx: Optional[int] = None
        for idx, line in enumerate(lines[:40]):
            stripped = line.strip()
            if stripped.startswith("Ticker,") or stripped.startswith('"Ticker",'):
                header_idx = idx
                break

        if header_idx is None:
            raise DataIngestionError(
                "Official iShares IWM CSV response missing canonical 'Ticker,...' header row."
            )

        reader = csv.DictReader(StringIO("\n".join(lines[header_idx:])))
        holdings: List[ETFConstituentHolding] = []
        seen_symbols: Set[str] = set()
        rank_counter = 0

        for row in reader:
            if not isinstance(row, dict):
                continue
            asset_class = str(row.get("Asset Class") or "").strip().lower()
            if asset_class and asset_class != "equity":
                continue

            raw_symbol = str(row.get("Ticker") or "").strip()
            if not cls._is_valid_equity_symbol(raw_symbol):
                continue

            # If Asset Class column exists in the CSV, require it to be explicitly "equity"
            # so trailing disclaimer paragraphs with no Asset Class are always skipped.
            if "Asset Class" in row and asset_class != "equity":
                continue

            normalized_symbol = cls._normalize_symbol(raw_symbol)
            if normalized_symbol in seen_symbols:
                continue

            raw_name = _clean_optional_metadata_str(row.get("Name"))
            raw_sector = _clean_optional_metadata_str(row.get("Sector") or row.get("Type"))
            if cls.is_excluded_non_equity_instrument(
                symbol=normalized_symbol,
                name=raw_name,
                asset_class=asset_class,
                security_type=raw_sector,
            ):
                continue

            seen_symbols.add(normalized_symbol)
            rank_counter += 1

            weight_pct = cls._parse_numeric_field(row.get("Weight (%)") or row.get("Weight"))
            shares = cls._parse_numeric_field(row.get("Quantity") or row.get("Shares"))
            price = cls._parse_numeric_field(row.get("Price"))
            market_value = cls._parse_numeric_field(row.get("Market Value"))
            if market_value is None and shares is not None and price is not None:
                market_value = round(shares * price, 2)

            holdings.append(
                ETFConstituentHolding(
                    symbol=normalized_symbol,
                    name=raw_name,
                    rank=rank_counter,
                    weight_pct=weight_pct,
                    shares=shares,
                    price=price,
                    market_value=market_value,
                )
            )

        if not holdings:
            raise DataIngestionError(
                "Official iShares IWM CSV parsed 0 valid equity holdings."
            )
        return holdings

    def fetch_iwm_holdings_from_stockanalysis(
        self,
        force_refresh: bool = False,
        min_constituents: Optional[int] = None,
    ) -> List[ETFConstituentHolding]:
        """
        Live-fetches full `IWM` (Russell 2000) equity holdings with zero local CSV lookup:
        1. Primary: StockAnalysis SvelteKit structured payload (`STOCKANALYSIS_IWM_DATA_URL`).
        2. Primary HTML fallback: StockAnalysis HTML holdings table (`STOCKANALYSIS_IWM_HOLDINGS_URL`).
        3. Official Secondary Fallback: iShares official IWM CSV holdings endpoint
           (`ISHARES_IWM_HOLDINGS_CSV_URL`) whenever StockAnalysis is blocked, unreachable,
           or returns a truncated/paginated table (< `min_constituents`, default 1,500).
        Caches validated holdings in memory for the current run unless `force_refresh=True`.
        Raises `DataIngestionError` loudly if all live endpoints fail or yield fewer than
        `min_constituents` valid equity tickers.
        """
        required_min = (
            self.MIN_RUT_2000_CONSTITUENTS
            if min_constituents is None
            else max(1, int(min_constituents))
        )
        if (
            not force_refresh
            and self._stockanalysis_iwm_cache
            and len(self._stockanalysis_iwm_cache) >= required_min
        ):
            return list(self._stockanalysis_iwm_cache)

        errors: List[str] = []

        json_headers = {
            "User-Agent": self.HTTP_USER_AGENT,
            "Accept": "application/json, text/javascript, */*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": self.STOCKANALYSIS_IWM_HOLDINGS_URL,
        }
        try:
            json_resp = self._http_get_with_retry(
                url=self.STOCKANALYSIS_IWM_DATA_URL,
                headers=json_headers,
            )
            payload = json.loads(json_resp.text)
            if not isinstance(payload, dict):
                raise DataIngestionError("StockAnalysis __data.json root payload is not a JSON object.")
            holdings = self._parse_stockanalysis_data_json(payload)
            if len(holdings) >= required_min:
                self._stockanalysis_iwm_cache = list(holdings)
                logger.info(
                    f"Loaded {len(holdings)} live IWM/RUT_2000 holdings from StockAnalysis __data.json."
                )
                return holdings
            trunc_msg = (
                f"StockAnalysis __data.json returned only {len(holdings)} equity holdings "
                f"(< minimum {required_min}; upstream table is paginated/truncated)."
            )
            errors.append(f"__data.json: {trunc_msg}")
            logger.warning(f"{trunc_msg} Trying fallback live endpoints...")
        except Exception as json_exc:
            errors.append(f"__data.json: {json_exc}")
            logger.warning(
                f"StockAnalysis IWM __data.json fetch/parse failed ({json_exc}); "
                "trying live StockAnalysis HTML holdings table..."
            )

        html_headers = {
            "User-Agent": self.HTTP_USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
        try:
            html_resp = self._http_get_with_retry(
                url=self.STOCKANALYSIS_IWM_HOLDINGS_URL,
                headers=html_headers,
            )
            holdings = self._parse_stockanalysis_holdings_html(html_resp.text)
            if len(holdings) >= required_min:
                self._stockanalysis_iwm_cache = list(holdings)
                logger.info(
                    f"Loaded {len(holdings)} live IWM/RUT_2000 holdings from StockAnalysis HTML table."
                )
                return holdings
            trunc_msg = (
                f"StockAnalysis HTML table returned only {len(holdings)} equity holdings "
                f"(< minimum {required_min}; upstream table is paginated/truncated)."
            )
            errors.append(f"html: {trunc_msg}")
            logger.warning(
                f"{trunc_msg} Falling back to official iShares IWM CSV holdings endpoint..."
            )
        except Exception as html_exc:
            errors.append(f"html: {html_exc}")
            logger.warning(
                f"StockAnalysis IWM HTML fetch/parse failed ({html_exc}); "
                "falling back to official iShares IWM CSV holdings endpoint..."
            )

        ishares_headers = {
            "User-Agent": self.HTTP_USER_AGENT,
            "Accept": "text/csv,text/plain,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
        try:
            csv_resp = self._http_get_with_retry(
                url=self.ISHARES_IWM_HOLDINGS_CSV_URL,
                headers=ishares_headers,
                timeout_sec=30.0,
            )
            ishares_holdings = self._parse_ishares_holdings_csv(csv_resp.text)
            if len(ishares_holdings) >= required_min:
                self._stockanalysis_iwm_cache = list(ishares_holdings)
                logger.info(
                    f"Loaded {len(ishares_holdings)} live IWM/RUT_2000 equity constituents "
                    f"from official iShares CSV fallback ({self.ISHARES_IWM_HOLDINGS_CSV_URL})."
                )
                return ishares_holdings
            shortfall_msg = (
                f"Official iShares IWM CSV returned only {len(ishares_holdings)} equity holdings "
                f"(< minimum {required_min})."
            )
            errors.append(f"ishares_csv: {shortfall_msg}")
            logger.error(shortfall_msg)
        except Exception as ishares_exc:
            errors.append(f"ishares_csv: {ishares_exc}")
            logger.error(
                f"Official iShares IWM CSV fallback failed ({ishares_exc})."
            )

        error_msg = (
            "CRITICAL: Live IWM/RUT_2000 holdings retrieval failed to meet minimum threshold "
            f"({required_min} equity tickers) across StockAnalysis and official iShares CSV "
            f"(local CSV fallback is disabled). Diagnostics: {' | '.join(errors)}"
        )
        logger.error(error_msg)
        raise DataIngestionError(error_msg)

    def _fetch_wikipedia_table_tickers(self, url: str, symbol_column: str) -> List[str]:
        headers = {
            "User-Agent": self.HTTP_USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        }
        with httpx.Client(timeout=20.0, follow_redirects=True, headers=headers) as client:
            response = client.get(url)
            response.raise_for_status()
            html_text = response.text

        tables = pd.read_html(StringIO(html_text))
        for tbl in tables:
            cols_map = {str(c).strip().lower(): c for c in tbl.columns}
            name_col = next(
                (
                    cols_map[k]
                    for k in ("security", "company", "name", "security name")
                    if k in cols_map
                ),
                None,
            )
            for target_col in (symbol_column.lower(), "symbol", "ticker", "ticker symbol"):
                if target_col in cols_map:
                    sym_col = cols_map[target_col]
                    extracted_symbols: List[str] = []
                    for _, rec in tbl.iterrows():
                        raw_val = rec.get(sym_col)
                        if raw_val is None or pd.isna(raw_val):
                            continue
                        val_str = str(raw_val).strip()
                        if not self._is_valid_equity_symbol(val_str):
                            continue
                        norm_sym = self._normalize_symbol(val_str)
                        sec_name = rec.get(name_col) if name_col is not None else None
                        if self.is_excluded_non_equity_instrument(
                            symbol=norm_sym,
                            name=sec_name,
                        ):
                            continue
                        extracted_symbols.append(norm_sym)
                    cleaned = self._deduplicate_preserving_order(extracted_symbols)
                    if cleaned:
                        return cleaned

        raise DataIngestionError(f"No valid constituent symbol table found at {url}.")

    def fetch_current_quotes_spread_proxy(self, tickers: Sequence[str]) -> Dict[str, float]:
        """
        Queries `yf.Ticker(t).fast_info` / `.info` for `bid` and `ask` prices,
        computing relative spread `(ask - bid) / ((ask + bid) / 2)`.
        Gracefully returns `0.0` if EOD/after-hours quote fields are zero, missing, or unreachable.
        """
        spreads: Dict[str, float] = {}
        for raw_ticker in tickers:
            ticker = self._normalize_symbol(raw_ticker)
            if not ticker:
                continue

            spread_val = 0.0
            try:
                yf_obj = yf.Ticker(ticker)
                bid = 0.0
                ask = 0.0

                fast_info = getattr(yf_obj, "fast_info", None)
                if fast_info is not None:
                    try:
                        bid = float(fast_info.get("bid", 0.0) or 0.0)
                        ask = float(fast_info.get("ask", 0.0) or 0.0)
                    except Exception:
                        bid, ask = 0.0, 0.0

                if (bid <= 0.0 or ask <= 0.0) and hasattr(yf_obj, "info"):
                    info_dict = yf_obj.info or {}
                    bid = float(info_dict.get("bid", 0.0) or 0.0)
                    ask = float(info_dict.get("ask", 0.0) or 0.0)

                if bid > 0.0 and ask >= bid:
                    mid = 0.5 * (ask + bid)
                    if mid > 0.0:
                        spread_val = round((ask - bid) / mid, 6)
            except Exception as exc:
                logger.debug(f"Spread proxy fallback to 0.0 for '{ticker}': {exc}")
                spread_val = 0.0

            spreads[ticker] = spread_val

        return spreads


# =============================================================================
# 4. POINT-IN-TIME INCREMENTAL INGESTION PIPELINE
# =============================================================================


class DataIngestionPipeline:
    """
    Orchestrates Point-in-Time (PiT) incremental OHLCV synchronization:
    1. Resolves active index rosters + mandatory benchmark ETF tickers.
    2. Applies Pre-Filtering Portfolio Exclusion Gate (while never excluding benchmarks).
    3. Routes tickers into Cold-Start Full Pull (~750 calendar days) vs Delta Rolling Pull (~10 calendar days).
    4. Automatically catches `CorporateActionSplitDetectedError` at `t-1`, purges stale cache,
       and re-hydrates a clean full 500-trading-day history.
    """

    FULL_LOOKBACK_CALENDAR_DAYS = 750
    DELTA_LOOKBACK_CALENDAR_DAYS = 10
    STALE_CACHE_THRESHOLD_DAYS = 15

    def __init__(
        self,
        provider: Optional[MarketDataProvider] = None,
        repository: Optional[MarketDataRepository] = None,
        settings: Optional[SystemSettings] = None,
    ) -> None:
        self.settings: SystemSettings = settings or get_settings()
        self.provider: MarketDataProvider = provider or build_market_data_provider(
            settings=self.settings
        )
        self.repository: MarketDataRepository = repository or ParquetMarketDataRepository(
            settings=self.settings
        )

    def _load_excluded_tickers_denylist(self) -> Set[str]:
        """
        Loads optional operator-managed ticker exclusions (e.g., recently delisted or
        acquired symbols that lag in upstream index tables) from `config/excluded_tickers.txt`.
        """
        denylist_path = self.settings.base_dir / "config" / "excluded_tickers.txt"
        if not denylist_path.is_file():
            return set()

        excluded: Set[str] = set()
        try:
            for raw_line in denylist_path.read_text(encoding="utf-8").splitlines():
                token = raw_line.split("#", 1)[0].strip().upper()
                if token:
                    excluded.add(token.replace(".", "-").replace("/", "-"))
        except OSError as exc:
            logger.warning(f"Unable to read ticker exclusion denylist '{denylist_path}': {exc}")
        return excluded

    def _load_active_universe_cache(self) -> Optional[Dict[str, List[str]]]:
        """
        Loads `data/cache/active_universe.json` if present, supporting both
        `{"SP_400": [...], "RUT_2000": [...]}` and `{ticker: index_id}` JSON layouts.
        """
        candidates = [
            self.settings.base_dir / "data" / "cache" / "active_universe.json",
            Path("data/cache/active_universe.json"),
        ]
        for cache_path in candidates:
            if not cache_path.is_file():
                continue
            try:
                raw_payload = json.loads(cache_path.read_text(encoding="utf-8"))
                normalized = SmartSlidingWindowOrchestrator.normalize_universe_tiers(raw_payload)
                if any(normalized.values()):
                    return normalized
            except Exception as exc:
                logger.warning(f"Failed reading cached active universe '{cache_path}': {exc}")
        return None

    def sync_universe_ohlcv(
        self,
        active_indices: Dict[str, IndexConfigSchema],
        excluded_tickers: Set[str],
        as_of_date: date,
        precomputed_universe: Optional[Dict[str, List[str]]] = None,
    ) -> Dict[str, List[str]]:
        """
        Synchronizes rolling Parquet caches for all eligible constituents and benchmarks up to `as_of_date`.
        Returns a dictionary mapping `index_id -> List[str]` of synced, valid constituent tickers.
        """
        if not active_indices:
            return {}

        denylist_excluded = self._load_excluded_tickers_denylist()
        normalized_excluded = {
            t.strip().upper().replace(".", "-").replace("/", "-")
            for t in excluded_tickers
            if t and t.strip()
        } | denylist_excluded
        if denylist_excluded:
            logger.info(
                f"Applied {len(denylist_excluded)} operator-excluded tickers from config/excluded_tickers.txt."
            )

        benchmark_tickers = {
            cfg.benchmark_ticker.strip().upper()
            for cfg in active_indices.values()
            if cfg.is_active
        }

        cached_universe = (
            SmartSlidingWindowOrchestrator.normalize_universe_tiers(precomputed_universe)
            if precomputed_universe is not None
            else self._load_active_universe_cache()
        )

        index_to_candidate_tickers: Dict[str, List[str]] = {}
        all_required_tickers: Set[str] = set(benchmark_tickers)

        for idx_id, cfg in active_indices.items():
            if not cfg.is_active:
                continue
            if cached_universe is not None and cached_universe.get(idx_id):
                raw_constituents = list(cached_universe[idx_id])
            else:
                raw_constituents = self.provider.fetch_index_constituents(cfg)
            filtered_constituents = [
                t.strip().upper().replace(".", "-").replace("/", "-")
                for t in raw_constituents
                if t.strip()
                and t.strip().upper().replace(".", "-").replace("/", "-") not in normalized_excluded
                and not is_excluded_non_equity_instrument(
                    symbol=t.strip().upper().replace(".", "-").replace("/", "-")
                )
            ]
            deduped_constituents = list(dict.fromkeys(filtered_constituents))
            if not deduped_constituents:
                error_msg = (
                    f"CRITICAL: Active index '{idx_id}' returned 0 eligible constituents "
                    f"(raw={len(raw_constituents)}, excluded={len(normalized_excluded)}). "
                    "Refusing to proceed with an empty index universe."
                )
                logger.error(error_msg)
                raise DataIngestionError(error_msg)
            index_to_candidate_tickers[idx_id] = deduped_constituents
            all_required_tickers.update(deduped_constituents)

        # Categorize into Full Cold-Start vs Delta Rolling-Window buckets
        cold_start_tickers: List[str] = []
        delta_tickers: List[str] = []

        for ticker in sorted(all_required_tickers):
            latest_cached = self.repository.get_latest_cached_date(ticker)
            if (
                latest_cached is None
                or (as_of_date - latest_cached).days > self.STALE_CACHE_THRESHOLD_DAYS
            ):
                cold_start_tickers.append(ticker)
            else:
                delta_tickers.append(ticker)

        synced_tickers: Set[str] = set()

        # 1. Execute Cold-Start Full Pull (~500 trading days / ~750 calendar days)
        if cold_start_tickers:
            full_start = as_of_date - timedelta(days=self.FULL_LOOKBACK_CALENDAR_DAYS)
            logger.info(
                f"Executing full cold-start OHLCV pull ({full_start} -> {as_of_date}) "
                f"for {len(cold_start_tickers)} tickers."
            )
            full_frames = self.provider.fetch_daily_ohlcv_batch(
                tickers=cold_start_tickers,
                start_date=full_start,
                end_date=as_of_date,
            )
            for ticker, df in full_frames.items():
                try:
                    self._upsert_to_repository(ticker, df)
                    synced_tickers.add(ticker)
                except StorageError as exc:
                    logger.warning(f"Failed to persist cold-start history for '{ticker}': {exc}")

        # 2. Execute Delta Rolling-Window Pull (~10 calendar days overlap for t-1 split guard)
        if delta_tickers:
            delta_start = as_of_date - timedelta(days=self.DELTA_LOOKBACK_CALENDAR_DAYS)
            logger.info(
                f"Executing incremental delta OHLCV pull ({delta_start} -> {as_of_date}) "
                f"for {len(delta_tickers)} cached tickers."
            )
            delta_frames = self.provider.fetch_daily_ohlcv_batch(
                tickers=delta_tickers,
                start_date=delta_start,
                end_date=as_of_date,
            )

            split_recovery_queue: List[str] = []
            for ticker, df in delta_frames.items():
                try:
                    self._upsert_to_repository(ticker, df)
                    synced_tickers.add(ticker)
                except CorporateActionSplitDetectedError as split_exc:
                    logger.warning(
                        f"Corporate action / split detected at t-1 for '{ticker}' ({split_exc}). "
                        "Purging stale Parquet cache and queuing full 500-day re-fetch."
                    )
                    self.repository.purge_ticker_history(ticker)
                    split_recovery_queue.append(ticker)
                except StorageError as exc:
                    logger.warning(f"Storage error during delta upsert for '{ticker}': {exc}")

            # 3. Automatic t-1 Split Recovery Full Pull
            if split_recovery_queue:
                full_start = as_of_date - timedelta(days=self.FULL_LOOKBACK_CALENDAR_DAYS)
                recovered_frames = self.provider.fetch_daily_ohlcv_batch(
                    tickers=split_recovery_queue,
                    start_date=full_start,
                    end_date=as_of_date,
                )
                for ticker, clean_df in recovered_frames.items():
                    try:
                        self.repository.save_ohlcv(ticker, clean_df)
                        synced_tickers.add(ticker)
                    except StorageError as exc:
                        logger.error(
                            f"Failed to save post-split re-hydrated history for '{ticker}': {exc}"
                        )

        unfetched_tickers = sorted(all_required_tickers - synced_tickers)
        if unfetched_tickers:
            sample = ", ".join(unfetched_tickers[:15])
            suffix = (
                f" (+{len(unfetched_tickers) - 15} more)"
                if len(unfetched_tickers) > 15
                else ""
            )
            logger.warning(
                f"Universe sync skipped {len(unfetched_tickers)} ticker(s) with no valid OHLCV "
                f"bars (possibly delisted/acquired/invalid): {sample}{suffix}. "
                "Add permanently delisted symbols to config/excluded_tickers.txt to silence."
            )

        # Build verified per-index constituent lists
        verified_index_constituents: Dict[str, List[str]] = {}
        for idx_id, candidates in index_to_candidate_tickers.items():
            verified_index_constituents[idx_id] = [
                t for t in candidates if t in synced_tickers
            ]

        return verified_index_constituents

    def _upsert_to_repository(self, ticker: str, df: pd.DataFrame) -> None:
        if isinstance(self.repository, ParquetMarketDataRepository):
            self.repository.upsert_ohlcv(
                ticker=ticker,
                incoming_df=df,
                max_window_days=self.settings.backtest_lookback_days,
            )
        else:
            self.repository.save_ohlcv(ticker, df)


# =============================================================================
# 5. STEP C.1 MULTI-INDEX PROVIDERS (ALPACA V2 + COMPOSITE FAILOVER + YFINANCE)
#    AND SMART SLIDING WINDOW ORCHESTRATOR
# =============================================================================


class DataSettlementIncompleteError(DataIngestionError):
    """
    Raised when Stage 2 settlement completeness across the active universe falls
    below the mandatory 98.0% T_0 bar coverage threshold.
    """


class BaseMarketDataProvider(ABC):
    """
    Abstract contract for market data vendors (Alpaca Data API v2, yfinance).
    Enforces strict Point-in-Time (PiT) upper bounds and adjusted OHLCV schemas
    keyed by MultiIndex `(date, ticker)`.
    """

    provider_name: str = "base"

    @abstractmethod
    def fetch_ohlcv_batch(
        self,
        tickers: List[str],
        start_date: date,
        end_date_inclusive: date,
    ) -> pd.DataFrame:
        """Fetches MultiIndex `(date, ticker)` OHLCV DataFrame for a batch of tickers."""

    @abstractmethod
    def fetch_index_constituents(self, index_id: str) -> List[str]:
        """Returns constituent symbols for the given index identifier."""

    def discover_liquid_universe(
        self,
        excluded_tickers: Optional[Set[str]] = None,
        min_price: float = 5.0,
        min_dollar_vol: Optional[float] = None,
    ) -> Dict[str, List[str]]:
        """
        Discovers the daily dynamic liquid universe partitioned into tier buckets
        `{"SP_400": [...], "RUT_2000": [...]}`. Default implementation falls back
        to `fetch_index_constituents("SP_400")` and `fetch_index_constituents("RUT_2000")`.
        """
        excluded_norm = {
            t.strip().upper().replace(".", "-").replace("/", "-")
            for t in (excluded_tickers or set())
            if isinstance(t, str) and t.strip()
        }
        sp400_raw = self.fetch_index_constituents("SP_400")
        rut_raw = self.fetch_index_constituents("RUT_2000")
        sp400 = [
            t.strip().upper().replace(".", "-").replace("/", "-")
            for t in sp400_raw
            if t.strip()
            and t.strip().upper().replace(".", "-").replace("/", "-") not in excluded_norm
            and not is_excluded_non_equity_instrument(
                symbol=t.strip().upper().replace(".", "-").replace("/", "-")
            )
        ]
        sp400_set = set(sp400)
        rut2000 = [
            t.strip().upper().replace(".", "-").replace("/", "-")
            for t in rut_raw
            if t.strip()
            and t.strip().upper().replace(".", "-").replace("/", "-") not in excluded_norm
            and t.strip().upper().replace(".", "-").replace("/", "-") not in sp400_set
            and not is_excluded_non_equity_instrument(
                symbol=t.strip().upper().replace(".", "-").replace("/", "-")
            )
        ]
        return {
            "SP_400": list(dict.fromkeys(sp400)),
            "RUT_2000": list(dict.fromkeys(rut2000)),
        }


class AlpacaDataProvider(BaseMarketDataProvider):
    """
    Institutional-grade Market Data & Dynamic Liquidity Universe provider using:
    - Alpaca Trading API v2 (`GET /v2/assets`) for Stage 1A Asset Catalog Discovery
    - Alpaca Market Data API v2 (`GET /v2/stocks/snapshots`) for Stage 1B Liquidity Filtering
    - Alpaca Market Data API v2 (`GET /v2/stocks/bars`) for Stage 2 Incremental OHLCV Sync
    Supports multi-symbol chunking (1,000 symbols/request for snapshots, 200 symbols/request for bars),
    cursor pagination (`next_page_token`), symbol format normalization (`BRK-B` <-> `BRK.B`),
    America/New_York market-date conversion, feed-calibrated IEX/SIP liquidity thresholds,
    deterministic exclusion of ETFs, money market funds, and bond/fixed-income funds,
    and jittered backoff on HTTP 429/5xx.
    """

    provider_name: str = "alpaca"
    BASE_URL: str = "https://data.alpaca.markets/v2/stocks/bars"
    ASSETS_URL: str = "https://paper-api.alpaca.markets/v2/assets"
    SNAPSHOTS_URL: str = "https://data.alpaca.markets/v2/stocks/snapshots"
    MAX_CHUNK_SIZE: int = 200
    SNAPSHOT_CHUNK_SIZE: int = 1000
    IEX_MIN_DOLLAR_VOL_DEFAULT: float = 150_000.0
    SIP_MIN_DOLLAR_VOL_DEFAULT: float = 3_000_000.0
    IEX_MID_CAP_DOLLAR_VOL_THRESHOLD: float = 1_000_000.0
    SIP_MID_CAP_DOLLAR_VOL_THRESHOLD: float = 25_000_000.0
    MID_CAP_DOLLAR_VOL_THRESHOLD: float = 25_000_000.0
    VALID_FEEDS: Tuple[str, str] = ("iex", "sip")
    VALID_EXCHANGES: Set[str] = {"NYSE", "NASDAQ", "AMEX", "ARCA", "BATS", "IEXG"}
    _NON_COMMON_NAME_TOKENS: Tuple[str, ...] = (
        " WARRANT",
        " WARRANTS",
        " RIGHT",
        " RIGHTS",
        " UNIT",
        " UNITS",
        " PREFERRED",
        " PFD",
        " DEPOSITARY",
        " DEBENTURE",
        " NOTES ",
    )

    def __init__(
        self,
        api_key: Optional[str] = None,
        secret_key: Optional[str] = None,
        feed: Optional[str] = None,
        chunk_size: int = 200,
        max_retries: int = 4,
        base_backoff_sec: float = 1.5,
        constituent_fetcher: Optional[BaseMarketDataProvider] = None,
        settings: Optional[SystemSettings] = None,
        timeout_sec: float = 30.0,
    ) -> None:
        settings_api_key = ""
        settings_secret_key = ""
        settings_feed = ""
        if settings is not None:
            if settings.alpaca_api_key is not None:
                settings_api_key = settings.alpaca_api_key.get_secret_value().strip()
            if settings.alpaca_secret_key is not None:
                settings_secret_key = settings.alpaca_secret_key.get_secret_value().strip()
            settings_feed = str(getattr(settings, "alpaca_data_feed", "") or "").strip()

        resolved_api_key = (
            api_key.strip()
            if isinstance(api_key, str) and api_key.strip()
            else (settings_api_key or os.getenv("ALPACA_API_KEY", "").strip())
        )
        resolved_secret_key = (
            secret_key.strip()
            if isinstance(secret_key, str) and secret_key.strip()
            else (settings_secret_key or os.getenv("ALPACA_SECRET_KEY", "").strip())
        )
        resolved_feed = (
            (feed or settings_feed or os.getenv("ALPACA_DATA_FEED", "iex")).strip().lower()
        )
        if resolved_feed not in self.VALID_FEEDS:
            raise ValueError(
                f"Invalid Alpaca data feed '{resolved_feed}'. Supported values: {self.VALID_FEEDS}."
            )

        if not resolved_api_key or not resolved_secret_key:
            raise ValueError(
                "ALPACA_API_KEY and ALPACA_SECRET_KEY must be set for AlpacaDataProvider."
            )

        if chunk_size <= 0:
            raise ValueError(f"chunk_size must be a positive integer, got {chunk_size}.")
        if max_retries <= 0:
            raise ValueError(f"max_retries must be a positive integer, got {max_retries}.")

        self.api_key: str = resolved_api_key
        self.secret_key: str = resolved_secret_key
        self.feed: str = resolved_feed
        self.chunk_size: int = min(int(chunk_size), self.MAX_CHUNK_SIZE)
        self.max_retries: int = int(max_retries)
        self.base_backoff_sec: float = float(base_backoff_sec)
        self.timeout_sec: float = float(timeout_sec)
        self._settings: Optional[SystemSettings] = settings
        self.constituent_fetcher: Optional[BaseMarketDataProvider] = constituent_fetcher
        self._discovered_universe_cache: Optional[Dict[str, List[str]]] = None

        self.session: requests.Session = requests.Session()
        self.session.headers.update(
            {
                "APCA-API-KEY-ID": self.api_key,
                "APCA-API-SECRET-KEY": self.secret_key,
                "Accept": "application/json",
            }
        )

    @classmethod
    def classify_excluded_instrument(
        cls,
        symbol: Optional[str] = None,
        name: Optional[str] = None,
        asset_class: Optional[str] = None,
        security_type: Optional[str] = None,
    ) -> Optional[str]:
        return classify_excluded_instrument(
            symbol=symbol,
            name=name,
            asset_class=asset_class,
            security_type=security_type,
        )

    @classmethod
    def is_excluded_non_equity_instrument(
        cls,
        symbol: Optional[str] = None,
        name: Optional[str] = None,
        asset_class: Optional[str] = None,
        security_type: Optional[str] = None,
    ) -> bool:
        return is_excluded_non_equity_instrument(
            symbol=symbol,
            name=name,
            asset_class=asset_class,
            security_type=security_type,
        )

    @classmethod
    def _is_eligible_common_equity_asset(
        cls,
        asset: Dict[str, Any],
        excluded_canonical: Set[str],
    ) -> Optional[str]:
        """
        Evaluates an Alpaca `/v2/assets` record and returns its canonical symbol (`BRK-B`)
        if it is an active, tradable, non-OTC common US equity not in `excluded_canonical`
        and not classified as an ETF, money market fund, or bond/fixed-income fund.
        """
        if not isinstance(asset, dict):
            return None
        if not bool(asset.get("tradable", False)):
            return None

        status = str(asset.get("status", "active") or "active").strip().lower()
        if status != "active":
            return None

        raw_asset_class = _clean_optional_metadata_str(
            asset.get("class") if asset.get("class") is not None else asset.get("asset_class")
        )
        asset_class = (raw_asset_class or "us_equity").lower()
        if asset_class and asset_class != "us_equity":
            return None

        exchange = str(asset.get("exchange", "") or "").strip().upper()
        if not exchange or exchange == "OTC" or exchange.startswith("OTC") or exchange not in cls.VALID_EXCHANGES:
            return None

        raw_symbol = str(asset.get("symbol", "") or "").strip().upper()
        if not raw_symbol:
            return None

        canonical = cls._to_canonical_symbol(raw_symbol)
        if not canonical or canonical in excluded_canonical:
            return None
        if not YFinanceMarketDataProvider._is_valid_equity_symbol(canonical):
            return None

        # Filter out non-common tickers:
        # 1. Hyphenated symbols where suffix is not a single-letter share class (e.g. -WT, -WS, -U, -RT, -PR)
        if "-" in canonical:
            parts = canonical.split("-")
            if len(parts) != 2 or len(parts[1]) != 1 or not parts[1].isalpha():
                return None
            if len(parts[0]) == 0 or len(parts[0]) > 4:
                return None
        else:
            # 2. 5+ letter tickers ending in W (warrants), R (rights), U (units), or P (preferreds)
            if len(canonical) >= 5 and canonical[-1] in ("W", "R", "U", "P"):
                return None

        raw_name = _clean_optional_metadata_str(asset.get("name"))
        asset_name = f" {raw_name.upper()} "
        if any(tok in asset_name for tok in cls._NON_COMMON_NAME_TOKENS):
            return None

        raw_sec_type = _clean_optional_metadata_str(
            asset.get("type")
            or asset.get("security_type")
            or asset.get("instrument_type")
            or asset.get("category")
        )
        if cls.is_excluded_non_equity_instrument(
            symbol=canonical,
            name=raw_name,
            asset_class=raw_asset_class,
            security_type=raw_sec_type,
        ):
            return None

        return canonical

    @staticmethod
    def _extract_bar_price_and_dollar_volume(
        bar: Any,
    ) -> Optional[Tuple[float, float]]:
        if not isinstance(bar, dict):
            return None
        raw_c = bar.get("c")
        raw_v = bar.get("v")
        if raw_c is None or raw_v is None:
            return None
        try:
            close_price = float(raw_c)
            volume = float(raw_v)
        except (TypeError, ValueError):
            return None
        if (
            not np.isfinite(close_price)
            or not np.isfinite(volume)
            or close_price <= 0.0
            or volume < 0.0
        ):
            return None
        return close_price, close_price * volume

    @classmethod
    def _extract_snapshot_price_and_dollar_volume(
        cls,
        snapshot: Dict[str, Any],
    ) -> Optional[Tuple[float, float]]:
        """
        Extracts `(close_price, daily_dollar_volume)` from an Alpaca `/v2/stocks/snapshots`
        entry by evaluating the most complete session bar
        (`max(daily_bar_dollar_vol, prev_daily_bar_dollar_vol)`) so mid-session manual runs
        do not discard liquid stocks due to partial intraday volume.
        """
        if not isinstance(snapshot, dict):
            return None

        daily_metrics = cls._extract_bar_price_and_dollar_volume(snapshot.get("dailyBar"))
        prev_metrics = cls._extract_bar_price_and_dollar_volume(snapshot.get("prevDailyBar"))

        if daily_metrics is None and prev_metrics is None:
            return None

        if daily_metrics is not None and prev_metrics is not None:
            close_price = daily_metrics[0]
            daily_dollar_vol = max(daily_metrics[1], prev_metrics[1])
            return close_price, daily_dollar_vol

        return daily_metrics if daily_metrics is not None else prev_metrics

    def _resolve_liquidity_thresholds(
        self,
        min_dollar_vol: Optional[float] = None,
    ) -> Tuple[float, float]:
        """
        Resolves feed-calibrated `(min_dollar_vol, mid_cap_split_threshold)`:
        - Under `iex` (~2.5%-3% of consolidated US volume):
          min_dollar_vol = $150,000 (~$5M consolidated SIP equivalent),
          mid_cap_split = $1,000,000.
        - Under `sip` (full consolidated tape):
          min_dollar_vol = $3,000,000,
          mid_cap_split = $25,000,000.
        """
        is_iex = self.feed == "iex"
        default_min_dv = (
            self.IEX_MIN_DOLLAR_VOL_DEFAULT if is_iex else self.SIP_MIN_DOLLAR_VOL_DEFAULT
        )
        effective_min_dv = default_min_dv if min_dollar_vol is None else float(min_dollar_vol)
        mid_cap_split = (
            self.IEX_MID_CAP_DOLLAR_VOL_THRESHOLD
            if is_iex
            else self.SIP_MID_CAP_DOLLAR_VOL_THRESHOLD
        )
        return effective_min_dv, mid_cap_split

    def discover_liquid_universe(
        self,
        excluded_tickers: Optional[Set[str]] = None,
        min_price: float = 5.0,
        min_dollar_vol: Optional[float] = None,
    ) -> Dict[str, List[str]]:
        """
        Executes the Step A.2 / Step C.1 Two-Stage Dynamic Liquidity Funnel:
        - Stage 1A (Assets Catalog): Queries `GET https://paper-api.alpaca.markets/v2/assets?status=active&asset_class=us_equity`,
          filtering out `tradable == False`, OTC exchanges, warrants/units/preferreds, ETFs, money market funds,
          bond/fixed-income funds, and `excluded_tickers`.
        - Stage 1B (Snapshots Liquidity Filter): Batches surviving symbols into chunks of 1,000 and queries
          `GET https://data.alpaca.markets/v2/stocks/snapshots`, computing
          `max(daily_bar_dollar_vol, prev_daily_bar_dollar_vol)` and retaining symbols with
          `close >= min_price` and `daily_dollar_volume >= effective_min_dollar_vol`
          (`150_000.0` default under `iex`, `3_000_000.0` default under `sip`).
        - Dynamic Tier Routing: Partitions surviving liquid equities into:
          * `"SP_400"`: `daily_dollar_volume >= 1_000_000.0` (`iex`) or `>= 25_000_000.0` (`sip`)
          * `"RUT_2000"`: `effective_min_dollar_vol <= daily_dollar_volume < mid_cap_split`
        - Falls back cleanly to `YFinanceDataProvider` if Alpaca endpoints are unreachable.
        """
        effective_min_dollar_vol, mid_cap_split_threshold = self._resolve_liquidity_thresholds(
            min_dollar_vol=min_dollar_vol
        )
        excluded_canonical: Set[str] = {
            self._to_canonical_symbol(t)
            for t in (excluded_tickers or set())
            if isinstance(t, str) and t.strip()
        }

        try:
            assets_payload = self._request_json_with_backoff(
                url=self.ASSETS_URL,
                params={"status": "active", "asset_class": "us_equity"},
                context_label="Alpaca Assets Discovery",
            )
            if not isinstance(assets_payload, list):
                raise DataIngestionError(
                    "Alpaca /v2/assets endpoint did not return a JSON list of asset objects."
                )

            candidate_canonical: List[str] = []
            seen_candidates: Set[str] = set()
            for asset_obj in assets_payload:
                canonical_sym = self._is_eligible_common_equity_asset(asset_obj, excluded_canonical)
                if canonical_sym and canonical_sym not in seen_candidates:
                    seen_candidates.add(canonical_sym)
                    candidate_canonical.append(canonical_sym)

            if not candidate_canonical:
                raise DataIngestionError(
                    "Stage 1A Alpaca /v2/assets filtering yielded 0 eligible US common equities."
                )

            canonical_to_alpaca: Dict[str, str] = {
                sym: self._to_alpaca_symbol(sym) for sym in candidate_canonical
            }
            alpaca_to_canonical: Dict[str, str] = {
                v: k for k, v in canonical_to_alpaca.items()
            }
            alpaca_symbols: List[str] = list(canonical_to_alpaca.values())

            snapshot_chunks: List[List[str]] = [
                alpaca_symbols[i : i + self.SNAPSHOT_CHUNK_SIZE]
                for i in range(0, len(alpaca_symbols), self.SNAPSHOT_CHUNK_SIZE)
            ]

            mid_cap_scored: List[Tuple[float, str]] = []
            small_cap_scored: List[Tuple[float, str]] = []

            for chunk_idx, chunk_syms in enumerate(snapshot_chunks, start=1):
                snap_payload = self._request_json_with_backoff(
                    url=self.SNAPSHOTS_URL,
                    params={
                        "symbols": ",".join(chunk_syms),
                        "feed": self.feed,
                    },
                    context_label=f"Alpaca Snapshots Batch {chunk_idx}/{len(snapshot_chunks)}",
                )
                if not isinstance(snap_payload, dict):
                    raise DataIngestionError(
                        f"Alpaca /v2/stocks/snapshots batch {chunk_idx}/{len(snapshot_chunks)} "
                        "did not return a valid JSON dictionary."
                    )

                # Support both direct `{SYM: {...}}` and wrapped `{"snapshots": {SYM: {...}}}`
                snapshots_map: Dict[str, Any] = (
                    snap_payload.get("snapshots")
                    if isinstance(snap_payload.get("snapshots"), dict)
                    else snap_payload
                )

                for alpaca_sym, snap_obj in snapshots_map.items():
                    canonical_sym = alpaca_to_canonical.get(
                        alpaca_sym, self._to_canonical_symbol(alpaca_sym)
                    )
                    if (
                        canonical_sym in excluded_canonical
                        or self.is_excluded_non_equity_instrument(symbol=canonical_sym)
                    ):
                        continue
                    extracted = self._extract_snapshot_price_and_dollar_volume(snap_obj)
                    if extracted is None:
                        continue
                    close_price, dollar_vol = extracted
                    if close_price < min_price or dollar_vol < effective_min_dollar_vol:
                        continue

                    if dollar_vol >= mid_cap_split_threshold:
                        mid_cap_scored.append((dollar_vol, canonical_sym))
                    else:
                        small_cap_scored.append((dollar_vol, canonical_sym))

            # Sort deterministically by descending daily dollar volume then symbol
            mid_cap_scored.sort(key=lambda item: (-item[0], item[1]))
            small_cap_scored.sort(key=lambda item: (-item[0], item[1]))

            sp400_tickers = [sym for _, sym in mid_cap_scored]
            rut2000_tickers = [sym for _, sym in small_cap_scored]

            if not sp400_tickers and not rut2000_tickers:
                raise DataIngestionError(
                    "Stage 1B Alpaca /v2/stocks/snapshots liquidity gate yielded 0 surviving tickers."
                )

            discovered = {
                "SP_400": sp400_tickers,
                "RUT_2000": rut2000_tickers,
            }
            self._discovered_universe_cache = discovered
            logger.info(
                f"Alpaca Two-Stage Liquidity Funnel complete (feed={self.feed}, "
                f"min_dv=${effective_min_dollar_vol:,.0f}, mid_split=${mid_cap_split_threshold:,.0f}): "
                f"assets={len(candidate_canonical)} -> liquid={len(sp400_tickers) + len(rut2000_tickers)} "
                f"(SP_400={len(sp400_tickers)}, RUT_2000={len(rut2000_tickers)})."
            )
            return discovered

        except Exception as exc:
            logger.warning(
                f"Alpaca dynamic liquidity discovery failed ({exc}); "
                "falling back to YFinanceDataProvider constituent discovery."
            )
            if self.constituent_fetcher is None:
                self.constituent_fetcher = YFinanceDataProvider(settings=self._settings)
            return self.constituent_fetcher.discover_liquid_universe(
                excluded_tickers=excluded_canonical,
                min_price=min_price,
                min_dollar_vol=effective_min_dollar_vol,
            )

    def fetch_index_constituents(self, index_id: str) -> List[str]:
        idx_upper = index_id.strip().upper()
        if self._discovered_universe_cache and idx_upper in self._discovered_universe_cache:
            cached_tier = self._discovered_universe_cache[idx_upper]
            if cached_tier:
                return list(cached_tier)
        if self.constituent_fetcher is None:
            self.constituent_fetcher = YFinanceDataProvider(settings=self._settings)
        return self.constituent_fetcher.fetch_index_constituents(index_id)

    @staticmethod
    def _to_alpaca_symbol(canonical_ticker: str) -> str:
        """Converts canonical hyphenated share classes (`BRK-B`, `BF-B`) to Alpaca dot format (`BRK.B`, `BF.B`)."""
        return canonical_ticker.strip().lstrip("$").upper().replace("-", ".").replace("/", ".")

    @staticmethod
    def _to_canonical_symbol(alpaca_symbol: str) -> str:
        """Converts Alpaca dot-separated share classes (`BRK.B`, `BF.B`) back to canonical hyphenated format."""
        return alpaca_symbol.strip().lstrip("$").upper().replace(".", "-").replace("/", "-")

    @staticmethod
    def _parse_bar_ny_date(raw_timestamp: Any) -> date:
        """Converts an Alpaca UTC bar timestamp to its America/New_York calendar trading date."""
        ts = pd.Timestamp(raw_timestamp)
        if ts.tzinfo is None:
            ts = ts.tz_localize(UTC_TZ)
        return ts.tz_convert(NY_TZ).date()

    def fetch_ohlcv_batch(
        self,
        tickers: List[str],
        start_date: date,
        end_date_inclusive: date,
    ) -> pd.DataFrame:
        if start_date > end_date_inclusive:
            raise DataIngestionError(
                f"Invalid date range: start_date ({start_date}) > end_date_inclusive ({end_date_inclusive})."
            )

        cleaned_canonical = [
            self._to_canonical_symbol(t) for t in tickers if isinstance(t, str) and t.strip()
        ]
        if not cleaned_canonical:
            return pd.DataFrame()

        canonical_to_alpaca: Dict[str, str] = {
            t: self._to_alpaca_symbol(t) for t in dict.fromkeys(cleaned_canonical)
        }
        alpaca_to_canonical: Dict[str, str] = {v: k for k, v in canonical_to_alpaca.items()}
        alpaca_symbols: List[str] = sorted(set(canonical_to_alpaca.values()))

        start_dt_utc = datetime.combine(start_date, dt_time(0, 0), tzinfo=NY_TZ).astimezone(UTC_TZ)
        end_dt_utc = datetime.combine(
            end_date_inclusive, dt_time(23, 59, 59), tzinfo=NY_TZ
        ).astimezone(UTC_TZ)
        start_iso = start_dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
        end_iso = end_dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ")

        chunks: List[List[str]] = [
            alpaca_symbols[i : i + self.chunk_size]
            for i in range(0, len(alpaca_symbols), self.chunk_size)
        ]

        all_records: List[Dict[str, Any]] = []
        for idx, chunk in enumerate(chunks, start=1):
            chunk_records = self._fetch_chunk_paginated(
                symbols=chunk,
                start_iso=start_iso,
                end_iso=end_iso,
                alpaca_to_canonical=alpaca_to_canonical,
                chunk_index=idx,
                total_chunks=len(chunks),
            )
            all_records.extend(chunk_records)

            if idx < len(chunks):
                time.sleep(random.uniform(0.15, 0.35))

        if not all_records:
            return pd.DataFrame()

        df = pd.DataFrame.from_records(all_records)
        df["date"] = pd.to_datetime(df["date"]).dt.tz_localize(None).dt.normalize()
        df = df.loc[df["date"] <= pd.Timestamp(end_date_inclusive)].copy()

        numeric_cols = ["open", "high", "low", "close", "volume", "dividends", "splits"]
        for col in numeric_cols:
            df[col] = pd.to_numeric(df[col], errors="coerce")

        df = df.replace([np.inf, -np.inf], np.nan)
        df = df.dropna(subset=["open", "high", "low", "close", "volume"])
        if df.empty:
            return pd.DataFrame()

        for col in numeric_cols:
            df[col] = df[col].astype(np.float64)

        df = df.drop_duplicates(subset=["date", "ticker"], keep="last")
        return (
            df.set_index(["date", "ticker"])
            .loc[:, ["open", "high", "low", "close", "volume", "dividends", "splits"]]
            .sort_index()
        )

    def _fetch_chunk_paginated(
        self,
        symbols: List[str],
        start_iso: str,
        end_iso: str,
        alpaca_to_canonical: Dict[str, str],
        chunk_index: int,
        total_chunks: int,
    ) -> List[Dict[str, Any]]:
        records: List[Dict[str, Any]] = []
        page_token: Optional[str] = None
        symbols_param = ",".join(symbols)

        while True:
            params: Dict[str, Any] = {
                "symbols": symbols_param,
                "timeframe": "1Day",
                "start": start_iso,
                "end": end_iso,
                "adjustment": "all",
                "feed": self.feed,
                "limit": 10000,
            }
            if page_token:
                params["page_token"] = page_token

            payload = self._get_with_backoff(params, chunk_index, total_chunks)
            if not payload:
                break

            bars_by_symbol = payload.get("bars") or {}
            if isinstance(bars_by_symbol, dict):
                for alpaca_sym, bar_list in bars_by_symbol.items():
                    if not isinstance(bar_list, list):
                        continue
                    canonical_ticker = alpaca_to_canonical.get(
                        alpaca_sym, self._to_canonical_symbol(alpaca_sym)
                    )
                    for bar in bar_list:
                        if not isinstance(bar, dict) or "t" not in bar:
                            continue
                        try:
                            ny_date = self._parse_bar_ny_date(bar["t"])
                            records.append(
                                {
                                    "date": ny_date,
                                    "ticker": canonical_ticker,
                                    "open": float(bar["o"]) if bar.get("o") is not None else np.nan,
                                    "high": float(bar["h"]) if bar.get("h") is not None else np.nan,
                                    "low": float(bar["l"]) if bar.get("l") is not None else np.nan,
                                    "close": float(bar["c"]) if bar.get("c") is not None else np.nan,
                                    "volume": float(bar["v"]) if bar.get("v") is not None else np.nan,
                                    "dividends": 0.0,
                                    "splits": 0.0,
                                }
                            )
                        except (KeyError, TypeError, ValueError) as parse_exc:
                            logger.debug(
                                f"[Alpaca Chunk {chunk_index}/{total_chunks}] Skipping malformed bar "
                                f"for '{canonical_ticker}': {parse_exc}"
                            )

            next_token = payload.get("next_page_token")
            if not next_token:
                break
            page_token = str(next_token)

        return records

    def _request_json_with_backoff(
        self,
        url: str,
        params: Dict[str, Any],
        context_label: str,
    ) -> Any:
        for attempt in range(1, self.max_retries + 1):
            try:
                resp = self.session.get(
                    url,
                    params=params,
                    timeout=self.timeout_sec,
                )
                if resp.status_code == 200:
                    return resp.json()
                if resp.status_code in (401, 403):
                    raise PermissionError(
                        f"Alpaca API authentication/permission error ({resp.status_code}): {resp.text[:200]}"
                    )
                if resp.status_code == 429 or resp.status_code >= 500:
                    raise RuntimeError(
                        f"Transient HTTP {resp.status_code}: {resp.text[:200]}"
                    )
                logger.error(
                    f"[{context_label}] Non-retryable HTTP {resp.status_code}: {resp.text[:200]}"
                )
                return None
            except PermissionError:
                raise
            except Exception as exc:
                wait_time = (self.base_backoff_sec**attempt) + random.uniform(0.1, 0.7)
                logger.warning(
                    f"[{context_label}] Attempt {attempt}/{self.max_retries} "
                    f"failed ({exc}). Retrying in {wait_time:.2f}s..."
                )
                if attempt < self.max_retries:
                    time.sleep(wait_time)

        logger.error(
            f"[{context_label}] Exhausted all {self.max_retries} retries."
        )
        return None

    def _get_with_backoff(
        self,
        params: Dict[str, Any],
        chunk_index: int,
        total_chunks: int,
    ) -> Optional[Dict[str, Any]]:
        data = self._request_json_with_backoff(
            url=self.BASE_URL,
            params=params,
            context_label=f"Alpaca Chunk {chunk_index}/{total_chunks}",
        )
        return data if isinstance(data, dict) else None


class YFinanceProvider(BaseMarketDataProvider):
    """
    Adapter bridging `YFinanceMarketDataProvider` to the `(date, ticker)` MultiIndex
    contract expected by `SmartSlidingWindowOrchestrator` and `CompositeMarketDataProvider`.
    """

    provider_name: str = "yfinance"

    def __init__(
        self,
        chunk_size: int = 50,
        max_retries: int = 4,
        base_backoff_sec: float = 1.5,
        constituent_lists_dir: Path = Path("config/constituents"),
        settings: Optional[SystemSettings] = None,
    ) -> None:
        self.chunk_size = chunk_size
        self.max_retries = max_retries
        self.base_backoff_sec = base_backoff_sec
        self.constituent_lists_dir = constituent_lists_dir
        self._delegate = YFinanceMarketDataProvider(settings=settings)

    def fetch_index_constituents(self, index_id: str) -> List[str]:
        idx_upper = index_id.strip().upper()
        tier = (
            IndexTier.LARGE_CAP
            if idx_upper in ("SP_500", "SPX", "SPY")
            else (
                IndexTier.MID_CAP
                if idx_upper in ("SP_400", "MID", "MDY")
                else IndexTier.SMALL_CAP
            )
        )
        bench = (
            "SPY"
            if tier == IndexTier.LARGE_CAP
            else ("MDY" if tier == IndexTier.MID_CAP else "IWM")
        )
        cfg = IndexConfigSchema(
            index_id=idx_upper,
            display_name=idx_upper,
            benchmark_ticker=bench,
            tier=tier,
            k_stop_atr=2.0,
            k_profit_atr=4.5,
        )
        return self._delegate.fetch_index_constituents(cfg)

    def fetch_ohlcv_batch(
        self,
        tickers: List[str],
        start_date: date,
        end_date_inclusive: date,
    ) -> pd.DataFrame:
        per_ticker = self._delegate.fetch_daily_ohlcv_batch(
            tickers=tickers,
            start_date=start_date,
            end_date=end_date_inclusive,
        )
        if not per_ticker:
            return pd.DataFrame()

        frames: List[pd.DataFrame] = []
        for ticker, df in per_ticker.items():
            sub = df.rename(
                columns={
                    "Open": "open",
                    "High": "high",
                    "Low": "low",
                    "Close": "close",
                    "Volume": "volume",
                }
            ).copy()
            sub.index.name = "date"
            sub = sub.reset_index()
            sub["ticker"] = ticker
            sub["dividends"] = 0.0
            sub["splits"] = 0.0
            frames.append(sub)

        combined = pd.concat(frames, axis=0)
        return (
            combined.set_index(["date", "ticker"])
            .loc[:, ["open", "high", "low", "close", "volume", "dividends", "splits"]]
            .sort_index()
        )


YFinanceDataProvider = YFinanceProvider


class CompositeMarketDataProvider(BaseMarketDataProvider):
    """
    Fault-tolerant composite market data provider per Step C.1:
    Routes dynamic liquidity discovery and OHLCV requests to `AlpacaDataProvider`
    (primary) when configured and healthy, seamlessly failing over to
    `YFinanceDataProvider` (fallback) when credentials are missing, primary raises
    an exception, or primary returns an empty payload.
    """

    provider_name: str = "composite"

    def __init__(
        self,
        primary: Optional[BaseMarketDataProvider],
        fallback: BaseMarketDataProvider,
    ) -> None:
        self.primary: Optional[BaseMarketDataProvider] = primary
        self.fallback: BaseMarketDataProvider = fallback
        self.active_provider_name: str = (
            primary.provider_name if primary is not None else fallback.provider_name
        )

    def discover_liquid_universe(
        self,
        excluded_tickers: Optional[Set[str]] = None,
        min_price: float = 5.0,
        min_dollar_vol: Optional[float] = None,
    ) -> Dict[str, List[str]]:
        if self.primary is not None and hasattr(self.primary, "discover_liquid_universe"):
            try:
                discovered = self.primary.discover_liquid_universe(
                    excluded_tickers=excluded_tickers,
                    min_price=min_price,
                    min_dollar_vol=min_dollar_vol,
                )
                if discovered and any(discovered.values()):
                    self.active_provider_name = self.primary.provider_name
                    return discovered
                logger.warning(
                    f"Primary provider ({self.primary.provider_name}) returned empty liquid universe; "
                    f"failing over to fallback provider ({self.fallback.provider_name})."
                )
            except Exception as exc:
                logger.error(
                    f"Primary provider ({self.primary.provider_name}) universe discovery failed: {exc}. "
                    f"Falling over to {self.fallback.provider_name}."
                )

        self.active_provider_name = self.fallback.provider_name
        return self.fallback.discover_liquid_universe(
            excluded_tickers=excluded_tickers,
            min_price=min_price,
            min_dollar_vol=min_dollar_vol,
        )

    def fetch_index_constituents(self, index_id: str) -> List[str]:
        if self.primary is not None:
            cached = getattr(self.primary, "_discovered_universe_cache", None)
            idx_upper = index_id.strip().upper()
            if isinstance(cached, dict) and cached.get(idx_upper):
                return list(cached[idx_upper])
        constituents = self.fallback.fetch_index_constituents(index_id)
        if not constituents:
            error_msg = (
                f"CRITICAL: CompositeMarketDataProvider resolved 0 constituents for '{index_id}' "
                f"via fallback provider '{self.fallback.provider_name}'."
            )
            logger.error(error_msg)
            raise DataIngestionError(error_msg)
        return constituents

    def fetch_ohlcv_batch(
        self,
        tickers: List[str],
        start_date: date,
        end_date_inclusive: date,
    ) -> pd.DataFrame:
        if self.primary is not None:
            try:
                df = self.primary.fetch_ohlcv_batch(tickers, start_date, end_date_inclusive)
                if df is not None and not df.empty:
                    self.active_provider_name = self.primary.provider_name
                    return df
                logger.warning(
                    f"Primary provider ({self.primary.provider_name}) returned empty DataFrame; "
                    f"failing over to fallback provider ({self.fallback.provider_name})."
                )
            except Exception as exc:
                logger.error(
                    f"Primary provider ({self.primary.provider_name}) failed: {exc}. "
                    f"Falling over to {self.fallback.provider_name}."
                )

        self.active_provider_name = self.fallback.provider_name
        return self.fallback.fetch_ohlcv_batch(tickers, start_date, end_date_inclusive)


class AlpacaCompositeMarketDataAdapter(MarketDataProvider):
    """
    Production `MarketDataProvider` adapter wrapping `CompositeMarketDataProvider`
    (`AlpacaDataProvider` -> `YFinanceDataProvider`) so `DataIngestionPipeline` and
    `QuantPipelineOrchestrator` execute sub-15-second Alpaca v2 OHLCV syncs and
    Two-Stage Dynamic Liquidity Discovery while preserving yfinance failover.
    """

    def __init__(
        self,
        settings: Optional[SystemSettings] = None,
        composite_provider: Optional[CompositeMarketDataProvider] = None,
        yfinance_provider: Optional[YFinanceMarketDataProvider] = None,
    ) -> None:
        self.settings: SystemSettings = settings or get_settings()
        self.yfinance_provider: YFinanceMarketDataProvider = (
            yfinance_provider or YFinanceMarketDataProvider(settings=self.settings)
        )
        self.composite: CompositeMarketDataProvider = (
            composite_provider
            or build_composite_market_data_provider(settings=self.settings)
        )

    @property
    def active_provider_name(self) -> str:
        return self.composite.active_provider_name

    def discover_liquid_universe(
        self,
        excluded_tickers: Optional[Set[str]] = None,
        min_price: float = 5.0,
        min_dollar_vol: Optional[float] = None,
    ) -> Dict[str, List[str]]:
        return self.composite.discover_liquid_universe(
            excluded_tickers=excluded_tickers,
            min_price=min_price,
            min_dollar_vol=min_dollar_vol,
        )

    @staticmethod
    def _split_multiindex_to_ticker_frames(
        multi_df: pd.DataFrame,
        start_date: date,
        end_date: date,
    ) -> Dict[str, pd.DataFrame]:
        if multi_df is None or multi_df.empty:
            return {}

        frames: Dict[str, pd.DataFrame] = {}
        rename_map = {
            "open": "Open",
            "high": "High",
            "low": "Low",
            "close": "Close",
            "volume": "Volume",
        }

        for ticker, group in multi_df.groupby(level="ticker"):
            ticker_str = str(ticker).strip().upper()
            sub = group.droplevel("ticker").rename(columns=rename_map).copy()
            if any(col not in sub.columns for col in CANONICAL_OHLCV_COLS):
                continue

            sub = sub.loc[:, list(CANONICAL_OHLCV_COLS)].copy()
            dt_idx = pd.to_datetime(sub.index)
            if dt_idx.tz is not None:
                dt_idx = dt_idx.tz_convert("UTC").tz_localize(None)
            sub.index = dt_idx.normalize()
            sub.index.name = "Date"
            sub = sub[~sub.index.duplicated(keep="last")].sort_index(ascending=True)
            sub = sub.loc[
                (sub.index >= pd.Timestamp(start_date)) & (sub.index <= pd.Timestamp(end_date))
            ]
            if sub.empty:
                continue

            for col in CANONICAL_OHLCV_COLS:
                sub[col] = pd.to_numeric(sub[col], errors="coerce")
            sub = sub.replace([np.inf, -np.inf], np.nan).dropna(subset=list(CANONICAL_OHLCV_COLS))
            if sub.empty:
                continue

            sub = sub.astype(np.float64)
            sanity_mask = (
                (sub["Close"] > 0.0)
                & (sub["Open"] > 0.0)
                & (sub["High"] > 0.0)
                & (sub["Low"] > 0.0)
                & (sub["Volume"] >= 0.0)
                & (sub["High"] >= sub["Low"])
                & (sub["High"] >= sub["Open"])
                & (sub["High"] >= sub["Close"])
                & (sub["Low"] <= sub["Open"])
                & (sub["Low"] <= sub["Close"])
            )
            sub = sub.loc[sanity_mask].copy()
            if not sub.empty:
                frames[ticker_str] = sub

        return frames

    def fetch_daily_ohlcv_batch(
        self,
        tickers: Sequence[str],
        start_date: date,
        end_date: date,
    ) -> Dict[str, pd.DataFrame]:
        if start_date > end_date:
            raise DataIngestionError(
                f"Invalid date range: start_date ({start_date}) > end_date ({end_date})."
            )
        normalized = list(
            dict.fromkeys(
                YFinanceMarketDataProvider._normalize_symbol(t)
                for t in tickers
                if isinstance(t, str) and t.strip()
            )
        )
        if not normalized:
            return {}

        multi_df = self.composite.fetch_ohlcv_batch(
            tickers=normalized,
            start_date=start_date,
            end_date_inclusive=end_date,
        )
        return self._split_multiindex_to_ticker_frames(
            multi_df=multi_df,
            start_date=start_date,
            end_date=end_date,
        )

    def fetch_index_constituents(self, index_config: IndexConfigSchema) -> List[str]:
        idx_upper = index_config.index_id.strip().upper()
        if self.composite.primary is not None:
            cached = getattr(self.composite.primary, "_discovered_universe_cache", None)
            if isinstance(cached, dict) and cached.get(idx_upper):
                return list(cached[idx_upper])
        return self.yfinance_provider.fetch_index_constituents(index_config)

    def fetch_current_quotes_spread_proxy(self, tickers: Sequence[str]) -> Dict[str, float]:
        return self.yfinance_provider.fetch_current_quotes_spread_proxy(tickers)


def build_composite_market_data_provider(
    settings: Optional[SystemSettings] = None,
) -> CompositeMarketDataProvider:
    """
    Constructs a Step C.1 `CompositeMarketDataProvider` wired with `AlpacaDataProvider`
    as primary whenever `ALPACA_API_KEY` and `ALPACA_SECRET_KEY` are provisioned, and
    `YFinanceDataProvider` as automatic fallback.
    """
    cfg = settings or get_settings()
    fallback = YFinanceDataProvider(settings=cfg)

    has_env_creds = bool(
        os.getenv("ALPACA_API_KEY", "").strip() and os.getenv("ALPACA_SECRET_KEY", "").strip()
    )
    primary: Optional[BaseMarketDataProvider] = None
    if cfg.has_alpaca_credentials or has_env_creds:
        try:
            primary = AlpacaDataProvider(
                settings=cfg,
                constituent_fetcher=fallback,
            )
        except ValueError as exc:
            logger.warning(
                f"AlpacaDataProvider initialization skipped ({exc}); using yfinance fallback."
            )
            primary = None

    return CompositeMarketDataProvider(primary=primary, fallback=fallback)


def build_market_data_provider(
    settings: Optional[SystemSettings] = None,
    composite_provider: Optional[CompositeMarketDataProvider] = None,
) -> MarketDataProvider:
    """
    Returns the default `MarketDataProvider` for `DataIngestionPipeline` and
    `QuantPipelineOrchestrator`, always backed by `CompositeMarketDataProvider`
    (`AlpacaDataProvider` primary when credentials are provisioned, with automatic
    `YFinanceDataProvider` fallback).
    """
    cfg = settings or get_settings()
    resolved_composite = composite_provider or build_composite_market_data_provider(settings=cfg)
    return AlpacaCompositeMarketDataAdapter(
        settings=cfg,
        composite_provider=resolved_composite,
    )


class SmartSlidingWindowOrchestrator:
    """
    Maintains the dynamic liquid universe snapshot (`data/cache/active_universe.json`)
    and the rolling W-day historical OHLCV window (default 500 trading days) stored in
    Apache Parquet (`data/cache/market_data_window.parquet`) with daily 2-day Delta Fetches,
    `t-1` Corporate Action Overlap Guard (`|C_delta(i, t-1) - C_cache(i, t-1)| / C_cache(i, t-1) > 1e-4`),
    and `config/excluded_tickers.txt` hygiene denylist + non-equity instrument filtering.

    Decoupled into two independent stage methods:
    - `refresh_dynamic_universe()`: Executes Stage 1 (`--stage universe`) discovery and atomically
      persists `data/cache/active_universe.json`.
    - `sync_market_data_window()`: Executes Stage 2 (`--stage ingest`) loading `active_universe.json`
      (refreshing if missing/stale), unioning with benchmarks (`IWM`, `MDY`) and open positions,
      and synchronizing the 500-day Parquet sliding window with `t-1` corporate action reconciliation.
    """

    DEFAULT_BENCHMARKS: Tuple[str, ...] = ("IWM", "MDY")

    def __init__(
        self,
        provider: BaseMarketDataProvider,
        cache_path: Path = Path("data/cache/market_data_window.parquet"),
        universe_path: Optional[Path] = None,
        max_window_bars: int = 500,
        min_required_bars: int = 250,
        reconciliation_tolerance: float = 1e-4,
        excluded_tickers_path: Optional[Path] = Path("config/excluded_tickers.txt"),
    ) -> None:
        self.provider = provider
        self.cache_path = cache_path
        self.universe_path = (
            universe_path
            if universe_path is not None
            else (self.cache_path.parent / "active_universe.json")
        )
        self.max_window_bars = max_window_bars
        self.min_required_bars = min_required_bars
        self.reconciliation_tolerance = reconciliation_tolerance
        self.excluded_tickers_path = excluded_tickers_path
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        self.universe_path.parent.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def filter_candidate_universe(
        constituent_tickers: List[str],
        active_portfolio_tickers: Set[str],
    ) -> List[str]:
        held_upper = {t.upper() for t in active_portfolio_tickers}
        return [
            t
            for t in constituent_tickers
            if t.upper() not in held_upper
            and not is_excluded_non_equity_instrument(
                symbol=t.strip().upper().replace(".", "-").replace("/", "-")
            )
        ]

    @staticmethod
    def normalize_universe_tiers(raw_payload: Any) -> Dict[str, List[str]]:
        """
        Normalizes an `active_universe.json` payload or dictionary into canonical
        tier lists `{"SP_400": [...], "RUT_2000": [...]}` while deterministically
        filtering out ETFs, money market funds, and bond/fixed-income funds.
        Accepts:
        - `{"SP_400": [...], "RUT_2000": [...]}`
        - `{"tiers": {"SP_400": [...], "RUT_2000": [...]}}`
        - `{ticker: "SP_400" | "RUT_2000" | "LIQUID_MID" | "LIQUID_SMALL"}`
        """
        tiers: Dict[str, List[str]] = {"SP_400": [], "RUT_2000": []}
        if not isinstance(raw_payload, dict) or not raw_payload:
            return tiers

        source_dict = (
            raw_payload["tiers"]
            if isinstance(raw_payload.get("tiers"), dict)
            else raw_payload
        )

        if any(isinstance(v, list) for v in source_dict.values()):
            for raw_key, raw_list in source_dict.items():
                if not isinstance(raw_list, list):
                    continue
                key_upper = str(raw_key).strip().upper()
                target_tier = (
                    "SP_400"
                    if key_upper in ("SP_400", "LIQUID_MID", "MID", "MDY")
                    else (
                        "RUT_2000"
                        if key_upper in ("RUT_2000", "LIQUID_SMALL", "RUT", "IWM")
                        else None
                    )
                )
                if target_tier is None:
                    continue
                for sym in raw_list:
                    if isinstance(sym, str) and sym.strip():
                        clean_sym = sym.strip().upper().replace(".", "-").replace("/", "-")
                        if not is_excluded_non_equity_instrument(symbol=clean_sym):
                            tiers[target_tier].append(clean_sym)
        else:
            for raw_sym, raw_tier in source_dict.items():
                if not isinstance(raw_sym, str) or not isinstance(raw_tier, str):
                    continue
                clean_sym = raw_sym.strip().upper().replace(".", "-").replace("/", "-")
                if is_excluded_non_equity_instrument(symbol=clean_sym):
                    continue
                tier_upper = raw_tier.strip().upper()
                if tier_upper in ("SP_400", "LIQUID_MID", "MID", "MDY"):
                    tiers["SP_400"].append(clean_sym)
                elif tier_upper in ("RUT_2000", "LIQUID_SMALL", "RUT", "IWM"):
                    tiers["RUT_2000"].append(clean_sym)

        tiers["SP_400"] = list(dict.fromkeys(tiers["SP_400"]))
        sp400_set = set(tiers["SP_400"])
        tiers["RUT_2000"] = [
            t for t in dict.fromkeys(tiers["RUT_2000"]) if t not in sp400_set
        ]
        return tiers

    def _load_excluded_tickers_denylist(self) -> Set[str]:
        if self.excluded_tickers_path is None or not self.excluded_tickers_path.is_file():
            return set()
        excluded: Set[str] = set()
        try:
            for raw_line in self.excluded_tickers_path.read_text(encoding="utf-8").splitlines():
                token = raw_line.split("#", 1)[0].strip().upper()
                if token:
                    excluded.add(token.replace(".", "-").replace("/", "-"))
        except OSError as exc:
            logger.warning(
                f"Unable to read excluded tickers denylist '{self.excluded_tickers_path}': {exc}"
            )
        return excluded

    @staticmethod
    def _atomic_write_json_file(target_path: Path, payload: Dict[str, Any]) -> None:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        serialized = json.dumps(payload, indent=2, ensure_ascii=False)
        tmp_path: Optional[Path] = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=str(target_path.parent),
                prefix=f".{target_path.name}.",
                suffix=".tmp",
                delete=False,
            ) as tmp_file:
                tmp_path = Path(tmp_file.name)
                tmp_file.write(serialized)
                tmp_file.flush()
                os.fsync(tmp_file.fileno())
            os.replace(tmp_path, target_path)
        finally:
            if tmp_path is not None and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

    def refresh_dynamic_universe(
        self,
        universe_path: Optional[Path] = None,
        excluded_tickers: Optional[Set[str]] = None,
        min_price: float = 5.0,
        min_dollar_vol: Optional[float] = None,
    ) -> Dict[str, List[str]]:
        """
        Stage 1 (`--stage universe`):
        Runs dynamic liquidity discovery via `provider.discover_liquid_universe()` and
        atomically persists `data/cache/active_universe.json`.
        """
        target_path = universe_path or self.universe_path
        denylist = self._load_excluded_tickers_denylist()
        combined_excluded = denylist | {
            t.strip().upper().replace(".", "-").replace("/", "-")
            for t in (excluded_tickers or set())
            if isinstance(t, str) and t.strip()
        }

        if hasattr(self.provider, "discover_liquid_universe"):
            raw_universe = self.provider.discover_liquid_universe(
                excluded_tickers=combined_excluded,
                min_price=min_price,
                min_dollar_vol=min_dollar_vol,
            )
        else:
            raw_universe = {
                "SP_400": self.provider.fetch_index_constituents("SP_400"),
                "RUT_2000": self.provider.fetch_index_constituents("RUT_2000"),
            }

        normalized_tiers = self.normalize_universe_tiers(raw_universe)
        for tier_id in ("SP_400", "RUT_2000"):
            normalized_tiers[tier_id] = [
                sym
                for sym in normalized_tiers.get(tier_id, [])
                if sym not in combined_excluded
                and not is_excluded_non_equity_instrument(symbol=sym)
            ]

        self._atomic_write_json_file(target_path, normalized_tiers)
        logger.info(
            f"Persisted dynamic active universe to '{target_path}' "
            f"(SP_400={len(normalized_tiers['SP_400'])}, RUT_2000={len(normalized_tiers['RUT_2000'])})."
        )
        return normalized_tiers

    def load_or_refresh_universe(
        self,
        universe_path: Optional[Path] = None,
        excluded_tickers: Optional[Set[str]] = None,
        max_staleness_hours: float = 24.0,
    ) -> Dict[str, List[str]]:
        """
        Loads `data/cache/active_universe.json` if present and non-stale; otherwise
        invokes `refresh_dynamic_universe()`.
        """
        target_path = universe_path or self.universe_path
        denylist = self._load_excluded_tickers_denylist() | {
            t.strip().upper().replace(".", "-").replace("/", "-")
            for t in (excluded_tickers or set())
            if isinstance(t, str) and t.strip()
        }
        if target_path.is_file():
            try:
                mtime_age_hours = (time.time() - target_path.stat().st_mtime) / 3600.0
                if mtime_age_hours <= max_staleness_hours:
                    payload = json.loads(target_path.read_text(encoding="utf-8"))
                    tiers = self.normalize_universe_tiers(payload)
                    for tier_id in ("SP_400", "RUT_2000"):
                        tiers[tier_id] = [
                            sym
                            for sym in tiers.get(tier_id, [])
                            if sym not in denylist
                            and not is_excluded_non_equity_instrument(symbol=sym)
                        ]
                    if any(tiers.values()):
                        return tiers
            except Exception as exc:
                logger.warning(
                    f"Failed loading active universe cache '{target_path}' ({exc}); refreshing live..."
                )
        return self.refresh_dynamic_universe(
            universe_path=target_path,
            excluded_tickers=denylist,
        )

    def sync_market_data_window(
        self,
        universe_map: Optional[Any] = None,
        held_tickers: Optional[Sequence[str]] = None,
        as_of_date: Optional[date] = None,
        benchmark_tickers: Sequence[str] = DEFAULT_BENCHMARKS,
    ) -> pd.DataFrame:
        """
        Stage 2 (`--stage ingest`):
        Loads `data/cache/active_universe.json` (refreshing if missing/stale when `universe_map`
        is omitted), unions with benchmark ETFs (`IWM`, `MDY`) and open portfolio positions,
        and executes the 500-day Parquet sliding-window sync with `t-1` Corporate Action reconciliation.
        """
        eval_date = as_of_date or date.today()
        denylist = self._load_excluded_tickers_denylist()

        if universe_map is not None:
            tiers = self.normalize_universe_tiers(universe_map)
            if not any(tiers.values()):
                tiers = self.load_or_refresh_universe(excluded_tickers=denylist)
        else:
            tiers = self.load_or_refresh_universe(excluded_tickers=denylist)

        required_symbols: Set[str] = set()
        for bench in benchmark_tickers:
            if isinstance(bench, str) and bench.strip():
                required_symbols.add(bench.strip().upper().replace(".", "-").replace("/", "-"))

        for held in held_tickers or ():
            if isinstance(held, str) and held.strip():
                required_symbols.add(held.strip().upper().replace(".", "-").replace("/", "-"))

        for tier_list in tiers.values():
            for sym in tier_list:
                clean_sym = sym.strip().upper().replace(".", "-").replace("/", "-")
                if (
                    clean_sym
                    and clean_sym not in denylist
                    and not is_excluded_non_equity_instrument(symbol=clean_sym)
                ):
                    required_symbols.add(clean_sym)

        sorted_universe = sorted(required_symbols)
        cached_df = self._load_cached_window(eval_date)

        if cached_df.empty:
            updated_df = self._hydrate_full_history(sorted_universe, eval_date)
        else:
            updated_df = self._incremental_delta_sync(cached_df, sorted_universe, eval_date)

        sanitized_df = self._sanitize_and_trim_window(updated_df, eval_date)
        self._save_cached_window(sanitized_df)
        return sanitized_df

    def sync_daily_market_window(
        self,
        state_store: MultiTenantStateStoreSchema,
        as_of_date: date,
    ) -> Tuple[pd.DataFrame, Set[str]]:
        active_indices: Dict[str, IndexConfigSchema] = {
            idx_id: cfg
            for idx_id, cfg in state_store.index_registry.items()
            if cfg.is_active
        }

        denylist = self._load_excluded_tickers_denylist()

        held_tickers: Set[str] = set()
        for portfolio in state_store.tenant_portfolios.values():
            held_tickers.update(t.strip().upper() for t in portfolio.open_positions.keys())

        benchmarks: List[str] = []
        tier_map: Dict[str, List[str]] = {}
        for idx_id, cfg in active_indices.items():
            benchmarks.append(cfg.benchmark_ticker.strip().upper())
            constituents = self.provider.fetch_index_constituents(idx_id)
            tier_map[idx_id] = [
                sym.strip().upper().replace(".", "-").replace("/", "-")
                for sym in constituents
                if sym.strip()
                and sym.strip().upper().replace(".", "-").replace("/", "-") not in denylist
                and not is_excluded_non_equity_instrument(
                    symbol=sym.strip().upper().replace(".", "-").replace("/", "-")
                )
            ]

        sanitized_df = self.sync_market_data_window(
            universe_map=tier_map,
            held_tickers=sorted(held_tickers),
            as_of_date=as_of_date,
            benchmark_tickers=benchmarks,
        )
        return sanitized_df, held_tickers

    def _hydrate_full_history(self, tickers: List[str], as_of_date: date) -> pd.DataFrame:
        if not tickers:
            return pd.DataFrame()
        calendar_lookback = int(self.max_window_bars * 1.52)
        start_date = as_of_date - timedelta(days=calendar_lookback)
        return self.provider.fetch_ohlcv_batch(
            tickers=tickers,
            start_date=start_date,
            end_date_inclusive=as_of_date,
        )

    def _incremental_delta_sync(
        self,
        cached_df: pd.DataFrame,
        universe_tickers: List[str],
        as_of_date: date,
    ) -> pd.DataFrame:
        cached_tickers = set(cached_df.index.get_level_values("ticker").unique())
        missing_tickers = sorted(set(universe_tickers) - cached_tickers)
        existing_tickers = sorted(set(universe_tickers) & cached_tickers)

        if existing_tickers:
            delta_start = as_of_date - timedelta(days=7)
            delta_df = self.provider.fetch_ohlcv_batch(
                tickers=existing_tickers,
                start_date=delta_start,
                end_date_inclusive=as_of_date,
            )
        else:
            delta_df = pd.DataFrame()

        corrupted_tickers = self._detect_corporate_actions(cached_df, delta_df)
        rehydrate_list = sorted(set(missing_tickers) | corrupted_tickers)

        if rehydrate_list:
            rehydrated_df = self._hydrate_full_history(rehydrate_list, as_of_date)
        else:
            rehydrated_df = pd.DataFrame()

        clean_cached = cached_df.loc[
            ~cached_df.index.get_level_values("ticker").isin(rehydrate_list)
        ]
        clean_delta = (
            delta_df.loc[~delta_df.index.get_level_values("ticker").isin(rehydrate_list)]
            if not delta_df.empty
            else pd.DataFrame()
        )

        frames = [f for f in (clean_cached, clean_delta, rehydrated_df) if not f.empty]
        if not frames:
            return pd.DataFrame()

        merged = pd.concat(frames, axis=0)
        merged = merged[~merged.index.duplicated(keep="last")].sort_index()
        return merged

    def _detect_corporate_actions(
        self,
        cached_df: pd.DataFrame,
        delta_df: pd.DataFrame,
    ) -> Set[str]:
        if delta_df.empty:
            return set()

        flagged_tickers: Set[str] = set()

        if "splits" in delta_df.columns and "dividends" in delta_df.columns:
            action_mask = (delta_df["splits"] != 0.0) | (delta_df["dividends"] != 0.0)
            if action_mask.any():
                flagged_tickers.update(
                    delta_df.loc[action_mask].index.get_level_values("ticker").unique()
                )

        common_index = cached_df.index.intersection(delta_df.index)
        if len(common_index) > 0:
            cached_closes = cached_df.loc[common_index, "close"]
            delta_closes = delta_df.loc[common_index, "close"]
            rel_diff = (delta_closes - cached_closes).abs() / cached_closes.replace(0, np.nan)
            discrepancy_mask = rel_diff > self.reconciliation_tolerance
            if discrepancy_mask.any():
                flagged_tickers.update(
                    rel_diff.loc[discrepancy_mask].index.get_level_values("ticker").unique()
                )

        return flagged_tickers

    def _sanitize_and_trim_window(self, df: pd.DataFrame, as_of_date: date) -> pd.DataFrame:
        if df.empty:
            return df

        df = df.loc[df.index.get_level_values("date") <= pd.Timestamp(as_of_date)]

        valid_bar_mask = (
            (df["close"] > 0.0)
            & (df["open"] > 0.0)
            & (df["low"] > 0.0)
            & (df["high"] >= df["low"])
            & (df["high"] >= df["open"])
            & (df["high"] >= df["close"])
            & (df["low"] <= df["open"])
            & (df["low"] <= df["close"])
            & (df["volume"] >= 0)
        )
        df = df.loc[valid_bar_mask].sort_index()
        df = df.groupby(level="ticker", group_keys=False).tail(self.max_window_bars)
        return df

    def _load_cached_window(self, as_of_date: date) -> pd.DataFrame:
        if not self.cache_path.exists():
            return pd.DataFrame()
        df = pd.read_parquet(self.cache_path)
        df = df.loc[df.index.get_level_values("date") <= pd.Timestamp(as_of_date)]
        return df.sort_index()

    def _save_cached_window(self, df: pd.DataFrame) -> None:
        if not df.empty:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            df.to_parquet(self.cache_path, engine="pyarrow", compression="snappy")

