"""Stonks — Streamlit Stock Screener App.

Run with: streamlit run src/stonks/app.py
"""

import json
import logging
import math
import re
import time
from collections.abc import Sequence
from datetime import datetime
from html import escape as _escape
from typing import Any

import pandas as pd  # type: ignore[import-untyped]
import streamlit as st

from stonks import report, report_view, sanity, worker
from stonks.advisor import render_advisor_tab
from stonks.backtest_view import (
    _RESULT_KEY,
    _SETTINGS_KEY,
    holdings_settings_from_summary,
    render_backtest_tab,
    render_sidebar_backtests,
    run_configured_backtest,
)
from stonks.config import (
    COLUMN_DISPLAY_NAMES,
    COLUMN_HELP,
    DEFAULT_PAGE_SIZE,
    ENUM_FILTER_COLUMNS,
    NUMERIC_FILTER_COLUMNS,
    PAGE_SIZE_OPTIONS,
    SCREENER_TABLE_MAX_HEIGHT,
    VIEW_PRESETS,
)
from stonks.correlation import (
    HIGH_CORRELATION_THRESHOLD,
    is_high_correlation,
    portfolio_correlation,
    portfolio_correlation_factor,
)
from stonks.detail_view import render_detail_page
from stonks.portfolio import (
    CONVERTIBLE_CURRENCIES,
    backtest_allocation,
    portfolio_snapshot,
    validate_lot,
)
from stonks.presets import POPULAR_SCREENS, default_screen
from stonks.source_links import gurufocus_url, stockanalysis_url
from stonks.store import SQLiteStore, is_stock_row

# Bumping this resets every keyed filter widget when a screen is loaded, so a
# preset's values replace whatever the previous screen left in session state.
_FILTER_EPOCH_KEY = "filter_widget_epoch"

logger = logging.getLogger(__name__)

# ── Page configuration ──────────────────────────────────────────────
st.set_page_config(
    page_title="Stonks",
    page_icon="📈",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ── Custom CSS ──────────────────────────────────────────────────────
st.markdown(
    """
<style>
/* Flat dark theme, mirroring the roomies dashboard: navy surfaces, hairline
   borders, no gradients or glow. Indigo stays the primary accent, and these
   selectors track Streamlit's rendered DOM, so re-check them on upgrades. */
:root {
    --bg-primary: #0b0f19;
    --bg-secondary: #0f172a;
    --bg-card: #1e293b;
    --accent-primary: #6366f1;
    --accent-soft: rgba(99, 102, 241, 0.12);
    --accent-border: rgba(99, 102, 241, 0.5);
    --text-primary: #f8fafc;
    --text-secondary: #94a3b8;
    --text-muted: #64748b;
    --border-color: rgba(255, 255, 255, 0.08);
    --success: #10b981;
    --danger: #ef4444;
    --warning: #f59e0b;
}

html, body, [class*="css"], .stMarkdown, .stText, p, span, li, label, div {
    color: var(--text-primary);
}

.stApp {
    background: var(--bg-primary) !important;
}

[data-testid="stHeader"] {
    background: transparent !important;
}

/* Let Streamlit's wide-mode spacing match the roomies dashboard; the only
   override is the clearance the fixed footer needs. */
.main .block-container {
    padding-bottom: 3.5rem !important;
}

/* Sidebar */
section[data-testid="stSidebar"] {
    background: var(--bg-secondary) !important;
    border-right: 1px solid var(--border-color) !important;
}

section[data-testid="stSidebar"] .block-container {
    padding-bottom: 3.5rem !important;
}

/* Headings */
h1, h2, h3 { color: var(--text-primary) !important; font-weight: 600 !important; }
h2 { border-bottom: 1px solid var(--border-color); padding-bottom: 8px; }

/* Masthead */
.sk-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 1.5rem;
    flex-wrap: wrap;
    padding: 0 0 1.5rem;
    margin-bottom: 1.8rem;
    border-bottom: 1px solid var(--border-color);
}

.sk-brand {
    display: flex;
    align-items: center;
    gap: 1.1rem;
}

.sk-mark {
    width: 56px;
    height: 56px;
    flex: none;
}

.sk-brand h1 {
    font-weight: 700;
    font-size: clamp(3rem, 5.5vw, 4rem);
    letter-spacing: -0.03em;
    line-height: 1;
    margin: 0 !important;
    padding: 0 !important;
    color: var(--text-primary);
}

.sk-meta {
    text-align: right;
}

.sk-meta p {
    margin: 0;
    color: var(--text-secondary);
    font-size: 0.85rem;
}

.custom-subtitle {
    font-size: 1.25rem;
    color: #a1a1aa;
    margin-bottom: 2.5rem;
    letter-spacing: -0.01em;
    font-weight: 400;
}

.sk-badges {
    display: flex;
    justify-content: flex-end;
    gap: 0.5rem;
    flex-wrap: wrap;
    margin-top: 0.5rem;
}

.sk-badge {
    font-size: 0.72rem;
    font-weight: 600;
    padding: 2px 10px;
    border-radius: 999px;
    border: 1px solid currentColor;
    white-space: nowrap;
}

.sk-badge-ok { color: #22c55e; }
.sk-badge-fail { color: #ef4444; }
.sk-badge-unknown { color: #94a3b8; }

/* Each provider badge carries its own refresh control. */
.st-key-sk-head {
    padding: 0 0 1.5rem;
    margin-bottom: 1.8rem;
    border-bottom: 1px solid var(--border-color);
}

.st-key-sk-badges {
    margin-top: 0.4rem;
}

.st-key-sk-badges [class*="st-key-provider-badge-"] {
    align-items: center;
}

.st-key-sk-badges [class*="st-key-provider-badge-"] [data-testid="stMarkdownContainer"] {
    display: inline-flex;
}

.st-key-sk-badges [data-testid="stMarkdownContainer"] p {
    margin: 0;
    line-height: 1;
}

.st-key-sk-badges [class*="st-key-provider-badge-"] button {
    min-height: 1.7rem;
    height: auto;
    padding: 0 0.5rem;
    border-radius: 999px;
    font-size: 0.9rem;
    line-height: 1;
    margin: 0;
}

.st-key-sk-badges [class*="st-key-provider-badge-"] button p {
    font-size: 0.9rem;
    line-height: 1;
}

.st-key-sk-head .sk-pipeline {
    text-align: right;
}

.sk-pipeline {
    margin-top: 0.4rem;
    color: var(--text-secondary);
    font-size: 0.66rem;
    letter-spacing: 0.02em;
    opacity: 0.7;
}

/* Screens and watchlist entries: flat rows, not nested cards, so the
   sidebar reads like roomies' file-and-control column. */
[class*="st-key-screen-"] {
    background: transparent;
    border: none;
    border-bottom: 1px solid var(--border-color);
    border-radius: 0;
    padding: 0.55rem 0;
    margin-bottom: 0;
    transition: background-color 0.15s ease;
}

[class*="st-key-screen-"]:hover {
    background: rgba(248, 250, 252, 0.03);
}

[class*="st-key-screen-"] .stButton > button {
    background: transparent;
    min-height: 2rem;
    padding: 0 0.5rem;
}

/* Sidebar entries are narrower than the main column: keep the row flush
   with the sidebar gutter and let its text shrink without overflowing. */
[data-testid="stSidebar"] [class*="st-key-screen-"] {
    padding: 0.45rem 0;
}

/* Sidebar expanders are section headings, not cards. */
[data-testid="stSidebar"] [data-testid="stExpander"] details {
    background: transparent;
    border: none;
    border-radius: 0;
}

[data-testid="stSidebar"] [data-testid="stExpander"] summary {
    padding-left: 0;
    padding-right: 0;
    font-size: 1rem !important;
}

[data-testid="stSidebar"] [data-testid="stExpanderDetails"] {
    padding-left: 0;
    padding-right: 0;
}

[data-testid="stSidebar"] [class*="st-key-screen-"] [data-testid="stHorizontalBlock"] {
    gap: 0.35rem;
    align-items: center;
    flex-wrap: nowrap;
}

[data-testid="stSidebar"] [class*="st-key-screen-"] [data-testid="stMarkdownContainer"] p {
    margin: 0;
    font-size: 0.82rem;
}

[data-testid="stSidebar"] [class*="st-key-screen-"] [data-testid="stCaptionContainer"] {
    font-size: 0.72rem;
    line-height: 1.25;
}

[data-testid="stSidebar"] [class*="st-key-screen-"] .stButton > button {
    min-width: 2.75rem;
    width: 2.75rem;
    flex: 0 0 2.75rem;
    min-height: 2.25rem;
    padding: 0;
    white-space: nowrap;
}

/* Metric cards: flat surfaces with high-contrast values, no glow */
[data-testid="stMetric"] {
    background: var(--bg-card);
    border: 1px solid var(--border-color);
    border-radius: 12px;
    padding: 16px;
    transition: border-color 0.2s ease;
}

[data-testid="stMetric"]:hover {
    border-color: var(--accent-border);
}

[data-testid="stMetricValue"] {
    color: var(--text-primary) !important;
    font-weight: 500;
    font-size: 2rem;
    letter-spacing: -0.01em;
    font-variant-numeric: lining-nums tabular-nums;
}

[data-testid="stMetricLabel"] {
    color: var(--text-secondary) !important;
    font-size: 0.85rem;
    font-weight: 500;
}

[data-testid="stMetricDelta"] {
    background: rgba(248, 250, 252, 0.06) !important;
    border-radius: 999px;
    padding: 0.25rem 0.75rem;
    font-size: 0.85rem;
    font-weight: 600;
}

/* Section headers */
.section-header {
    color: var(--text-primary);
    font-size: 1.1rem;
    font-weight: 600;
    margin-bottom: 0.75rem;
    padding-bottom: 0.5rem;
    border-bottom: 1px solid var(--border-color);
    display: flex;
    align-items: center;
    gap: 0.5rem;
}

/* Backtest: labelled sections inside the same surfaces */
.bt-section {
    color: var(--text-secondary);
    font-size: 0.72rem;
    font-weight: 700;
    letter-spacing: 0.12em;
    text-transform: uppercase;
    margin: 0.2rem 0 0.7rem;
}

/* Alerts banner: a card above the screener, hidden entirely when empty */
[class*="st-key-alerts-banner"] {
    background: var(--bg-card);
    border: 1px solid var(--accent-border);
    border-radius: 12px;
    padding: 0.9rem 1rem 0.4rem;
    margin-bottom: 1.2rem;
}

/* Symbol detail page: roomies surfaces — flat cards, hairline borders, tabular
   numbers, indigo only where it marks something. */
.sk-page-head {
    display: flex;
    align-items: baseline;
    gap: 0.75rem;
    flex-wrap: wrap;
    margin-bottom: 0.35rem;
}

.sk-page-ticker {
    color: var(--text-primary);
    font-size: 1.6rem;
    font-weight: 700;
    letter-spacing: -0.02em;
}

.sk-page-name {
    color: var(--text-secondary);
    font-size: 0.95rem;
    font-weight: 500;
}
.sk-source-links {
    display: inline-flex;
    gap: 0.75rem;
    font-size: 0.8rem;
}
.sk-source-links a {
    color: var(--accent-primary);
    text-decoration: none;
}
.sk-source-links a:hover {
    text-decoration: underline;
}
.sk-symbol {
    background: var(--bg-card);
    border: 1px solid var(--border-color);
    border-radius: 14px;
    padding: 1.3rem 1.4rem;
    margin-bottom: 1.3rem;
}

.sk-symbol-head {
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    gap: 1.5rem;
    flex-wrap: wrap;
}

.sk-quote-label {
    color: var(--text-muted);
    font-size: 0.68rem;
    text-transform: uppercase;
    letter-spacing: 0.07em;
}

.sk-price {
    color: var(--text-primary);
    font-size: 2.1rem;
    font-weight: 600;
    line-height: 1.15;
    font-variant-numeric: tabular-nums;
}

.sk-quote-meta {
    color: var(--text-secondary);
    font-size: 0.8rem;
    text-align: right;
    line-height: 1.7;
}

.sk-range {
    margin-top: 1.2rem;
}

.sk-range-track {
    position: relative;
    height: 6px;
    border-radius: 999px;
    background: rgba(248, 250, 252, 0.07);
}

.sk-range-fill {
    position: absolute;
    inset: 0 auto 0 0;
    border-radius: 999px;
    background: var(--accent-primary);
    opacity: 0.85;
}

.sk-range-dot {
    position: absolute;
    top: 50%;
    width: 12px;
    height: 12px;
    border-radius: 50%;
    background: var(--text-primary);
    border: 2px solid var(--accent-primary);
    transform: translate(-50%, -50%);
}

.sk-range-labels {
    display: flex;
    justify-content: space-between;
    color: var(--text-muted);
    font-size: 0.75rem;
    margin-top: 0.5rem;
    font-variant-numeric: tabular-nums;
}

.sk-pills {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(148px, 1fr));
    gap: 0.6rem;
    margin-bottom: 1.3rem;
}

.sk-pill {
    background: var(--bg-card);
    border: 1px solid var(--border-color);
    border-radius: 10px;
    padding: 0.7rem 0.85rem;
    display: flex;
    flex-direction: column;
    gap: 0.3rem;
}

.sk-pill-label {
    color: var(--text-muted);
    font-size: 0.66rem;
    text-transform: uppercase;
    letter-spacing: 0.07em;
}

.sk-pill-value {
    color: var(--text-primary);
    font-size: 1rem;
    font-weight: 600;
    font-variant-numeric: tabular-nums;
}

.sk-pill-value.up { color: var(--success); }
.sk-pill-value.down { color: var(--danger); }

.sk-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
    background: var(--bg-card);
    border: 1px solid var(--border-color);
    border-radius: 12px;
    overflow: hidden;
    margin-bottom: 1.3rem;
}

.sk-cell {
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    gap: 1rem;
    padding: 0.7rem 1rem;
    border-bottom: 1px solid rgba(248, 250, 252, 0.05);
}

.sk-cell-label {
    color: var(--text-muted);
    font-size: 0.78rem;
}

.sk-cell-value {
    color: var(--text-primary);
    font-weight: 600;
    font-size: 0.88rem;
    font-variant-numeric: tabular-nums;
}

.sk-card {
    background: var(--bg-card);
    border: 1px solid var(--border-color);
    border-radius: 12px;
    padding: 0.95rem 1.15rem;
    margin-bottom: 1.3rem;
}

.sk-card p {
    margin: 0;
    color: var(--text-secondary);
    font-size: 0.9rem;
    line-height: 1.65;
}

.sk-card-title {
    color: var(--text-muted);
    font-size: 0.68rem;
    text-transform: uppercase;
    letter-spacing: 0.07em;
    margin-bottom: 0.6rem;
}

.sk-card-text {
    margin: 0 0 0.5rem !important;
    color: var(--text-muted) !important;
    font-size: 0.78rem !important;
}

.sk-chart-head {
    display: flex;
    justify-content: space-between;
    align-items: center;
    margin-top: 1.2rem;
}

.sk-chart {
    height: 140px;
    margin-top: 0.5rem;
}

.sk-chart svg {
    display: block;
    width: 100%;
    height: 100%;
}

.sk-chart-change {
    font-size: 0.95rem;
    font-weight: 600;
    font-variant-numeric: tabular-nums;
    color: var(--text-secondary);
}

.sk-chart-change.up { color: var(--success); }
.sk-chart-change.down { color: var(--danger); }

.sk-kv {
    display: flex;
    justify-content: space-between;
    gap: 1rem;
    padding: 0.42rem 0;
    font-size: 0.85rem;
    border-bottom: 1px solid rgba(248, 250, 252, 0.05);
}

.sk-kv:last-child { border-bottom: none; }
.sk-kv-label { color: var(--text-muted); }
.sk-kv-value { color: var(--text-primary); font-weight: 500; text-align: right; }

.sk-news {
    display: flex;
    flex-direction: column;
    gap: 0.5rem;
    margin-bottom: 1.3rem;
}

.sk-news-item {
    display: block;
    background: var(--bg-card);
    border: 1px solid var(--border-color);
    border-radius: 10px;
    padding: 0.75rem 0.95rem;
    text-decoration: none !important;
    transition: border-color 0.15s ease;
}

.sk-news-item:hover { border-color: var(--accent-border); }

.sk-news-title {
    color: var(--text-primary);
    font-size: 0.9rem;
    font-weight: 500;
    line-height: 1.4;
}

.sk-news-meta {
    color: var(--text-muted);
    font-size: 0.75rem;
    margin-top: 0.3rem;
}

/* Pagination */
.pagination-info {
    color: var(--text-secondary);
    font-size: 0.85rem;
    text-align: center;
    padding: 0.5rem;
}

/* Buttons: card surface, border only */
.stButton > button {
    background: var(--bg-card);
    color: var(--text-primary);
    border: 1px solid var(--border-color);
    border-radius: 8px;
    font-weight: 500;
    transition: border-color 0.15s, background 0.15s, color 0.15s;
}

.stButton > button:hover {
    border-color: var(--accent-primary);
    background: var(--accent-soft);
    color: var(--accent-primary);
}

.stDownloadButton > button {
    border-radius: 8px !important;
    font-weight: 500 !important;
}

:focus-visible {
    outline: 2px solid var(--accent-primary) !important;
    outline-offset: 2px;
}

/* Data editor/table: roomies' card surface around the grid */
[data-testid="stDataFrame"] {
    border: 1px solid var(--border-color);
    border-radius: 12px;
    overflow: hidden;
}

/* Tabs: text only, underline marks active */
.stTabs [data-baseweb="tab-list"] {
    gap: 1.6rem;
    border-bottom: 1px solid var(--border-color);
}

.stTabs [data-baseweb="tab"] {
    background: none;
    padding: 0.6rem 0;
    height: auto;
    flex: 1 1 0;
    justify-content: center;
    min-width: 0;
    color: var(--text-secondary);
    font-weight: 500;
}

.stTabs [aria-selected="true"] {
    color: var(--text-primary);
}

[data-baseweb="tab-highlight"] {
    background: var(--accent-primary);
    height: 2px;
}

[data-baseweb="tab-border"] {
    display: none;
}

/* Alerts */
[data-testid="stAlert"] {
    background: var(--bg-card);
    border: 1px solid var(--border-color);
    border-radius: 8px;
    color: var(--text-primary);
}

/* Inputs */
.stTextInput > div > div,
.stTextInput div[data-baseweb="input"],
.stDateInput > div > div,
.stSelectbox div[data-baseweb="select"] > div,
.stMultiSelect div[data-baseweb="select"] > div {
    background: var(--bg-card);
    border: 1px solid var(--border-color);
    border-radius: 8px;
}

.stTextInput > div > div:focus-within,
.stTextInput div[data-baseweb="input"]:focus-within {
    border-color: var(--accent-primary);
    box-shadow: 0 0 0 2px var(--accent-soft);
}

/* Sliders */
.stSlider [data-baseweb="slider"] {
    color: var(--accent-primary);
}

/* Expander: a card like every other surface, not a tinted strip */
[data-testid="stExpander"] details {
    background: var(--bg-card);
    border: 1px solid var(--border-color);
    border-radius: 12px;
}

.streamlit-expanderHeader,
[data-testid="stExpander"] summary {
    font-weight: 600 !important;
    font-size: 0.95rem !important;
    background: transparent !important;
    border-radius: 12px !important;
}

/* Footer: pinned to the viewport, with content padded so it never overlaps */
.app-footer {
    position: fixed;
    left: 0;
    right: 0;
    bottom: 0;
    z-index: 100;
    text-align: center;
    color: var(--text-muted);
    font-size: 0.75rem;
    padding: 0.55rem 1.25rem;
    background: var(--bg-primary);
    border-top: 1px solid var(--border-color);
    margin: 0;
}

/* Scrollbar */
::-webkit-scrollbar {
    width: 8px;
    height: 8px;
}

::-webkit-scrollbar-track {
    background: var(--bg-primary);
}

::-webkit-scrollbar-thumb {
    background: #334155;
    border-radius: 4px;
}

::-webkit-scrollbar-thumb:hover {
    background: var(--text-muted);
}

/* Plotly chart containers */
.js-plotly-plot .plotly .main-svg {
    background: transparent !important;
}

/* Hide default Streamlit footer */
footer {
    display: none;
}
</style>
""",
    unsafe_allow_html=True,
)


# ── Initialize services (cached) ────────────────────────────────────
@st.cache_resource
def get_store() -> SQLiteStore:
    return SQLiteStore()


def open_symbol(symbol: str) -> None:
    """Switch the app to the detail page for `symbol`."""
    st.session_state["detail_symbol"] = symbol
    st.session_state["page"] = "detail"


def close_detail() -> None:
    """Return to the screener, leaving its filters and paging untouched."""
    st.session_state["page"] = "screener"
    # Streamlit keeps a dataframe's selection under its widget key, which cannot
    # be cleared directly; a new epoch gives both tables fresh keys instead.
    st.session_state["selection_epoch"] = st.session_state.get("selection_epoch", 0) + 1


def _table_key(name: str) -> str:
    """Widget key for a selectable table, versioned so Back clears selection."""
    return f"{name}_{st.session_state.get('selection_epoch', 0)}"


def _is_missing(val: object) -> bool:
    """True for None or NaN (pandas turns NULLs into NaN in the display frame)."""
    return val is None or (isinstance(val, float) and math.isnan(val))


def _fmt_flag(val: object) -> str:
    """Render the 13F flag, keeping explicit zero distinct from missing data."""
    if _is_missing(val):
        return "—"
    return "🐋" if val else "✗"


def _fmt_upside(val: float | None) -> str:
    """Render an upside with its direction: green for gains, red for losses."""
    if _is_missing(val) or val is None:
        return "—"
    return f"{'🟢' if val >= 0 else '🔴'} {val:+.1f}%"


def _fmt_current_ratio(val: float | None) -> str:
    """Render the current ratio in liquidity bands: tight, adequate, comfortable."""
    if _is_missing(val) or val is None:
        return "—"
    if val < 1.0:
        return f"🔴 {val:.2f}"
    if val < 1.5:
        return f"🟡 {val:.2f}"
    return f"🟢 {val:.2f}"


# The stored verdicts stay plain text (the advisor prompt and buy tiers match on
# them); the badge is only a display prefix.
_MODEL_AGREEMENT_BADGES: dict[str, str] = {
    "strong consensus": "🟢 Strong Consensus",
    "moderate value": "🟡 Moderate Value",
    "model divergence / outlier": "🔴 Divergence / Outlier",
    "cyclical distorted": "🟣 Cyclical Distorted",
    "unrated / insufficient data": "⚪ Insufficient Data",
}


def _fmt_model_agreement(val: object) -> str:
    """Render the model-agreement verdict with a badge matching its strength."""
    if _is_missing(val):
        return "—"
    text = str(val).strip()
    if not text:
        return "—"
    return _MODEL_AGREEMENT_BADGES.get(text.lower(), text)


def _fmt_market_cap(val: float | None) -> str:
    """Format market cap in human-readable form."""
    if _is_missing(val) or val is None:
        return "—"
    if val >= 1_000_000:
        return f"{val / 1_000_000:.2f}T"
    if val >= 1_000:
        return f"{val / 1_000:.2f}B"
    return f"{val:.2f}M"


def _fmt_pct(val: float | None) -> str:
    """Format a percentage value."""
    if _is_missing(val):
        return "—"
    return f"{val:.2f}%"


def _fmt_number(val: float | None, decimals: int = 2) -> str:
    """Format a generic number."""
    if _is_missing(val):
        return "—"
    return f"{val:,.{decimals}f}"


def _money(val: float | None, currency: str) -> str:
    """Format an amount in its own currency, or a dash when unavailable."""
    return "—" if val is None or _is_missing(val) else f"{val:,.2f} {currency}"


def _eur_money(usd: float | None, rate: float | None) -> str:
    """Format a USD total as EUR with the snapshot's EUR→USD rate."""
    if usd is None or rate is None or _is_missing(usd):
        return "—"
    return f"€{usd / rate:,.2f}"


def _signed_eur_money(usd: float | None, rate: float | None) -> str:
    """Format a USD gain or loss as signed EUR with the snapshot's rate."""
    if usd is None or rate is None or _is_missing(usd):
        return "—"
    amount = usd / rate
    return f"{'-' if amount < 0 else '+'}€{abs(amount):,.2f}"


_LOW_CORRELATION_THRESHOLD = 0.40


def _correlation_value(value: float | None) -> str:
    """Format the correlation card's value in a green/orange/red level band."""
    if value is None or _is_missing(value):
        return "—"
    if value >= HIGH_CORRELATION_THRESHOLD:
        color = "red"
    elif value >= _LOW_CORRELATION_THRESHOLD:
        color = "orange"
    else:
        color = "green"
    return f":{color}[{value:+.2f}]"


def _fmt_cyclical_risk(val: object) -> str:
    """Render the cyclical peak flag as a warning badge."""
    if _is_missing(val) or val is None:
        return "—"
    return "⚠️ Peak" if val else ""


def _fmt_correlation(value: object) -> str:
    """Render a coefficient, flagging values at or above the high-correlation cutoff."""
    if (
        _is_missing(value)
        or isinstance(value, bool)
        or not isinstance(value, (int, float))
    ):
        return "—"
    number = float(value)
    prefix = "⚠️ " if is_high_correlation(number) else ""
    return f"{prefix}{number:+.2f}"


def _format_display_frame(frame: pd.DataFrame) -> pd.DataFrame:
    """Return a formatted copy; sorting and filtering stay on the raw values."""
    display = frame.copy()
    for col in display.columns:
        if col == "13F Whale":
            display[col] = display[col].apply(_fmt_flag)
        elif col == "Cyclical Peak Risk":
            display[col] = display[col].apply(_fmt_cyclical_risk)
        elif col == "Market Cap":
            display[col] = display[col].apply(_fmt_market_cap)
        elif (
            col.endswith(("Upside Low %", "Upside High %"))
            and col.startswith(("DCF", "Lynch"))
        ) or col in (
            "DCF Fair Value Low",
            "DCF Fair Value High",
            "Lynch Fair Value Low",
            "Lynch Fair Value High",
        ):
            is_upside = "Upside" in col
            display[col] = display.apply(
                lambda row, column=col, upside=is_upside: (
                    "Unavailable"
                    if pd.isna(row[column])
                    else _fmt_pct(row[column])
                    if upside
                    else _fmt_number(row[column], 2)
                ),
                axis=1,
            )
        elif col in ("PT Upside", "DCF Upside %", "Lynch Upside %", "Avg Upside %"):
            display[col] = display[col].apply(_fmt_upside)
        elif col == "Short-Term Liquidity":
            display[col] = display[col].apply(_fmt_current_ratio)
        elif col == "Valuation Agreement":
            display[col] = display[col].apply(_fmt_model_agreement)
        elif col == "Portfolio Correlation":
            display[col] = display[col].apply(_fmt_correlation)
        elif col in ("DCF Upside Range", "Lynch Upside Range"):
            continue
        elif "%" in col or "Upside" in col or "Short" in col:
            display[col] = display[col].apply(_fmt_pct)
        elif col in (
            "P/E",
            "PE Ratio",
            "P/B",
            "P/S",
            "PEG",
            "EV/EBITDA",
            "EV/EBITDA^",
            "Beta",
            "DCF Fair Value",
            "Lynch Fair Value",
        ):
            display[col] = display[col].apply(lambda x: _fmt_number(x, 2))
    return display


def _valuation_range_text(row: dict[str, Any] | pd.Series, prefix: str) -> str:
    """Render both model-spread endpoints, including for a single estimate."""
    count = row.get(f"{prefix}_model_count", 0)
    if _is_missing(count) or count == 0:
        return "Unavailable"
    low = row.get(f"{prefix}_fair_value_low")
    high = row.get(f"{prefix}_fair_value_high")
    if _is_missing(low) or _is_missing(high):
        return "Unavailable"
    return f"{_fmt_number(low, 2)} – {_fmt_number(high, 2)}"


def _valuation_upside_range_text(row: dict[str, Any] | pd.Series, prefix: str) -> str:
    """Render upside endpoints consistently with the fair-value range."""
    count = row.get(f"{prefix}_model_count", 0)
    low = row.get(f"{prefix}_upside_low_pct")
    high = row.get(f"{prefix}_upside_high_pct")
    if _is_missing(count) or count == 0 or _is_missing(low) or _is_missing(high):
        return "Unavailable"
    low_text = _fmt_pct(low)
    return f"{low_text} – {_fmt_pct(high)}"


# Green, blue and amber tints grade how many of the five buy signals line up.
_SCREENER_TINTS: dict[int, str] = {
    1: "rgba(16, 185, 129, 0.16)",
    2: "rgba(56, 189, 248, 0.14)",
    3: "rgba(245, 158, 11, 0.12)",
}


def _screener_buy_tier(row: dict[str, Any]) -> int:
    """Grade a screener row by how many of the five buy signals agree.

    The grades live in `report.buy_tier` so the advisor prompt and the table
    tints cannot drift apart; 0 means no tint.
    """
    return report.buy_tier(row)


def _prune_filters(filters: dict[str, Any]) -> dict[str, Any]:
    """Drop filter entries that cannot constrain anything."""
    pruned: dict[str, Any] = {}
    for col, spec in filters.items():
        if not isinstance(spec, dict):
            continue
        cleaned = {key: value for key, value in spec.items() if value is not None}
        if not cleaned:
            continue
        if "values" in cleaned and not cleaned["values"]:
            continue
        pruned[col] = cleaned
    return pruned


def apply_screen_state(screen: dict[str, Any]) -> None:
    """Load a screen's filters, view and sorting into the session, consistently."""
    st.session_state["active_filters"] = _prune_filters(screen.get("filters") or {})
    st.session_state["view_preset"] = screen.get("view_preset", "Overview")
    sort_column = screen.get("sort_column")
    sort_ascending = screen.get("sort_ascending", True)
    st.session_state["sort_column"] = sort_column
    st.session_state["sort_ascending"] = sort_ascending
    # The sort widgets have their own browser-side state. Set it explicitly so
    # the first render after loading a screen uses the screen's sort instead of
    # a stale value that only reappears on the next interaction.
    st.session_state["sort_select"] = (
        COLUMN_DISPLAY_NAMES.get(sort_column, sort_column)
        if sort_column in NUMERIC_FILTER_COLUMNS
        else "None"
    )
    st.session_state["sort_order"] = "Ascending" if sort_ascending else "Descending"
    st.session_state["current_page"] = 1
    # Bump the filter widget epoch so keyed widgets re-initialize from the
    # freshly loaded screen instead of keeping stale values from a previous
    # preset/saved screen.
    st.session_state[_FILTER_EPOCH_KEY] = (
        int(st.session_state.get(_FILTER_EPOCH_KEY) or 0) + 1
    )


FAIR_VALUE_REFRESH_WINDOW_HOURS = 24


def provider_state(
    sync_info: dict[str, Any],
    *,
    label: str,
    key: str,
    window_hours: int = FAIR_VALUE_REFRESH_WINDOW_HOURS,
    now: float | None = None,
) -> sanity.Badge:
    """Show one provider's last refresh and any recorded error."""
    moment = now if now is not None else time.time()
    success_at = sync_info.get(f"last_{key}_success_at")
    error = str(sync_info.get(f"last_{key}_error") or "").strip()
    if not success_at:
        detail = f"No {label} refresh recorded."
        if error:
            return sanity.Badge("fail", label, f"{detail} Last error: {error}")
        return sanity.Badge("unknown", label, detail)
    try:
        age = max(0.0, moment - float(success_at))
    except (TypeError, ValueError):
        return sanity.Badge("unknown", label, "Unreadable refresh timestamp.")

    if age < 3600:
        age_text = f"{int(age // 60)}m"
    else:
        age_text = f"{int(age // 3600)}h {int((age % 3600) // 60)}m"
    detail = f"Last refreshed {age_text} ago."
    if error:
        return sanity.Badge("fail", label, f"{detail} Last error: {error}")
    if age > window_hours * 3600:
        return sanity.Badge(
            "unknown",
            label,
            f"{detail} Older than the {window_hours}h freshness window.",
        )
    return sanity.Badge("ok", label, detail)


def _pipeline_summary(sync_info: dict[str, Any]) -> str:
    """One quiet line of pipeline coverage stats for under the masthead badges."""
    try:
        last_run = float(sync_info["last_run"])
        total = int(sync_info["total_symbols"])
        success = int(sync_info["success_count"])
        fundamentals = int(sync_info["fundamentals_count"])
        failed = int(sync_info["failed_count"])
    except (KeyError, TypeError, ValueError):
        return ""
    if total <= 0:
        return ""
    parts = [
        f"{success / total * 100:.0f}% universe",
        f"{fundamentals / total * 100:.0f}% fundamentals",
        f"{success:,} local hits",
        f"{failed} misses",
        f"run {datetime.fromtimestamp(last_run).strftime('%H:%M')}",
    ]
    return " · ".join(parts)


def _visible_symbols(store: SQLiteStore) -> list[str]:
    """The symbols on screen right now: a detail ticker or the current page."""
    if st.session_state.get("page") == "detail":
        symbol = st.session_state.get("detail_symbol")
        return [str(symbol)] if symbol else []
    rows, _, _ = store.get_stocks(
        filters=st.session_state.get("active_filters") or {},
        search_query=st.session_state.get("search_query") or "",
        page=int(st.session_state.get("current_page") or 1),
        page_size=int(st.session_state.get("page_size") or DEFAULT_PAGE_SIZE),
    )
    return [str(row["symbol"]) for row in rows if row.get("symbol")]


def _manual_refresh(store: SQLiteStore, key: str) -> None:
    """Refresh one provider now and record its health for the badge."""
    if key == "gurufocus":
        worker.enrich_gurufocus_values(store, symbols=_visible_symbols(store))
    else:
        # StockAnalysis and HedgeFollow expose whole-market feeds only, so their
        # manual refresh is the same full sync the background worker runs.
        worker.job()


def render_header(store: SQLiteStore) -> None:
    """Render the masthead: brand on the left, evidence-backed badges on the right."""
    sync_info = store.get_last_sync_info()
    sync_info["last_sync_status"] = store.get_metadata("last_sync_status")
    sync_info["last_successful_sync_at"] = store.get_metadata("last_successful_sync_at")
    sync_info["last_sync_error"] = store.get_metadata("last_sync_error")
    sync_info["next_sync_at"] = store.get_metadata("next_sync_at")
    for key in (
        "last_stockanalysis_success_at",
        "last_stockanalysis_error",
        "last_gurufocus_success_at",
        "last_gurufocus_error",
        "last_hedgefollow_success_at",
        "last_hedgefollow_error",
    ):
        sync_info[key] = store.get_metadata(key)
    provider_badges = (
        (
            "stockanalysis",
            provider_state(sync_info, label="StockAnalysis", key="stockanalysis"),
        ),
        (
            "gurufocus",
            provider_state(sync_info, label="Fair Values", key="gurufocus"),
        ),
        (
            "hedgefollow",
            provider_state(sync_info, label="HedgeFollow", key="hedgefollow"),
        ),
    )
    summary = _pipeline_summary(sync_info)
    with st.container(key="sk-head"):
        brand_col, meta_col = st.columns([3, 2], vertical_alignment="center")
        with brand_col:
            st.markdown(
                """
    <div class="sk-brand">
        <svg class="sk-mark" viewBox="0 0 56 56" fill="none" aria-hidden="true">
            <path d="M8 48V8M8 48h40" stroke="#6366f1" stroke-width="3.5" stroke-linecap="round"/>
            <path d="M16 37l9-9 7 6 12-13" stroke="#6366f1" stroke-width="3.5" stroke-linecap="round" stroke-linejoin="round"/>
            <circle cx="44" cy="21" r="4" fill="#6366f1"/>
        </svg>
        <h1>Stonks</h1>
    </div>
    """,
                unsafe_allow_html=True,
            )
        with meta_col:
            with st.container(
                key="sk-badges",
                horizontal=True,
                horizontal_alignment="right",
                vertical_alignment="center",
            ):
                for key, badge in provider_badges:
                    with st.container(
                        key=f"provider-badge-{key}",
                        horizontal=True,
                        vertical_alignment="center",
                        width="content",
                    ):
                        st.markdown(
                            f'<span class="sk-badge sk-badge-{badge.level}" '
                            f'title="{_escape(badge.detail)}">'
                            f"{_escape(badge.label)}</span>",
                            unsafe_allow_html=True,
                        )
                        if st.button(
                            "⟳",
                            key=f"sync_{key}",
                            help=(
                                "Refresh fair values for the visible symbols"
                                if key == "gurufocus"
                                else f"Refresh {badge.label} now"
                            ),
                            type="secondary",
                        ):
                            with st.spinner(f"Refreshing {badge.label}…"):
                                _manual_refresh(store, key)
                            st.rerun()
            if summary:
                st.markdown(
                    f'<div class="sk-pipeline">{_escape(summary)}</div>',
                    unsafe_allow_html=True,
                )
    st.markdown(
        '<p class="custom-subtitle">Analyze stocks, trends, and opportunities.</p>',
        unsafe_allow_html=True,
    )


def _slug(text: str) -> str:
    """Turn a screen name into a CSS-safe key fragment."""
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def _describe_screen(screen: dict[str, Any]) -> str:
    """One-line summary of a saved screen's shape."""
    parts = [f"{screen.get('view_preset') or 'Overview'} view"]
    filters = screen.get("filters") or {}
    parts.append(f"{len(filters)} filters" if filters else "no filters")
    if screen.get("sort_column"):
        display = COLUMN_DISPLAY_NAMES.get(screen["sort_column"], screen["sort_column"])
        direction = "desc" if not screen.get("sort_ascending", True) else "asc"
        parts.append(f"sorted by {display} ({direction})")
    return " · ".join(parts)


def _screen_column_ratios(_allow_delete: bool) -> list[int]:
    """Reserve two square action slots in every screen card so titles align."""
    return [3, 1, 1]


def _screen_card(
    key: str,
    title: str,
    description: str | None,
    *,
    allow_delete: bool = False,
) -> tuple[bool, bool]:
    """Render one screen as a card and return (load_clicked, delete_clicked)."""
    with st.container(key=f"screen-{key}"):
        cols = st.columns(_screen_column_ratios(allow_delete))
        with cols[0]:
            st.markdown(f"**{title}**")
            if description:
                st.caption(description)
        with cols[1]:
            load = st.button("▶", key=f"load_screen_{key}", help="Load this screen")
        delete = False
        if allow_delete:
            with cols[2]:
                delete = st.button("🗑", key=f"del_screen_{key}", help="Delete")
    return load, delete


def render_sidebar_filters() -> dict[str, Any]:
    """Render the sidebar filter builder without requiring df."""
    with st.sidebar:
        # ── Section label ────────────────────────────────────────
        st.subheader("Screeners")

        # ── Popular Screeners ────────────────────────────────────
        with st.expander("Popular Screeners", expanded=False):
            for preset in POPULAR_SCREENS:
                load, _ = _screen_card(
                    f"popular-{_slug(preset['name'])}",
                    preset["name"],
                    preset["description"],
                )
                if load:
                    apply_screen_state(preset)
                    st.rerun()

        # ── Saved Screeners ──────────────────────────────────────
        store = get_store()
        with st.expander("Saved Screeners", expanded=False):
            for screen in store.list_screens():
                load, delete = _screen_card(
                    f"saved-{_slug(screen['name'])}",
                    screen["name"],
                    _describe_screen(screen),
                    allow_delete=True,
                )
                if load:
                    apply_screen_state(screen)
                    st.rerun()
                if delete:
                    store.delete_screen(screen["name"])
                    st.rerun()

            # Save current filters
            st.divider()
            save_name = st.text_input(
                "Screen name", key="save_screen_name", placeholder="My Screen"
            )
            if st.button(
                "💾 Save Current Filters",
                key="save_screen_btn",
                width="stretch",
            ):
                if save_name:
                    current_filters = _prune_filters(
                        st.session_state.get("active_filters", {})
                    )
                    view_preset = st.session_state.get("view_preset", "Overview")
                    sort_col = st.session_state.get("sort_column")
                    sort_asc = st.session_state.get("sort_ascending", True)
                    store.save_screen(
                        save_name, current_filters, view_preset, sort_col, sort_asc
                    )
                    st.toast(f"✅ Screen '{save_name}' saved!", icon="💾")
                else:
                    st.warning("Please enter a name.")

    return st.session_state.get("active_filters", {})  # type: ignore[no-any-return]


def render_top_filters() -> dict[str, Any]:
    """Render numeric and category filters in a grid above the stock view."""
    filters = st.session_state.get("active_filters", {}).copy()
    # Every widget key carries the screen epoch so loading a screen rebuilds the
    # widgets from its values instead of reusing the previous screen's state.
    epoch = int(st.session_state.get(_FILTER_EPOCH_KEY) or 0)
    store = get_store()
    available_numeric = [c for c in NUMERIC_FILTER_COLUMNS]
    available_enum = [c for c in ENUM_FILTER_COLUMNS]

    with st.expander("🎯 Filters", expanded=False):
        # ── Filter Top Bar ───────────────────────────────────────
        ctrl_col1, ctrl_col2, ctrl_col3 = st.columns([1, 2, 1])

        with ctrl_col1:
            # Dropdown to add a new filter
            filter_to_add = st.selectbox(
                "➕ Add Filter",
                options=[""]
                + [COLUMN_DISPLAY_NAMES.get(c, c) for c in available_numeric],
                key=f"add_filter_dropdown_{epoch}",
            )
            if filter_to_add:
                # Find the column key for the display name
                col_key = next(
                    (k for k, v in COLUMN_DISPLAY_NAMES.items() if v == filter_to_add),
                    filter_to_add,
                )
                if col_key not in filters:
                    filters[col_key] = {"min": None, "max": None}
                    st.session_state["active_filters"] = filters
                    st.rerun()

        with ctrl_col2:
            search_query = st.text_input(
                "🔍 Search symbols",
                value=st.session_state.get("search_query", ""),
                placeholder="Symbol or company name...",
                key=f"search_input_top_{epoch}",
            )
            st.session_state["search_query"] = search_query

        with ctrl_col3:
            st.markdown("<br>", unsafe_allow_html=True)
            if st.button("🧹 Reset All", key="reset_filters_top", width="stretch"):
                st.session_state["active_filters"] = {}
                st.session_state["search_query"] = ""
                st.session_state["current_page"] = 1
                st.session_state[_FILTER_EPOCH_KEY] = (
                    int(st.session_state.get(_FILTER_EPOCH_KEY) or 0) + 1
                )
                st.rerun()

        # ── Category Filters ──────────────────────────────────────
        col_cat1, col_cat2, col_cat3, col_cat4 = st.columns(4)
        cat_cols = [col_cat1, col_cat2, col_cat3, col_cat4]

        for i, col in enumerate(available_enum):
            unique_vals = store.get_unique_values(col)
            if not unique_vals:
                continue

            with cat_cols[i % 4]:
                selected = st.multiselect(
                    COLUMN_DISPLAY_NAMES.get(col, col),
                    options=unique_vals,
                    default=filters.get(col, {}).get("values", []),
                    key=f"top_filter_enum_{epoch}_{col}",
                )
                if selected:
                    filters[col] = {"values": selected}
                elif col in filters and "values" in filters[col]:
                    del filters[col]

        st.divider()

        # ── Filter Grid ──────────────────────────────────────────
        st.markdown('<div class="filter-grid">', unsafe_allow_html=True)

        # We'll use columns to simulate a grid because Streamlit doesn't support raw grid well
        active_cols = sorted([c for c in filters if c in NUMERIC_FILTER_COLUMNS])

        if active_cols:
            rows = (len(active_cols) + 2) // 3  # 3 columns
            for i in range(rows):
                cols = st.columns(3)
                for j in range(3):
                    idx = i * 3 + j
                    if idx < len(active_cols):
                        col = active_cols[idx]
                        display_name = COLUMN_DISPLAY_NAMES.get(col, col)
                        spec = filters.get(col, {})

                        with cols[j]:
                            st.markdown(f"**{display_name}**")
                            c_min, c_max, c_del = st.columns([4, 4, 1])
                            with c_min:
                                min_val = st.number_input(
                                    "Min",
                                    value=float(spec.get("min"))
                                    if spec.get("min") is not None
                                    else None,
                                    key=f"top_min_{epoch}_{col}",
                                    label_visibility="collapsed",
                                    placeholder="Min",
                                )
                            with c_max:
                                max_val = st.number_input(
                                    "Max",
                                    value=float(spec.get("max"))
                                    if spec.get("max") is not None
                                    else None,
                                    key=f"top_max_{epoch}_{col}",
                                    label_visibility="collapsed",
                                    placeholder="Max",
                                )
                            with c_del:
                                # Spacer
                                st.markdown(
                                    '<div style="height: 0.5rem"></div>',
                                    unsafe_allow_html=True,
                                )
                                if st.button(
                                    "✕",
                                    key=f"del_filter_{epoch}_{col}",
                                    help=f"Remove {display_name} filter",
                                ):
                                    del filters[col]
                                    st.session_state["active_filters"] = filters
                                    st.rerun()

                            # Update filters dict
                            new_spec = {}

                            if min_val is not None:
                                new_spec["min"] = min_val

                            if max_val is not None:
                                new_spec["max"] = max_val

                            # Update local filters dict; caller will sync to session state
                            filters[col] = new_spec

        st.markdown("</div>", unsafe_allow_html=True)

        # Apply button & Update session state
        st.session_state["active_filters"] = filters

        if st.button("Apply", key="apply_top", type="primary", width="stretch"):
            st.session_state["active_filters"] = _prune_filters(filters)
            st.session_state["current_page"] = 1
            st.rerun()

    return filters  # type: ignore[no-any-return]


def _column_help_config(
    display_columns: Sequence[str],
) -> dict[str, Any]:
    """Header tooltips for the on-screen columns, from the shared glossary."""
    help_by_label = {
        COLUMN_DISPLAY_NAMES.get(column, column): text
        for column, text in COLUMN_HELP.items()
    }
    config: dict[str, Any] = {}
    for label in display_columns:
        if label not in help_by_label:
            continue
        if label in {"StockAnalysis", "GuruFocus"}:
            config[label] = st.column_config.LinkColumn(
                label,
                width="small",
                display_text="Open",
                help=help_by_label[label],
            )
        else:
            config[label] = st.column_config.Column(label, help=help_by_label[label])
    return config


def _sync_time_text(raw: str | None) -> str:
    """Render a stored sync timestamp, tolerating malformed metadata."""
    if not raw:
        return "never"
    try:
        return datetime.fromtimestamp(float(raw)).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OverflowError, OSError):
        return "an unknown time"


def _screener_table_height(row_count: int) -> int:
    """Cap the table so page chrome stays visible in a normal viewport.

    Streamlit's grid uses 35px rows; the extra row leaves room for the header.
    """
    return min(35 * row_count + 35, SCREENER_TABLE_MAX_HEIGHT)


def render_screener_table() -> None:
    """Render the main screener table with controls using DB-level filtering."""
    store = get_store()

    ctrl_col1, ctrl_col2, ctrl_col3, ctrl_col4 = st.columns([2, 2, 1, 1])

    with ctrl_col1:
        view_preset = st.selectbox(
            "📋 View",
            options=list(VIEW_PRESETS.keys()),
            index=list(VIEW_PRESETS.keys()).index(
                st.session_state.get("view_preset", "Overview")
            ),
            key="view_preset_select",
        )
        st.session_state["view_preset"] = view_preset

    with ctrl_col2:
        sort_options = ["None"] + [
            COLUMN_DISPLAY_NAMES.get(c, c) for c in NUMERIC_FILTER_COLUMNS
        ]
        sort_keys = ["None"] + NUMERIC_FILTER_COLUMNS

        current_sort = st.session_state.get("sort_column")
        sort_idx = 0
        if current_sort and current_sort in sort_keys:
            sort_idx = sort_keys.index(current_sort)

        sort_selection = st.selectbox(
            "📊 Sort by",
            options=sort_options,
            index=sort_idx,
            key="sort_select",
        )
        sort_column = (
            sort_keys[sort_options.index(sort_selection)]
            if sort_selection != "None"
            else None
        )
        st.session_state["sort_column"] = sort_column

    with ctrl_col3:
        sort_ascending = st.selectbox(
            "Order",
            options=["Ascending", "Descending"],
            index=0 if st.session_state.get("sort_ascending", True) else 1,
            key="sort_order",
        )
        st.session_state["sort_ascending"] = sort_ascending == "Ascending"

    with ctrl_col4:
        page_size = st.selectbox(
            "Per page",
            options=PAGE_SIZE_OPTIONS,
            index=PAGE_SIZE_OPTIONS.index(
                st.session_state.get("page_size", DEFAULT_PAGE_SIZE)
            ),
            key="page_size_select",
        )
        st.session_state["page_size"] = page_size

    active_filters = st.session_state.get("active_filters", {})
    search_query = st.session_state.get("search_query", "")
    current_page = st.session_state.get("current_page", 1)
    sort_ascending = st.session_state.get("sort_ascending", True)

    query_key = json.dumps(
        {
            "filters": active_filters,
            "search": search_query,
            "sort_column": sort_column,
            "sort_ascending": sort_ascending,
        },
        sort_keys=True,
        default=str,
    )
    # A new query must not inherit a row selection from the previous result set.
    # A worker sync leaves the query unchanged, so it does not clear selections.
    if st.session_state.get("_screener_query_key") != query_key:
        st.session_state["_screener_query_key"] = query_key
        st.session_state["_screener_query_epoch"] = (
            int(st.session_state.get("_screener_query_epoch", 0)) + 1
        )
        st.session_state["current_page"] = 1
        current_page = 1

    result = store.get_stocks(
        filters=active_filters,
        search_query=search_query,
        sort_column=sort_column,
        sort_ascending=sort_ascending,
        page=current_page,
        page_size=page_size,
    )
    page_rows, total_pages, total_matching = result

    if result.warnings:
        st.warning("\n".join(f"⚠️ {warning}" for warning in result.warnings))

    current_page = max(1, min(int(current_page), total_pages))
    st.session_state["current_page"] = current_page

    if store.get_metadata("last_sync_status") == "failed":
        error = store.get_metadata("last_sync_error") or "unknown error"
        since = _sync_time_text(store.get_metadata("last_successful_sync_at"))
        st.error(
            f"⚠️ **Last background sync failed** ({error}). "
            f"Showing the snapshot from {since}."
        )

    if total_matching == 0 and (active_filters or search_query):
        st.warning("⚠️ **No stocks match your current filters.**")

    preset_cols = VIEW_PRESETS.get(view_preset, [])
    if not preset_cols:
        visible_cols = [
            "symbol",
            "description",
            "exchange",
            "market_cap",
            "price",
            "pe_ratio",
            "dividend_yield_pct",
            "beta",
        ]
    else:
        visible_cols = [c for c in preset_cols]
    visible_cols = list(
        dict.fromkeys([*visible_cols, "stockanalysis_link", "gurufocus_link"])
    )

    if not page_rows:
        st.info("No stocks to display. Run the worker to populate data.")
        return

    page_df = pd.DataFrame(page_rows)
    page_df["stockanalysis_link"] = page_df["symbol"].map(stockanalysis_url)
    page_df["gurufocus_link"] = page_df["symbol"].map(gurufocus_url)
    for prefix in ("dcf", "lynch"):
        page_df[f"{prefix}_fair_value_range"] = page_df.apply(
            lambda row, key=prefix: _valuation_range_text(row, key), axis=1
        )
        page_df[f"{prefix}_upside_range"] = page_df.apply(
            lambda row, key=prefix: _valuation_upside_range_text(row, key), axis=1
        )

    raw_symbols = [row.get("symbol") for row in page_rows]

    # Correlation is a per-page virtual column: never a SQL filter or a sort key.
    if "portfolio_correlation" in visible_cols:
        positions = store.get_positions()
        if positions:
            st.caption(
                f"⚠️ marks correlation at or above {HIGH_CORRELATION_THRESHOLD:.2f} "
                "with the portfolio."
            )
            summary, _ = portfolio_snapshot(store, include_history=False)
            correlations = {
                symbol: portfolio_correlation(store, symbol, summary, positions)
                for symbol in raw_symbols
                if symbol
            }
            page_df["portfolio_correlation"] = page_df["symbol"].map(correlations)

    watchlist_symbols = set(store.get_watchlist_symbols())
    if "symbol" in page_df.columns:
        page_df["symbol"] = page_df["symbol"].apply(
            lambda x: f"⭐ {x}" if x in watchlist_symbols else x
        )

    rename_map = {
        c: COLUMN_DISPLAY_NAMES.get(c, c) for c in visible_cols if c in page_df.columns
    }
    visible_cols = [c for c in visible_cols if c in page_df.columns]
    display_df = page_df[visible_cols].rename(columns=rename_map)

    display_df = _format_display_frame(display_df)
    row_count = len(display_df)
    tint_colors = [
        _SCREENER_TINTS.get(_screener_buy_tier(record))
        for record in page_df.to_dict("records")
    ]
    if any(tint_colors):

        def _tint_row(row: pd.Series) -> list[str]:
            color = tint_colors[int(row.name)]
            return [f"background-color: {color}" if color else ""] * len(row)

        display_df = display_df.style.apply(_tint_row, axis=1)

    # The report speaks for the whole filtered universe, not just this page.
    report_rows, _, _ = store.get_stocks(
        filters=active_filters,
        search_query=search_query,
        sort_column=sort_column,
        sort_ascending=sort_ascending,
        page=1,
        page_size=max(total_matching, 1),
    )
    prompt = report.screener_report_prompt(
        report_rows, total_matching, active_filters, search_query, view_preset
    )
    report_view.render_llm_report(
        scope_key="screener-llm-report",
        heading="🧠 AI report",
        prompt=prompt,
    )
    selection = st.dataframe(
        display_df,
        width="stretch",
        hide_index=True,
        height=_screener_table_height(row_count),
        column_config=_column_help_config(list(display_df.columns)),
        on_select="rerun",
        selection_mode="single-row",
        key=(
            f"{_table_key('screener_table')}"
            f"_q{int(st.session_state.get('_screener_query_epoch', 0))}"
            f"_p{int(current_page)}"
        ),
    )
    st.caption(
        "Row tint: :green[■ all five buy signals] · :blue[■ four] · "
        ":orange[■ three] — Lynch, DCF, 13F whale, Buy rating and Strong "
        "Consensus; cyclical peaks excluded."
    )
    selected_rows = getattr(getattr(selection, "selection", None), "rows", None) or []
    if selected_rows:
        index = selected_rows[0]
        if 0 <= index < len(raw_symbols) and raw_symbols[index]:
            open_symbol(str(raw_symbols[index]))
            st.rerun()

    if total_pages > 1:
        pag_col1, pag_col2, pag_col3, pag_col4, pag_col5 = st.columns([1, 1, 3, 1, 1])
        with pag_col1:
            if st.button("⏮ First", key="page_first", disabled=current_page <= 1):
                st.session_state["current_page"] = 1
                st.rerun()
        with pag_col2:
            if st.button("◀ Prev", key="page_prev", disabled=current_page <= 1):
                st.session_state["current_page"] = max(1, current_page - 1)
                st.rerun()
        with pag_col3:
            st.markdown(
                f'<div class="pagination-info">Page {current_page} of {total_pages} · {total_matching:,} results</div>',
                unsafe_allow_html=True,
            )
        with pag_col4:
            if st.button(
                "Next ▶", key="page_next", disabled=current_page >= total_pages
            ):
                st.session_state["current_page"] = min(total_pages, current_page + 1)
                st.rerun()
        with pag_col5:
            if st.button(
                "Last ⏭", key="page_last", disabled=current_page >= total_pages
            ):
                st.session_state["current_page"] = total_pages
                st.rerun()

    full_rows = report_rows
    full_count = total_matching
    full_df = pd.DataFrame(full_rows)
    csv_data = full_df.to_csv(index=False).encode("utf-8")
    st.download_button(
        label=f"📥 Download CSV ({full_count:,} rows)",
        data=csv_data,
        file_name=f"stonks_screener_{time.strftime('%Y%m%d_%H%M%S')}.csv",
        mime="text/csv",
        key="download_csv",
    )


def _watchlist_stock(store: SQLiteStore, ticker: str) -> dict[str, Any] | None:
    """Look up a typed ticker in the stored universe, ignoring active filters."""
    rows, _, _ = store.get_stocks(
        filters={"symbol": {"values": [ticker]}},
        page=1,
        page_size=10,
    )
    return next((row for row in rows if is_stock_row(row)), None)


def _clear_watchlist_editor_state() -> None:
    for key in ("wl_symbol_ticker", "wl_edit_index"):
        st.session_state.pop(key, None)


def _commit_watchlist_symbol(
    store: SQLiteStore, symbols: list[str], editing: int | None
) -> None:
    ticker = str(st.session_state.get("wl_symbol_ticker") or "").strip().upper()
    if not ticker:
        st.warning("Enter one ticker symbol.")
        return
    if _watchlist_stock(store, ticker) is None:
        st.warning(f"{ticker} is not a stock in the stored universe.")
        return

    if editing is not None and 0 <= editing < len(symbols):
        previous = symbols[editing]
        if ticker != previous and ticker in symbols:
            st.warning(f"{ticker} is already on the watchlist.")
            return
        if ticker != previous:
            store.remove_from_watchlist(previous)
    elif ticker in symbols:
        st.warning(f"{ticker} is already on the watchlist.")
        return

    store.add_to_watchlist(ticker)
    _clear_watchlist_editor_state()
    st.rerun()


def _render_watchlist_editor(store: SQLiteStore, symbols: list[str]) -> None:
    """Backtest-style symbol list with inline edit/delete and an add panel."""
    st.caption(f"{len(symbols)} symbols")
    if not symbols:
        st.caption("No symbols yet. Add one below.")

    for index, symbol in enumerate(symbols):
        info_col, edit_col, delete_col = st.columns([3, 1, 1])
        info_col.markdown(f"**{symbol}**")
        if edit_col.button("✏️", key=f"wl_edit_symbol_{index}", help="Edit this symbol"):
            st.session_state["wl_symbol_ticker"] = symbol
            st.session_state["wl_edit_index"] = index
            st.rerun()
        if delete_col.button(
            "🗑", key=f"wl_delete_symbol_{index}", help="Remove this symbol"
        ):
            store.remove_from_watchlist(symbol)
            _clear_watchlist_editor_state()
            st.rerun()

    editing = st.session_state.get("wl_edit_index")
    editing = int(editing) if editing is not None else None
    if editing is not None and not 0 <= editing < len(symbols):
        editing = None
    label = "Edit symbol" if editing is not None else "Add symbol"

    with st.expander(
        label, expanded=editing is not None, key="watchlist_symbol_editor"
    ):
        st.text_input(
            "Ticker",
            key="wl_symbol_ticker",
            placeholder="AAPL",
        )
        action_col, cancel_col = st.columns([1, 1])
        with action_col:
            if st.button(
                "Save changes" if editing is not None else "Add",
                key="wl_symbol_save",
            ):
                _commit_watchlist_symbol(store, symbols, editing)
        if editing is not None:
            with cancel_col:
                if st.button("Cancel", key="wl_symbol_cancel"):
                    _clear_watchlist_editor_state()
                    st.rerun()


def render_watchlist_tab() -> None:
    """Render the watchlist table and its symbol editor."""
    store = get_store()
    watchlist = store.get_watchlist()
    watchlist_symbols = [item["symbol"] for item in watchlist]

    if watchlist_symbols:
        page_rows, _, _ = store.get_stocks(
            filters={"symbol": {"values": watchlist_symbols}},
            page=1,
            page_size=len(watchlist_symbols),
        )
        stock_rows = [row for row in page_rows if is_stock_row(row)]
        watchlist_symbols = [row["symbol"] for row in stock_rows]
        watchlist_df = pd.DataFrame(stock_rows)
    else:
        watchlist_df = pd.DataFrame()

    if not watchlist_df.empty:
        preset = st.selectbox(
            "📋 View",
            options=list(VIEW_PRESETS.keys()),
            index=list(VIEW_PRESETS.keys()).index(
                st.session_state.get("watchlist_view_preset", "Overview")
            ),
            key="watchlist_view_preset_select",
        )
        st.session_state["watchlist_view_preset"] = preset

        # A symbol with unread alerts is marked here, so the badge's count has
        # somewhere to point once the banner is dismissed.
        alert_counts = store.unread_alert_counts()
        view_cols = [
            c for c in VIEW_PRESETS.get(preset, []) if c in watchlist_df.columns
        ]
        display_wl = watchlist_df[view_cols].rename(
            columns={c: COLUMN_DISPLAY_NAMES.get(c, c) for c in view_cols}
        )
        if "Symbol" in display_wl.columns:
            marker = [
                str(alert_counts[symbol]) if alert_counts.get(symbol) else "—"
                for symbol in watchlist_df["symbol"]
            ]
            display_wl.insert(1, "Alerts", marker)
        display_wl = _format_display_frame(display_wl)

        watchlist_selection = st.dataframe(
            display_wl,
            width="stretch",
            hide_index=True,
            on_select="rerun",
            selection_mode="single-row",
            key=_table_key("watchlist_table"),
        )
        picked_rows = (
            getattr(getattr(watchlist_selection, "selection", None), "rows", None) or []
        )
        if picked_rows:
            index = picked_rows[0]
            if 0 <= index < len(watchlist_df):
                open_symbol(str(watchlist_df.iloc[index]["symbol"]))
                st.rerun()

        csv = watchlist_df.to_csv(index=False).encode("utf-8")
        st.download_button(
            label=f"📥 Download Watchlist CSV ({len(watchlist_df)} stocks)",
            data=csv,
            file_name=f"stonks_watchlist_{time.strftime('%Y%m%d_%H%M%S')}.csv",
            mime="text/csv",
            key="download_watchlist",
        )

    st.divider()
    _render_watchlist_editor(store, watchlist_symbols)


def _portfolio_instrument(store: SQLiteStore, ticker: str) -> dict[str, Any] | None:
    """Look up a typed ticker in the stored universe, ETFs included."""
    rows, _, _ = store.get_stocks(
        filters={"symbol": {"values": [ticker]}},
        page=1,
        page_size=10,
    )
    return next((row for row in rows if row["symbol"] == ticker), None)


def _clear_portfolio_editor_state() -> None:
    for key in (
        "pf_symbol_ticker",
        "pf_quantity",
        "pf_price",
        "pf_currency",
        "pf_notes",
    ):
        st.session_state.pop(key, None)


def render_portfolio_tab() -> None:
    """Show EUR headline totals, native-currency lots and a one-click backtest."""
    store = get_store()
    summary, stale = portfolio_snapshot(store)
    for currency in stale:
        st.warning(f"⚠️ Stale {currency}→USD rate; values may be out of date.")
    if summary.excluded_symbols:
        count = len(summary.excluded_symbols)
        st.warning(
            f"{count} holding{'s' if count != 1 else ''} excluded from portfolio totals: "
            f"{', '.join(summary.excluded_symbols)} — price or FX rate unavailable."
        )

    symbols, weights = backtest_allocation(summary)
    factor = portfolio_correlation_factor(store, symbols, weights)
    eur_rate = summary.usd_per_eur

    holding_count = len(summary.holdings)
    holdings_delta = f"{holding_count} holding{'s' if holding_count != 1 else ''}"

    daily_pct: float | None = None
    if summary.daily_pnl_usd is not None and summary.total_value_usd:
        prior_value = summary.total_value_usd - summary.daily_pnl_usd
        if prior_value:
            daily_pct = summary.daily_pnl_usd / prior_value * 100

    if factor is None or _is_missing(factor):
        correlation_delta = "no data"
    elif factor >= HIGH_CORRELATION_THRESHOLD:
        correlation_delta = "high"
    elif factor >= _LOW_CORRELATION_THRESHOLD:
        correlation_delta = "moderate"
    else:
        correlation_delta = "low"

    value_col, pnl_col, daily_col, cost_col, corr_col = st.columns(5)
    value_col.metric(
        "Total value (EUR)",
        _eur_money(summary.total_value_usd, eur_rate),
        delta=holdings_delta,
        delta_color="off",
    )
    pnl_col.metric(
        "Unrealized P&L (EUR)",
        _signed_eur_money(summary.unrealized_pnl_usd, eur_rate),
        delta=(
            f"{summary.unrealized_pct:+.2f}%"
            if summary.unrealized_pct is not None
            else "no cost basis"
        ),
        delta_color="normal" if summary.unrealized_pct is not None else "off",
    )
    daily_col.metric(
        "Daily P&L (EUR)",
        _signed_eur_money(summary.daily_pnl_usd, eur_rate),
        delta=f"{daily_pct:+.2f}% today" if daily_pct is not None else "no quote",
        delta_color="normal" if daily_pct is not None else "off",
    )
    cost_col.metric(
        "Cost basis (EUR)",
        _eur_money(summary.total_cost_usd, eur_rate),
        delta=(
            f"{summary.usd_per_eur:.4f} USD/EUR"
            if summary.usd_per_eur is not None
            else "no FX rate"
        ),
        delta_color="off",
    )
    corr_col.metric(
        "Portfolio correlation",
        _correlation_value(factor),
        delta=correlation_delta,
        delta_color="off",
        help=(
            "Weighted average pairwise correlation of monthly returns; "
            "green < 0.40, orange 0.40–0.69, red ≥ 0.70. Higher means "
            "holdings move together."
        ),
    )

    rows: list[dict[str, Any]] = []
    for holding in summary.holdings:
        rows.append(
            {
                "Instrument": f"{holding.symbol} — {holding.description}",
                "Position": holding.quantity,
                "Last": _money(holding.last, holding.currency),
                "Change %": _fmt_pct(holding.change_pct),
                "Cost Basis": _money(holding.cost_native, holding.currency),
                "Market Value": _money(holding.market_native, holding.currency),
                "Avg Price": _money(holding.avg_price, holding.currency),
                "Daily P&L": _money(holding.daily_pnl_native, holding.currency),
                "Unrealized P&L": _money(holding.unrealized_native, holding.currency),
                "Currency": holding.currency,
                "USD Value": _money(holding.market_usd, "USD"),
            }
        )
    if rows:
        frame = pd.DataFrame(rows)
        selection = st.dataframe(
            frame,
            width="stretch",
            hide_index=True,
            on_select="rerun",
            selection_mode="single-row",
            key=_table_key("portfolio_table"),
        )
        picked = getattr(getattr(selection, "selection", None), "rows", None) or []
        if picked and 0 <= picked[0] < len(rows):
            open_symbol(summary.holdings[picked[0]].symbol)
            st.rerun()
        st.download_button(
            "📥 Download Portfolio CSV",
            data=frame.to_csv(index=False).encode("utf-8"),
            file_name=f"stonks_portfolio_{time.strftime('%Y%m%d_%H%M%S')}.csv",
            mime="text/csv",
            key="download_portfolio",
        )
    else:
        st.caption("No holdings yet. Add a lot below.")

    if st.button("⚡ Backtest my portfolio", key="pf_backtest"):
        settings = holdings_settings_from_summary(summary)
        if settings is None:
            st.warning("No priced holdings to backtest yet.")
        else:
            try:
                result = run_configured_backtest(store, settings)
            except (OSError, ValueError) as exc:
                st.error(f"Backtest failed: {exc}")
            else:
                st.session_state[_RESULT_KEY] = result
                st.session_state[_SETTINGS_KEY] = settings
                st.session_state["page"] = "backtest"
                st.rerun()

    positions = store.get_positions()
    with st.expander("💼 Lots", expanded=False):
        if not positions:
            st.caption("No lots yet. Add one below.")
        for lot in positions:
            info_col, action_col = st.columns([5, 1])
            added = datetime.fromtimestamp(float(lot["added_at"])).strftime("%Y-%m-%d")
            info_col.markdown(
                f"**{lot['symbol']}** · {lot['quantity']:g} × "
                f"{_money(lot['price'], lot['currency'])} · {added}"
            )
            if lot["notes"]:
                info_col.caption(lot["notes"])
            if action_col.button(
                "🗑", key=f"pf_delete_{lot['id']}", help="Delete this lot"
            ):
                store.delete_position(lot["id"])
                st.rerun()

    with st.expander("Add lot", expanded=False):
        st.text_input("Ticker", key="pf_symbol_ticker", placeholder="MSFT")
        st.number_input(
            "Quantity", min_value=0.0, value=1.0, step=1.0, key="pf_quantity"
        )
        st.number_input(
            "Price paid",
            min_value=0.0,
            value=0.0,
            step=0.01,
            format="%.2f",
            key="pf_price",
        )
        st.selectbox(
            "Trade currency",
            ["USD", *sorted(CONVERTIBLE_CURRENCIES - {"USD"})],
            key="pf_currency",
        )
        st.text_input("Notes (optional)", key="pf_notes")
        if st.button("Add lot", key="pf_add_lot"):
            ticker = str(st.session_state.get("pf_symbol_ticker") or "").strip().upper()
            quantity = float(st.session_state.get("pf_quantity") or 0.0)
            price = float(st.session_state.get("pf_price") or 0.0)
            currency = str(st.session_state.get("pf_currency") or "USD").strip().upper()
            notes = str(st.session_state.get("pf_notes") or "").strip()
            try:
                validate_lot(ticker, quantity, price, currency)
            except ValueError as exc:
                st.warning(str(exc))
            else:
                if _portfolio_instrument(store, ticker) is None:
                    st.warning(f"{ticker} is not in the stored universe.")
                else:
                    store.add_position(ticker, quantity, price, currency, notes)
                    _clear_portfolio_editor_state()
                    st.rerun()


# ── Main App ─────────────────────────────────────────────────────────


def _default_screen() -> dict[str, Any]:
    """Return the screen the app opens with (the sanity check's reference)."""
    return default_screen()


def _init_session_state() -> None:
    """Seed session state with the default screen and paging settings."""
    screen = _default_screen()
    defaults: dict[str, Any] = {
        "active_filters": screen["filters"],
        "view_preset": screen["view_preset"],
        "sort_column": screen["sort_column"],
        "sort_ascending": screen["sort_ascending"],
        "current_page": 1,
        "page_size": DEFAULT_PAGE_SIZE,
        "page": "screener",
        "detail_symbol": None,
        "selection_epoch": 0,
        "filter_widget_epoch": 0,
    }
    for key, value in defaults.items():
        st.session_state.setdefault(key, value)


def _ago(epoch: float | None) -> str:
    """Relative age of an alert, e.g. "12m ago" or "3d ago"."""
    if not epoch:
        return ""
    delta = max(0.0, time.time() - epoch)
    if delta < 3600:
        return f"{int(delta // 60)}m ago"
    if delta < 86400:
        return f"{int(delta // 3600)}h ago"
    return f"{int(delta // 86400)}d ago"


def render_sanity_banner(store: SQLiteStore) -> None:
    """Report the reference-site checks that diverged, if any did."""
    report = sanity.load_report(store)
    if not report:
        return
    failures = [result for result in report["results"] if result.get("ok") is False]
    if not failures:
        return

    with st.container(key="sanity-banner"):
        st.error(
            f"Cross-check failed on {len(failures)} platform"
            f"{'s' if len(failures) != 1 else ''} — a provider or model may have "
            "diverged from what the app expects.",
            icon="⚠️",
        )
        for failure in failures:
            st.markdown(
                f"**{failure.get('platform', '?')}** · {failure.get('check', '')} — "
                f"{failure.get('detail', '')}"
            )
        st.caption(
            "Checked "
            f"{_ago(report.get('checked_at'))} by the worker; "
            "nothing here changes the data on screen."
        )


def _notification_groups(
    alerts: list[dict[str, Any]],
    watchlist_symbols: set[str],
    held_symbols: set[str],
) -> list[tuple[str, list[dict[str, Any]]]]:
    """Collect unread alerts under their symbol; tracked tickers come first."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for alert in alerts:
        groups.setdefault(alert["symbol"], []).append(alert)
    return sorted(
        groups.items(),
        key=lambda item: (
            item[0] not in (watchlist_symbols | held_symbols),
            -max((alert["created_at"] for alert in item[1]), default=0),
        ),
    )


def _group_severity_icon(alerts: list[dict[str, Any]]) -> str:
    """Summarise a ticker's notifications with its strongest severity icon."""
    icons = {"good": "🟢", "warn": "🟠", "info": "🔵"}
    priority = {"warn": 0, "good": 1, "info": 2}
    if not alerts:
        return "•"
    strongest = min(
        (alert["severity"] for alert in alerts),
        key=lambda severity: priority.get(severity, 3),
    )
    return icons.get(strongest, "•")


def _news_article_url(alert: dict[str, Any]) -> str | None:
    """Recover the article URL stored in a news alert's dedupe key."""
    parts = (alert.get("dedupe_key") or "").split(":", 2)
    if len(parts) != 3 or parts[1] != "news":
        return None
    url = parts[2]
    return url if url.startswith(("http://", "https://")) else None


def render_notifications(store: SQLiteStore) -> None:
    """Show unread screener, watchlist and portfolio alerts together."""
    held_symbols = set(store.get_position_symbols())
    watchlist_symbols = set(store.get_watchlist_symbols())
    visible_symbols = set(
        store.get_stock_symbols(
            filters=st.session_state.get("active_filters") or {},
            search_query=st.session_state.get("search_query") or "",
        )
    ) | set(store.get_monitored_symbols())
    alerts = [
        alert
        for alert in store.get_alerts(limit=None)
        if alert["symbol"] in visible_symbols
    ]
    if not alerts:
        return
    count = len({alert["symbol"] for alert in alerts})
    buy_alerts = [alert for alert in alerts if alert.get("kind") == "buy_opportunity"]

    with st.expander(f"🔔 Notifications ({count})", expanded=False):
        report_view.render_llm_report(
            scope_key="notifications-llm-report",
            heading="🧠 AI briefing prompt",
            prompt=report.notifications_report_prompt(alerts),
            caption=lambda model: (
                f"Model: {model} — all {len(alerts)} unread notifications are included."
            ),
        )
        if buy_alerts:
            if not st.session_state.get("buy_opps_toasted"):
                st.toast(
                    f"{len(buy_alerts)} screener stocks near 52-week lows", icon="📉"
                )
                st.session_state["buy_opps_toasted"] = True
            headline = f"{len(buy_alerts)} buy opportunities near 52-week lows"
            watch_count = sum(
                alert["symbol"] in watchlist_symbols for alert in buy_alerts
            )
            if watch_count:
                headline += f" · {watch_count} on your watchlist"
            held_count = sum(alert["symbol"] in held_symbols for alert in buy_alerts)
            if held_count:
                headline += f" · {held_count} in your portfolio"
            st.success(headline, icon="📉")

        st.info(
            f"{len(alerts)} unread alert{'s' if len(alerts) != 1 else ''} "
            f"across {count} ticker{'s' if count != 1 else ''}",
            icon="🔔",
        )

        severity_icons = {"good": "🟢", "warn": "🟠", "info": "🔵"}
        for symbol, group in _notification_groups(
            alerts, watchlist_symbols, held_symbols
        ):
            symbol_col, text_col = st.columns([1, 7])
            with symbol_col:
                if st.button(
                    f"{symbol} ▸",
                    key=f"notification_open_{symbol}",
                    help=f"Open {symbol}",
                ):
                    open_symbol(symbol)
                    st.rerun()
            with text_col:
                header = f"{_group_severity_icon(group)} **{symbol}**"
                if symbol in watchlist_symbols:
                    header += " · ⭐ on watchlist"
                if symbol in held_symbols:
                    header += " · 💼 in portfolio"
                header_col, symbol_seen_col = st.columns([9, 1])
                with header_col:
                    st.markdown(header)
                with symbol_seen_col:
                    if st.button(
                        "✓ all",
                        key=f"symbol_seen_{symbol}",
                        help=f"Mark all {symbol} notifications as seen",
                    ):
                        store.mark_alerts_seen([alert["id"] for alert in group])
                        st.rerun()
                for alert in group:
                    alert_col, seen_col = st.columns([9, 1])
                    icon = severity_icons.get(alert["severity"], "•")
                    with alert_col:
                        article_url = _news_article_url(alert)
                        if article_url:
                            st.markdown(
                                f'{icon} <a href="{_escape(article_url, quote=True)}" '
                                'target="_blank" rel="noopener noreferrer">'
                                f"<strong>{_escape(str(alert['title']))}</strong></a>",
                                unsafe_allow_html=True,
                            )
                        else:
                            st.markdown(f"{icon} **{alert['title']}**")
                    with seen_col:
                        if st.button(
                            "✓",
                            key=f"alert_seen_{alert['id']}",
                            help="Mark as seen",
                        ):
                            store.mark_alerts_seen([alert["id"]])
                            st.rerun()
                    meta = [alert.get("detail") or "", _ago(alert.get("created_at"))]
                    st.caption(" · ".join(part for part in meta if part))

        if st.button("Mark all read", key="alerts_mark_read"):
            store.mark_alerts_seen([alert["id"] for alert in alerts])
            st.rerun()


def main() -> None:
    """Main Streamlit app entry point."""
    store = get_store()
    _init_session_state()

    # The default screener is always offered as a saved screen.
    if not store.list_screens():
        screen = _default_screen()
        store.save_screen(
            "Default Screener",
            screen["filters"],
            screen["view_preset"],
            screen["sort_column"],
            screen["sort_ascending"],
        )

    render_notifications(store)
    render_header(store)
    render_sidebar_filters()
    render_sidebar_backtests(store)

    render_sanity_banner(store)

    if st.session_state.get("page") == "detail" and st.session_state.get(
        "detail_symbol"
    ):
        if st.button("← Back to screener", key="detail_back"):
            close_detail()
            st.rerun()
        render_detail_page(store, st.session_state["detail_symbol"])
        return

    if st.session_state.get("page") == "backtest":
        if st.button("← Back to screener", key="backtest_back"):
            st.session_state["page"] = "screener"
            st.rerun()
        render_backtest_tab(store)
        return

    # Main content tabs; alerts live in the collapsed Notifications surface
    # and cover the active screen, the watchlist and portfolio holdings.
    tab_screener, tab_watchlist, tab_portfolio, tab_backtest, tab_advisor = st.tabs(
        ["📊 Screener", "⭐ Watchlist", "💼 Portfolio", "🧪 Backtest", "🧠 Advisor"]
    )

    with tab_screener:
        # Render the new top-level filters grid
        render_top_filters()

        # engine is already initialized, but we need to pass the CURRENT filtered DF to the table renderer
        # or let the table renderer do its own filtering/search
        render_screener_table()

    with tab_watchlist:
        render_watchlist_tab()

    with tab_portfolio:
        render_portfolio_tab()

    with tab_backtest:
        render_backtest_tab(store)

    with tab_advisor:
        render_advisor_tab(store)

    # Footer
    st.markdown(
        """
    <div class="app-footer">
        Stonks Screener v0.1.0 · Data from <a href="https://stockanalysis.com" style="color: #6366f1;">StockAnalysis.com</a> ·
        Hedge fund list from <a href="https://hedgefollow.com/Largest-Hedge-Fund-Buys.php" style="color: #6366f1;">HedgeFollow</a> ·
        Built with <a href="https://streamlit.io" style="color: #6366f1;">Streamlit</a>
    </div>
    """,
        unsafe_allow_html=True,
    )


if __name__ == "__main__":
    main()
