"""Tests for the screener's filter helpers and unified screen loading."""

import pandas as pd

from stonks import app
from stonks.config import COLUMN_HELP


def test_prune_filters_removes_empty_bounds_and_values() -> None:
    raw = {
        "pe_ratio": {"min": None, "max": None},
        "exchange": {"values": []},
        "market_cap": {"min": 1000},
        "valid_enum": {"values": ["NYSE"]},
    }
    pruned = app._prune_filters(raw)
    assert "pe_ratio" not in pruned
    assert "exchange" not in pruned
    assert pruned["market_cap"] == {"min": 1000}
    assert pruned["valid_enum"] == {"values": ["NYSE"]}


def test_apply_screen_state_prunes_filters_and_defaults_sort_ascending(
    monkeypatch,
) -> None:
    state: dict = {}
    monkeypatch.setattr(app.st, "session_state", state)

    app.apply_screen_state(
        {
            "filters": {
                "pe_ratio": {"min": None, "max": None},
                "symbol": {"values": ["A"]},
            },
            "view_preset": "Valuation",
            "sort_column": "pe_ratio",
        }
    )

    assert state["active_filters"] == {"symbol": {"values": ["A"]}}
    assert state["view_preset"] == "Valuation"
    assert state["sort_column"] == "pe_ratio"
    assert state["sort_ascending"] is True
    assert state["current_page"] == 1


def test_hedge_fund_flag_is_labelled_as_a_13f_whale() -> None:
    from stonks.config import COLUMN_DISPLAY_NAMES

    assert COLUMN_DISPLAY_NAMES["hedge_fund_buys"] == "13F Whale"


def test_cyclical_risk_flag_renders_a_badge() -> None:
    assert app._fmt_cyclical_risk(1) == "⚠️ Peak"


def _buy_row(**overrides):
    row = {
        "lynch_upside_pct": 10.0,
        "dcf_upside_pct": 10.0,
        "hedge_fund_buys": 1,
        "rating": "Buy",
        "valuation_triangulation": "Strong Consensus",
        "valuation_upside_capped_pct": 10.0,
        "cyclical_peak_risk": 0,
    }
    row.update(overrides)
    return row


def test_screener_buy_tier_grades_the_five_signals() -> None:
    assert app._screener_buy_tier(_buy_row()) == 1
    assert app._screener_buy_tier(_buy_row(rating="Hold")) == 2
    assert app._screener_buy_tier(_buy_row(rating="Hold", hedge_fund_buys=0)) == 3
    assert (
        app._screener_buy_tier(
            _buy_row(rating="Hold", hedge_fund_buys=0, lynch_upside_pct=-1)
        )
        == 0
    )
    assert (
        app._screener_buy_tier(_buy_row(dcf_upside_pct=80, dcf_upside_low_pct=-1)) == 2
    )


def test_screener_buy_tier_excludes_cyclical_peaks_and_negative_upside() -> None:
    assert app._screener_buy_tier(_buy_row(cyclical_peak_risk=1)) == 0
    assert app._screener_buy_tier(_buy_row(valuation_upside_capped_pct=-2)) == 0


def test_screener_tints_are_distinct_quality_grades() -> None:
    assert set(app._SCREENER_TINTS) == {1, 2, 3}
    assert len(set(app._SCREENER_TINTS.values())) == 3


def test_sync_time_text_tolerates_malformed_metadata() -> None:
    assert app._sync_time_text(None) == "never"
    assert app._sync_time_text("") == "never"
    assert app._sync_time_text("not-a-timestamp") == "an unknown time"
    assert app._sync_time_text("nan") == "an unknown time"
    assert app._sync_time_text("1e400") == "an unknown time"
    assert app._sync_time_text("0") != "an unknown time"
    assert app._fmt_cyclical_risk(0) == ""
    assert app._fmt_cyclical_risk(None) == "—"


def test_screener_labels_are_self_explanatory() -> None:
    from stonks.config import COLUMN_DISPLAY_NAMES

    assert COLUMN_DISPLAY_NAMES["valuation_triangulation"] == "Valuation Agreement"
    assert COLUMN_DISPLAY_NAMES["valuation_upside_capped_pct"] == "Avg Upside %"
    assert COLUMN_DISPLAY_NAMES["shares_insiders_percent"] == "Insider Ownership %"
    assert COLUMN_DISPLAY_NAMES["current_ratio"] == "Short-Term Liquidity"


def test_column_titles_carry_no_emoji() -> None:
    from stonks.config import COLUMN_DISPLAY_NAMES

    for column, label in COLUMN_DISPLAY_NAMES.items():
        assert not any(ord(char) > 0x2100 for char in label), column
    assert COLUMN_DISPLAY_NAMES["fcf_margin_pct"] == "FCF Margin %"


def test_insider_ratio_appears_in_no_view_preset() -> None:
    from stonks.config import NUMERIC_FILTER_COLUMNS, VIEW_PRESETS

    for name, columns in VIEW_PRESETS.items():
        assert "shares_insiders_pct" not in columns, name
        if name in ("Overview", "Quality"):
            assert "shares_insiders_percent" in columns

    # The raw ratio stays filterable; it is only hidden as a display column.
    assert "shares_insiders_pct" in NUMERIC_FILTER_COLUMNS
    assert "shares_insiders_percent" in NUMERIC_FILTER_COLUMNS


def test_upside_cells_carry_their_direction() -> None:
    assert app._fmt_upside(18.4) == "🟢 +18.4%"
    assert app._fmt_upside(-12.0) == "🔴 -12.0%"
    assert app._fmt_upside(None) == "—"
    assert app._fmt_upside(float("nan")) == "—"


def test_valuation_ranges_always_show_both_endpoints_and_mark_empty_unavailable() -> (
    None
):
    single = app._valuation_range_text(
        {
            "dcf_model_count": 1,
            "dcf_fair_value_low": 42.0,
            "dcf_fair_value_high": 42.0,
        },
        "dcf",
    )
    missing = app._valuation_range_text(
        {
            "lynch_model_count": 0,
            "lynch_fair_value_low": None,
            "lynch_fair_value_high": None,
        },
        "lynch",
    )

    assert single == "42.00 – 42.00"
    assert (
        app._valuation_upside_range_text(
            {
                "dcf_model_count": 1,
                "dcf_upside_low_pct": 10.0,
                "dcf_upside_high_pct": 10.0,
            },
            "dcf",
        )
        == "10.00% – 10.00%"
    )
    assert missing == "Unavailable"


def test_model_counts_are_not_shown_in_any_screener_preset() -> None:
    from stonks.config import VIEW_PRESETS

    for name, columns in VIEW_PRESETS.items():
        assert "dcf_model_count" not in columns, name
        assert "lynch_model_count" not in columns, name


def test_screener_source_columns_are_configured_as_open_links() -> None:
    config = app._column_help_config(["StockAnalysis", "GuruFocus"])

    assert config["StockAnalysis"]["type_config"]["display_text"] == "Open"
    assert config["GuruFocus"]["type_config"]["display_text"] == "Open"


def test_13f_flag_distinguishes_unflagged_from_unknown() -> None:
    assert app._fmt_flag(1) == "🐋"
    assert app._fmt_flag(0) == "✗"
    assert app._fmt_flag(None) == "—"
    assert app._fmt_flag(float("nan")) == "—"


def test_13f_flag_help_documents_every_glyph() -> None:
    help_text = COLUMN_HELP["hedge_fund_buys"]
    assert "🐋" in help_text
    assert "✗" in help_text
    assert "—" in help_text


def test_current_ratio_marks_liquidity_bands() -> None:
    assert app._fmt_current_ratio(0.82) == "🔴 0.82"
    assert app._fmt_current_ratio(1.4) == "🟡 1.40"
    assert app._fmt_current_ratio(2.1) == "🟢 2.10"
    assert app._fmt_current_ratio(None) == "—"


def test_column_help_config_exposes_tooltips_for_visible_columns() -> None:
    config = app._column_help_config(["Symbol", "Short-Term Liquidity", "Not A Column"])

    assert "Not A Column" not in config
    assert config["Symbol"]["help"] == COLUMN_HELP["symbol"]

    liquidity = config["Short-Term Liquidity"]
    assert liquidity["label"] == "Short-Term Liquidity"
    assert "current ratio" in liquidity["help"].lower()

    agreement = app._column_help_config(["Valuation Agreement"])["Valuation Agreement"]
    assert "four valuation signals" in agreement["help"]

    whale = app._column_help_config(["13F Whale"])["13F Whale"]
    assert "45 days" in whale["help"]
    assert "crowding is not a signal on its own" in whale["help"]


def test_model_agreement_cells_carry_a_badge() -> None:
    assert app._fmt_model_agreement("Strong Consensus") == "🟢 Strong Consensus"
    assert app._fmt_model_agreement("Moderate Value") == "🟡 Moderate Value"
    assert (
        app._fmt_model_agreement("Model Divergence / Outlier")
        == "🔴 Divergence / Outlier"
    )
    assert app._fmt_model_agreement("Cyclical Distorted") == "🟣 Cyclical Distorted"
    assert app._fmt_model_agreement("Unrated / Insufficient Data") == (
        "⚪ Insufficient Data"
    )
    assert app._fmt_model_agreement(None) == "—"
    assert app._fmt_model_agreement("") == "—"
    # An unknown verdict is shown as-is rather than silently blanked.
    assert app._fmt_model_agreement("Something New") == "Something New"


def test_cell_formatters_leave_the_sorted_frame_untouched() -> None:
    frame = pd.DataFrame(
        {
            "symbol": ["AAA", "BBB", "CCC"],
            "Avg Upside %": [18.4, -12.0, None],
            "Short-Term Liquidity": [0.82, 1.4, None],
            "Insider Ownership %": [3.9, 1.2, None],
            "Valuation Agreement": [
                "Strong Consensus",
                "Moderate Value",
                None,
            ],
        }
    )
    original = frame.copy(deep=True)

    display = app._format_display_frame(frame)

    pd.testing.assert_frame_equal(frame, original)
    assert display["Avg Upside %"].tolist() == ["🟢 +18.4%", "🔴 -12.0%", "—"]
    assert display["Short-Term Liquidity"].tolist() == ["🔴 0.82", "🟡 1.40", "—"]
    assert display["Valuation Agreement"].tolist() == [
        "🟢 Strong Consensus",
        "🟡 Moderate Value",
        "—",
    ]
    assert display["Insider Ownership %"].iloc[0] == "3.90%"


def test_column_help_states_the_formulas_that_were_unclear() -> None:
    from stonks.config import COLUMN_HELP

    assert "÷" in COLUMN_HELP["current_ratio"]
    assert "below 1" in COLUMN_HELP["current_ratio"]
    assert "÷" in COLUMN_HELP["fcf_margin_pct"]
    assert "capped at 150%" in COLUMN_HELP["valuation_upside_capped_pct"]
    assert "Strong Consensus" in COLUMN_HELP["valuation_triangulation"]
    # Every badge used by the cells is explained in the column guide.
    for badge in ("🟢", "🟡", "🔴"):
        assert badge in COLUMN_HELP["current_ratio"]
    for badge in ("🟢", "🟡", "🔴", "🟣", "⚪"):
        assert badge in COLUMN_HELP["valuation_triangulation"]
