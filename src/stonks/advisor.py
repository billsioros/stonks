"""Advisor tab: candidate selection, local what-if math, generation flow.

Candidates come from the same screener query that feeds the table, and every
portfolio number is derived from supplied holdings so the AI never supplies
one. `render_advisor_tab` owns the Streamlit controls and the single Generate
button; the provider call itself stays in `report_view`, and no stored-position
writes happen here. Correlation helpers may populate their cache.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import pandas as pd  # type: ignore[import-untyped]
import streamlit as st

from stonks import report, report_view
from stonks.backtest_view import queue_backtest_settings
from stonks.correlation import (
    HIGH_CORRELATION_THRESHOLD,
    is_high_correlation,
    portfolio_correlation,
    portfolio_correlation_factor,
)
from stonks.portfolio import PortfolioSummary, backtest_allocation, portfolio_snapshot
from stonks.report import AdvisorPick
from stonks.store import SQLiteStore

__all__ = [
    "WhatIfResult",
    "advisor_candidate_rows",
    "build_what_if",
    "prompt_allowed_symbols",
    "render_advisor_tab",
    "universe_fingerprint",
]

_UNIVERSE_PAGE_SIZE = 100_000
_FULL_PERCENT = 100.0

_ADVISOR_SCOPE_KEY = "advisor-llm-report"
_ADVISOR_HEADING = "🧠 AI report"
_ADVISOR_PICK_COUNT_KEY = "advisor_pick_count"
_ADVISOR_AUTO_PICK_COUNT_KEY = "advisor_auto_pick_count"
_ADVISOR_GENERATE_KEY = "advisor_generate"
_ADVISOR_GENERATE_ERROR_KEY = "advisor_generate_error"
_DEFAULT_PICK_COUNT = 5
_DEFAULT_AUTO_PICK_COUNT = True
_MIN_PICK_COUNT = 1
_MAX_PICK_COUNT = 10
_NO_MATCHES_MESSAGE = "⚠️ No stocks match your current filters"
_NO_NEW_MATCHES_MESSAGE = "⚠️ No new stocks match your current filters"
_STALE_MESSAGE = (
    "⚠️ Advisor results are stale: filters, search, or pick count changed. "
    "Press ✨ Generate recommendations to refresh."
)
_ADVISOR_TABLE_KEY = "advisor_picks_table"
_ADVISOR_BACKTEST_KEY = "advisor_send_backtest"
_ADVISOR_CHECKED_KEY = "advisor_checked_picks"
_MISSING = "—"

_MERGED_COLUMNS: tuple[str, ...] = (
    "Select",
    "Type",
    "Symbol",
    "Description",
    "Industry",
    "Weight %",
    "Current %",
    "New %",
    "Why",
    "Portfolio correlation",
    "Price",
    "P/E",
    "PT upside %",
    "DCF upside %",
)


@dataclass(frozen=True)
class WhatIfResult:
    """Before/after allocation for the checked advisor picks.

    `current_weights` are normalized to 100; `after_weights` hold the diluted
    existing weights followed by the checked picks' capped target weights and
    also sum to 100. `added_cash` is the cash implied by those target weights,
    not an amount the user entered.
    """

    current_symbols: tuple[str, ...]
    current_weights: tuple[float, ...]
    after_symbols: tuple[str, ...]
    after_weights: tuple[float, ...]
    current_total: float
    added_cash: float
    after_total: float
    total_target_pct: float
    cap_applied: bool


def build_what_if(
    holdings: Sequence[tuple[str, float]],
    picks: Sequence[AdvisorPick],
    checked: Sequence[bool],
    *,
    cap_pct: float = 99.0,
) -> WhatIfResult:
    """Dilute priced holdings by the checked target weights of advisor picks.

    The cap is applied to every pick before checkboxes are read, so unchecking
    one pick can only leave more weight in the existing portfolio; it never
    re-inflates the other picks. Existing weights are normalized to 100, then
    multiplied by ``1 - T`` where ``T`` is the checked target total as a
    fraction. The implied cash is ``current_total * T / (1 - T)``. With no
    priced holdings there is no rail, so every after field is empty.
    """
    priced = [
        (str(symbol), float(value))
        for symbol, value in holdings
        if math.isfinite(value) and value > 0
    ]
    current_total = math.fsum(value for _, value in priced)
    if current_total <= 0:
        return WhatIfResult(
            current_symbols=(),
            current_weights=(),
            after_symbols=(),
            after_weights=(),
            current_total=0.0,
            added_cash=0.0,
            after_total=0.0,
            total_target_pct=0.0,
            cap_applied=False,
        )

    current_symbols = tuple(symbol for symbol, _ in priced)
    current_weights = tuple(
        value / current_total * _FULL_PERCENT for _, value in priced
    )

    raw_total = math.fsum(pick.weight for pick in picks)
    cap_applied = raw_total > cap_pct
    scale = cap_pct / raw_total if cap_applied and raw_total > 0 else 1.0
    capped = [pick.weight * scale for pick in picks]

    selected = [weight for weight, on in zip(capped, checked) if on]
    selected_symbols = tuple(str(pick.symbol) for pick, on in zip(picks, checked) if on)
    total_target_pct = min(cap_pct, max(0.0, math.fsum(selected)))

    fraction = total_target_pct / _FULL_PERCENT
    added_cash = current_total * fraction / (1.0 - fraction)
    dilution = 1.0 - fraction
    return WhatIfResult(
        current_symbols=current_symbols,
        current_weights=current_weights,
        after_symbols=current_symbols + selected_symbols,
        after_weights=tuple(weight * dilution for weight in current_weights)
        + tuple(selected),
        current_total=current_total,
        added_cash=added_cash,
        after_total=current_total + added_cash,
        total_target_pct=total_target_pct,
        cap_applied=cap_applied,
    )


def universe_fingerprint(active_filters: Mapping[str, Any], search_query: str) -> str:
    """Stable digest of the screener universe behind a generated advisor result."""
    payload = json.dumps(
        {"filters": active_filters, "search": search_query},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def advisor_candidate_rows(
    store: SQLiteStore,
    *,
    active_filters: Mapping[str, Any] | None,
    search_query: str,
    sort_column: str | None,
    sort_ascending: bool,
    held_symbols: Collection[str],
) -> list[dict[str, Any]]:
    """Screener rows matching the current query, minus already-held symbols.

    One query fetches the whole filtered universe so the candidate pool cannot
    drift from the screener table; already-held tickers are then dropped so an
    advisor pick always means a new position.
    """
    rows, _, _ = store.get_stocks(
        filters=dict(active_filters) if active_filters is not None else None,
        search_query=search_query,
        sort_column=sort_column,
        sort_ascending=sort_ascending,
        page=1,
        page_size=_UNIVERSE_PAGE_SIZE,
    )
    held = {str(symbol).upper() for symbol in held_symbols}
    return [row for row in rows if str(row.get("symbol") or "").upper() not in held]


def prompt_allowed_symbols(candidates: Sequence[Mapping[str, Any]]) -> set[str]:
    """Symbols actually shown in the prompt, and the only valid picks.

    `advisor_report_prompt` bounds its table to `ADVISOR_PROMPT_MAX_CANDIDATES`,
    so validation must use the same prefix. Otherwise a model could name a
    symbol that is in the screener pool but was never supplied in the prompt.
    """
    return {
        symbol
        for row in candidates[: report.ADVISOR_PROMPT_MAX_CANDIDATES]
        if (symbol := str(row.get("symbol") or "").strip().upper())
    }


def _finite(value: Any) -> float | None:
    """A finite number, or None for a missing/blank/non-numeric cell."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _text(value: Any) -> str:
    """Plain cell text, with a dash for missing values."""
    if value is None:
        return _MISSING
    text = str(value).strip()
    return text or _MISSING


def _number_text(value: Any) -> str:
    """A two-decimal figure, or a dash when the cell has no number."""
    number = _finite(value)
    return _MISSING if number is None else f"{number:.2f}"


def _percent_text(value: Any) -> str:
    """A one-decimal percentage, or a dash when the cell has no number."""
    number = _finite(value)
    return _MISSING if number is None else f"{number:.1f}%"


def _correlation_text(value: float | None) -> str:
    """Screener-style correlation: ⚠️ at the high threshold, dash if missing."""
    number = _finite(value)
    if number is None:
        return _MISSING
    prefix = "⚠️ " if is_high_correlation(number) else ""
    return f"{prefix}{number:+.2f}"


def _factor_text(value: float | None) -> str:
    """Portfolio correlation factor, or a dash when it cannot be computed."""
    number = _finite(value)
    return _MISSING if number is None else f"{number:+.2f}"


def _merged_advisor_rows(
    store: SQLiteStore,
    picks: Sequence[AdvisorPick],
    row_by_symbol: Mapping[str, Mapping[str, Any]],
    summary: PortfolioSummary,
    positions: list[dict[str, Any]],
    what_if: WhatIfResult,
    checked: Sequence[bool],
) -> list[dict[str, Any]]:
    """One table combining existing positions and advisor picks.

    Existing positions, new picks and a total row share a single frame so the
    before/after allocation sits beside the pick details. ``checked`` controls
    the Select state for pick rows (existing positions and the total row are
    never selectable).
    """
    rows: list[dict[str, Any]] = []
    after_by_symbol = dict(zip(what_if.after_symbols, what_if.after_weights))

    for symbol, current_weight in zip(what_if.current_symbols, what_if.current_weights):
        row = row_by_symbol.get(str(symbol).strip().upper(), {})
        rows.append(
            {
                "Select": False,
                "Type": "Existing position",
                "Symbol": symbol,
                "Description": _text(row.get("description")),
                "Industry": _text(row.get("industry")),
                "Weight %": _MISSING,
                "Current %": f"{current_weight:.1f}%",
                "New %": f"{after_by_symbol.get(symbol, current_weight):.1f}%",
                "Why": _MISSING,
                "Portfolio correlation": _MISSING,
                "Price": _number_text(row.get("price")),
                "P/E": _number_text(row.get("pe_ratio")),
                "PT upside %": _percent_text(row.get("pt_upside_pct")),
                "DCF upside %": _percent_text(row.get("dcf_upside_pct")),
            }
        )

    for index, pick in enumerate(picks):
        row = row_by_symbol.get(str(pick.symbol).strip().upper(), {})
        correlation = portfolio_correlation(store, pick.symbol, summary, positions)
        new_weight = after_by_symbol.get(str(pick.symbol).strip().upper(), pick.weight)
        rows.append(
            {
                "Select": bool(checked[index]) if index < len(checked) else True,
                "Type": "New pick",
                "Symbol": pick.symbol,
                "Description": _text(row.get("description")),
                "Industry": _text(row.get("industry")),
                "Weight %": _percent_text(pick.weight),
                "Current %": _MISSING,
                "New %": f"{new_weight:.1f}%",
                "Why": _text(pick.reason),
                "Portfolio correlation": _correlation_text(correlation),
                "Price": _number_text(row.get("price")),
                "P/E": _number_text(row.get("pe_ratio")),
                "PT upside %": _percent_text(row.get("pt_upside_pct")),
                "DCF upside %": _percent_text(row.get("dcf_upside_pct")),
            }
        )

    rows.append(
        {
            "Select": False,
            "Type": "Total",
            "Symbol": "Total",
            "Description": _MISSING,
            "Industry": _MISSING,
            "Weight %": _MISSING,
            "Current %": "100.0%",
            "New %": "100.0%",
            "Why": _MISSING,
            "Portfolio correlation": _MISSING,
            "Price": _MISSING,
            "P/E": _MISSING,
            "PT upside %": _MISSING,
            "DCF upside %": _MISSING,
        }
    )
    return rows


def _industry_of(row: Mapping[str, Any]) -> str:
    """Industry bucket for one screener row, with an explicit Unknown bucket."""
    value = row.get("industry")
    text = str(value).strip() if value is not None else ""
    return text or "Unknown"


def _industry_weights(
    symbols: Sequence[str],
    weights: Sequence[float],
    industry_by_symbol: Mapping[str, str],
) -> dict[str, float]:
    """Aggregate allocation weights into industry buckets."""
    totals: dict[str, float] = {}
    for symbol, weight in zip(symbols, weights):
        industry = industry_by_symbol.get(str(symbol).strip().upper(), "Unknown")
        totals[industry] = totals.get(industry, 0.0) + float(weight)
    return totals


def _render_what_if(
    store: SQLiteStore,
    what_if: WhatIfResult,
    row_by_symbol: Mapping[str, Mapping[str, Any]],
    *,
    stale: bool,
    any_checked: bool,
) -> None:
    """Show the before/after allocation table full width, then hand it off.

    The allocation table spans the full tab width and lists every existing
    position alongside its new what-if allocation, followed by the new picks;
    totals, correlation and industry weights sit below it.
    """
    st.caption("What-if allocation")
    before_factor: float | None = None
    after_factor: float | None = None
    if what_if.current_total <= 0:
        st.warning("Add a priced portfolio to use what-if")
    else:
        st.markdown(
            f"**Portfolio total** · before ${what_if.current_total:,.2f} → "
            f"after ${what_if.after_total:,.2f} "
            f"(+${what_if.added_cash:,.2f} implied cash)"
        )

        before_factor = portfolio_correlation_factor(
            store, list(what_if.current_symbols), list(what_if.current_weights)
        )
        after_factor = portfolio_correlation_factor(
            store, list(what_if.after_symbols), list(what_if.after_weights)
        )
        st.markdown(
            f"**Portfolio correlation** · before {_factor_text(before_factor)} → "
            f"after {_factor_text(after_factor)}"
        )

        industry_by_symbol = {
            symbol: _industry_of(row) for symbol, row in row_by_symbol.items()
        }
        before = _industry_weights(
            what_if.current_symbols, what_if.current_weights, industry_by_symbol
        )
        after = _industry_weights(
            what_if.after_symbols, what_if.after_weights, industry_by_symbol
        )
        st.markdown("**Industry weights**")
        industry_lines = [
            f"{industry}: {before.get(industry, 0.0):.1f}% → "
            f"{after.get(industry, 0.0):.1f}%"
            for industry in sorted(set(before) | set(after))
        ]
        st.markdown("; ".join(industry_lines))

    if what_if.cap_applied:
        st.warning(report.ADVISOR_CAP_WARNING)

    can_handoff = not stale and any_checked and what_if.current_total > 0
    if st.button(
        "🧪 Send to backtest", key=_ADVISOR_BACKTEST_KEY, disabled=not can_handoff
    ):
        queue_backtest_settings(
            {
                "symbols": list(what_if.after_symbols),
                "weights": list(what_if.after_weights),
                "initial": what_if.after_total,
                "contribution": 0.0,
            }
        )
        st.session_state["page"] = "backtest"
        st.rerun()


def render_advisor_tab(store: SQLiteStore) -> None:
    """Render the Advisor tab: pick count, AI report, table, then Generate.

    Candidates are the current screener results (active filters + search,
    whole universe) minus already-held symbols. Freshness compares the stored
    `pick_count` and `universe_fingerprint(active_filters, search_query)`;
    sort order alone never invalidates. On a provider or parse failure the
    stored result has `report=None`, keeps `raw`/`prompt` when available, and
    `report.explain_error(exc)` is passed to the drawer. A stored report also
    drives the ranked, selectable table and the local what-if rail; neither
    writes to the store.
    """
    active_filters = st.session_state.get("active_filters") or {}
    search_query = st.session_state.get("search_query") or ""
    sort_column = st.session_state.get("sort_column")
    sort_ascending = st.session_state.get("sort_ascending", True)

    positions = store.get_positions()
    held_symbols = {str(lot.get("symbol") or "").strip().upper() for lot in positions}
    held_symbols.discard("")

    fingerprint = universe_fingerprint(active_filters, search_query)

    # Read the current count mode before rendering the widgets; Streamlit has
    # already applied any pending widget change to session state on this rerun.
    auto_pick_count = _auto_pick_count()
    pick_count = None if auto_pick_count else _current_pick_count()

    state = st.session_state.get(_ADVISOR_SCOPE_KEY)
    initial_stale = _is_stale(
        state,
        pick_count=pick_count,
        auto_pick_count=auto_pick_count,
        fingerprint=fingerprint,
    )

    matching = advisor_candidate_rows(
        store,
        active_filters=active_filters,
        search_query=search_query,
        sort_column=sort_column,
        sort_ascending=sort_ascending,
        held_symbols=frozenset(),
    )
    if not matching:
        if initial_stale:
            st.warning(_STALE_MESSAGE)
        st.warning(_NO_MATCHES_MESSAGE)
        return

    candidates = advisor_candidate_rows(
        store,
        active_filters=active_filters,
        search_query=search_query,
        sort_column=sort_column,
        sort_ascending=sort_ascending,
        held_symbols=held_symbols,
    )
    if not candidates:
        if initial_stale:
            st.warning(_STALE_MESSAGE)
        st.warning(_NO_NEW_MATCHES_MESSAGE)
        return

    # Reserve slots in display order; they are filled below so a Generate click
    # can refresh state before the report and table render. Containers keep
    # their creation order in Streamlit regardless of fill order.
    count_slot = st.container()
    report_slot = st.container()
    table_slot = st.container()

    with count_slot:
        auto_pick_count = bool(
            st.toggle(
                "Let AI choose the number of picks",
                value=_DEFAULT_AUTO_PICK_COUNT,
                key=_ADVISOR_AUTO_PICK_COUNT_KEY,
                help=(
                    "The advisor includes only the candidates the evidence "
                    "supports, up to 10."
                ),
            )
        )
        if auto_pick_count:
            pick_count = None
        else:
            pick_count = int(
                st.number_input(
                    "How many picks?",
                    key=_ADVISOR_PICK_COUNT_KEY,
                    min_value=_MIN_PICK_COUNT,
                    max_value=_MAX_PICK_COUNT,
                    value=_DEFAULT_PICK_COUNT,
                )
            )

    generate_error = st.session_state.get(_ADVISOR_GENERATE_ERROR_KEY)

    def _generate_now() -> str | None:
        err = _generate_advisor_report(
            store,
            candidates=candidates,
            pick_count=pick_count,
            auto_pick_count=auto_pick_count,
            positions=positions,
            fingerprint=fingerprint,
        )
        if err:
            st.session_state[_ADVISOR_GENERATE_ERROR_KEY] = err
        else:
            st.session_state.pop(_ADVISOR_GENERATE_ERROR_KEY, None)
        return err

    def _debug_prompt() -> str:
        """Build the external-chatbot prompt fresh for this universe/count."""
        return _build_advisor_prompt(
            store,
            candidates=candidates,
            pick_count=pick_count,
            positions=positions,
        )

    def _use_pasted_reply(raw: str) -> str | None:
        return _apply_pasted_advisor_report(
            raw=raw,
            prompt_factory=_debug_prompt,
            candidates=candidates,
            pick_count=pick_count,
            auto_pick_count=auto_pick_count,
            fingerprint=fingerprint,
        )

    with report_slot:
        report_view.render_advisor_report(
            scope_key=_ADVISOR_SCOPE_KEY,
            heading=_ADVISOR_HEADING,
            generate_clicked=False,
            generate_error=generate_error,
            cap_warning=False,
            prompt_factory=_debug_prompt,
            paste_handler=_use_pasted_reply,
            generate_now=_generate_now,
            generate_label="✨ Generate recommendations",
        )

    # Re-read state after a possible generation so stale/picks reflect it.
    state = st.session_state.get(_ADVISOR_SCOPE_KEY)
    stale = _is_stale(
        state,
        pick_count=pick_count,
        auto_pick_count=auto_pick_count,
        fingerprint=fingerprint,
    )
    if stale:
        with count_slot:
            st.warning(_STALE_MESSAGE)
    parsed = state.get("report") if isinstance(state, Mapping) else None
    # A stale result was generated for its own count mode/count, so keep showing
    # its picks instead of truncating them to the newly selected values.
    if stale and isinstance(state, Mapping):
        stored_count = state.get("pick_count")
        if isinstance(stored_count, int) and not isinstance(stored_count, bool):
            display_count = stored_count
        else:
            display_count = _MAX_PICK_COUNT
    elif auto_pick_count:
        display_count = _MAX_PICK_COUNT
    else:
        display_count = pick_count or 0
    summary, _stale_fx = portfolio_snapshot(store, include_history=False)
    holdings = [
        (holding.symbol, holding.market_usd)
        for holding in summary.holdings
        if holding.market_usd is not None
        and math.isfinite(holding.market_usd)
        and holding.market_usd > 0
    ]
    stored_picks = tuple(parsed.picks) if parsed is not None else ()
    row_by_symbol = {
        str(row.get("symbol") or "").strip().upper(): row for row in matching
    }
    screener_symbols = set(row_by_symbol)
    # Holdings may have changed since generation. Drop newly held symbols,
    # symbols no longer in the current screener universe, and zero-weight
    # picks from this hypothetical view; never write to the store.
    picks = tuple(
        pick
        for pick in stored_picks[:display_count]
        if str(pick.symbol).strip().upper() not in held_symbols
        and str(pick.symbol).strip().upper() in screener_symbols
        and pick.weight > 0
    )
    cap_warning = build_what_if(holdings, picks, [True] * len(picks)).cap_applied
    if cap_warning:
        st.warning(report.ADVISOR_CAP_WARNING)

    with table_slot:
        checked: list[bool] = []
        if picks:
            if positions:
                st.caption(
                    f"⚠️ marks correlation at or above "
                    f"{HIGH_CORRELATION_THRESHOLD:.2f} with the portfolio."
                )
            prev_checked_raw = st.session_state.get(_ADVISOR_CHECKED_KEY)
            if not isinstance(prev_checked_raw, list) or len(prev_checked_raw) != len(
                picks
            ):
                prev_checked = [True] * len(picks)
            else:
                prev_checked = [bool(value) for value in prev_checked_raw]
            what_if_preview = build_what_if(holdings, picks, prev_checked)
            disabled = [column for column in _MERGED_COLUMNS if column != "Select"]
            if stale:
                disabled = list(_MERGED_COLUMNS)
            edited = st.data_editor(
                pd.DataFrame(
                    _merged_advisor_rows(
                        store,
                        picks,
                        row_by_symbol,
                        summary,
                        positions,
                        what_if_preview,
                        prev_checked,
                    ),
                    columns=list(_MERGED_COLUMNS),
                ),
                column_config={
                    "Select": st.column_config.CheckboxColumn("Select", default=True)
                },
                disabled=disabled,
                hide_index=True,
                width="stretch",
                key=_ADVISOR_TABLE_KEY,
            )
            pick_symbols = {str(pick.symbol).strip().upper() for pick in picks}
            checked = [
                bool(row.get("Select"))
                for row in edited.to_dict("records")
                if str(row.get("Symbol") or "").strip().upper() in pick_symbols
            ]
            if len(checked) != len(picks):
                checked = prev_checked
            st.session_state[_ADVISOR_CHECKED_KEY] = checked

    # Portfolio statistics and the what-if rail describe an advisor result, so
    # they stay hidden until the AI has actually returned one. A stored report
    # with no surviving picks still counts as a response.
    if parsed is not None:
        what_if = build_what_if(holdings, picks, checked)
        _render_what_if(
            store,
            what_if,
            row_by_symbol,
            stale=stale,
            any_checked=any(checked),
        )


def _current_pick_count() -> int:
    """The fixed pick count currently selected, clamped to the widget's range."""
    raw = st.session_state.get(_ADVISOR_PICK_COUNT_KEY, _DEFAULT_PICK_COUNT)
    try:
        count = int(raw)
    except (TypeError, ValueError):
        return _DEFAULT_PICK_COUNT
    return max(_MIN_PICK_COUNT, min(_MAX_PICK_COUNT, count))


def _auto_pick_count() -> bool:
    """Whether the advisor chooses the pick count instead of a fixed number."""
    return bool(
        st.session_state.get(_ADVISOR_AUTO_PICK_COUNT_KEY, _DEFAULT_AUTO_PICK_COUNT)
    )


def _is_stale(
    state: Any, *, pick_count: int | None, auto_pick_count: bool, fingerprint: str
) -> bool:
    """A stored result is stale when its count mode, count or universe changed."""
    if not isinstance(state, Mapping):
        return False
    if state.get("auto_pick_count", False) != auto_pick_count:
        return True
    if state.get("fingerprint") != fingerprint:
        return True
    if auto_pick_count:
        return False
    return state.get("pick_count") != pick_count


def _store_generation_failure(
    scope_key: str,
    *,
    prompt: str,
    raw: str,
    pick_count: int | None,
    auto_pick_count: bool,
    fingerprint: str,
) -> None:
    """Store the same seven keys on any failure, keeping whatever was gathered."""
    st.session_state[scope_key] = {
        "report": None,
        "raw": raw,
        "prompt": prompt,
        "pick_count": pick_count,
        "auto_pick_count": auto_pick_count,
        "fingerprint": fingerprint,
        "shortfall": 0 if auto_pick_count else (pick_count or 0),
    }


def _store_advisor_result(
    scope_key: str,
    *,
    parsed: report.AdvisorReport,
    raw: str,
    prompt: str,
    pick_count: int | None,
    auto_pick_count: bool,
    fingerprint: str,
) -> None:
    """Store a parsed reply under the seven keys the rest of the tab reads."""
    stored_count = (
        min(len(parsed.picks), _MAX_PICK_COUNT)
        if auto_pick_count
        else (pick_count or 0)
    )
    st.session_state[scope_key] = {
        "report": parsed,
        "raw": raw,
        "prompt": prompt,
        "pick_count": stored_count,
        "auto_pick_count": auto_pick_count,
        "fingerprint": fingerprint,
        "shortfall": (
            0 if auto_pick_count else max(0, (pick_count or 0) - len(parsed.picks))
        ),
    }


def _apply_pasted_advisor_report(
    *,
    raw: str,
    prompt_factory: Callable[[], str],
    candidates: Sequence[Mapping[str, Any]],
    pick_count: int | None,
    auto_pick_count: bool,
    fingerprint: str,
) -> str | None:
    """Parse an externally generated reply into the same state as Generate."""
    if not raw.strip():
        _store_generation_failure(
            _ADVISOR_SCOPE_KEY,
            prompt="",
            raw=raw,
            pick_count=pick_count,
            auto_pick_count=auto_pick_count,
            fingerprint=fingerprint,
        )
        return "Pasted advisor response is empty."

    try:
        prompt = prompt_factory()
    except Exception as exc:  # noqa: BLE001 - keep the paste path usable
        _store_generation_failure(
            _ADVISOR_SCOPE_KEY,
            prompt="",
            raw=raw,
            pick_count=pick_count,
            auto_pick_count=auto_pick_count,
            fingerprint=fingerprint,
        )
        return f"Could not build advisor prompt: {exc}"

    try:
        parsed = report.parse_advisor_reply(raw, prompt_allowed_symbols(candidates))
    except Exception as exc:  # noqa: BLE001 - show the raw reply plus a parse error
        _store_generation_failure(
            _ADVISOR_SCOPE_KEY,
            prompt=prompt,
            raw=raw,
            pick_count=pick_count,
            auto_pick_count=auto_pick_count,
            fingerprint=fingerprint,
        )
        return f"Could not parse pasted advisor response: {exc}"

    _store_advisor_result(
        _ADVISOR_SCOPE_KEY,
        parsed=parsed,
        raw=raw,
        prompt=prompt,
        pick_count=pick_count,
        auto_pick_count=auto_pick_count,
        fingerprint=fingerprint,
    )
    return None


def _generate_advisor_report(
    store: SQLiteStore,
    *,
    candidates: Sequence[Mapping[str, Any]],
    pick_count: int | None,
    auto_pick_count: bool,
    positions: list[dict[str, Any]],
    fingerprint: str,
) -> str | None:
    """Run one Generate click through three phases: prompt, provider, parse.

    Each phase fails on its own so the drawer can name the phase that failed.
    Only provider exceptions use `report.explain_error`; prompt-build and parse
    failures return a phase-specific message. Every failure stores the seven
    keys with `report=None`, the `prompt`/`raw` gathered so far, and a shortfall
    equal to the requested pick count (zero when the advisor chooses the count).
    """
    scope_key = _ADVISOR_SCOPE_KEY
    prompt = ""
    raw = ""
    try:
        prompt = _build_advisor_prompt(
            store, candidates=candidates, pick_count=pick_count, positions=positions
        )
    except Exception as exc:  # noqa: BLE001 - keep the tab usable on any failure
        _store_generation_failure(
            scope_key,
            prompt="",
            raw="",
            pick_count=pick_count,
            auto_pick_count=auto_pick_count,
            fingerprint=fingerprint,
        )
        return f"Could not build advisor prompt: {exc}"

    try:
        raw = report_view.request_advisor_report(
            prompt,
            api_key=os.environ.get("OPENROUTER_API_KEY") or "",
            model=os.environ.get("OPENROUTER_MODEL") or report.REPORT_MODEL,
        )
    except Exception as exc:  # noqa: BLE001 - provider errors are shown, never raised
        _store_generation_failure(
            scope_key,
            prompt=prompt,
            raw="",
            pick_count=pick_count,
            auto_pick_count=auto_pick_count,
            fingerprint=fingerprint,
        )
        return report.explain_error(exc)

    if not raw.strip():
        _store_generation_failure(
            scope_key,
            prompt=prompt,
            raw=raw,
            pick_count=pick_count,
            auto_pick_count=auto_pick_count,
            fingerprint=fingerprint,
        )
        return "Advisor provider returned an empty reply; try Generate again."

    try:
        parsed = report.parse_advisor_reply(raw, prompt_allowed_symbols(candidates))
    except Exception as exc:  # noqa: BLE001 - show the raw reply plus a parse error
        _store_generation_failure(
            scope_key,
            prompt=prompt,
            raw=raw,
            pick_count=pick_count,
            auto_pick_count=auto_pick_count,
            fingerprint=fingerprint,
        )
        return f"Could not parse advisor response: {exc}"

    _store_advisor_result(
        scope_key,
        parsed=parsed,
        raw=raw,
        prompt=prompt,
        pick_count=pick_count,
        auto_pick_count=auto_pick_count,
        fingerprint=fingerprint,
    )
    return None


def _build_advisor_prompt(
    store: SQLiteStore,
    *,
    candidates: Sequence[Mapping[str, Any]],
    pick_count: int | None,
    positions: list[dict[str, Any]],
) -> str:
    """Holdings context from `portfolio_snapshot` + `portfolio_correlation`.

    The prompt carries only supplied screener rows and holdings; every number
    comes from local functions, never from the AI. A `None` pick count asks the
    advisor to choose how many candidates the evidence supports. Each row also
    carries its screener buy grade, so the advisor knows which candidates are
    highlighted without losing the freedom to pick another one.
    """
    summary, _stale = portfolio_snapshot(store, include_history=False)
    symbols, weights = backtest_allocation(summary)
    weight_by_symbol = dict(zip(symbols, weights))
    # Industry labels are optional prompt context; a failed lookup must not
    # abort generation, so fall back to an empty (all-missing) map.
    try:
        industry_by_symbol = _screener_industry(store, symbols)
    except Exception:  # noqa: BLE001 - industry is non-essential context
        industry_by_symbol = {}

    holdings: list[dict[str, Any]] = []
    for holding in summary.holdings:
        holdings.append(
            {
                "symbol": holding.symbol,
                "weight_pct": weight_by_symbol.get(holding.symbol),
                "industry": industry_by_symbol.get(holding.symbol.strip().upper()),
                "correlation": portfolio_correlation(
                    store, holding.symbol, summary, positions
                ),
            }
        )

    correlation_factor = portfolio_correlation_factor(store, symbols, weights)
    graded = [{**dict(row), "buy_tier": report.buy_tier(row)} for row in candidates]
    return report.advisor_report_prompt(
        graded,
        pick_count,
        holdings,
        correlation_factor,
    )


def _screener_industry(store: SQLiteStore, symbols: Sequence[str]) -> dict[str, Any]:
    """Screener industry per symbol (uppercased key); missing stays missing."""
    if not symbols:
        return {}
    rows, _, _ = store.get_stocks(
        filters={
            "symbol": {"values": [str(symbol).strip().upper() for symbol in symbols]}
        },
        page=1,
        page_size=len(symbols),
    )
    return {
        str(row.get("symbol") or "").strip().upper(): row.get("industry")
        for row in rows
    }
