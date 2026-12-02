import math

import pytest

from stonks.report import (
    ADVISOR_HEADINGS,
    ADVISOR_PROMPT_MAX_CANDIDATES,
    AdvisorPick,
    AdvisorReport,
    parse_advisor_reply,
)


def _reply(summary: str, picks: list[dict]) -> str:
    import json

    return json.dumps({"summary": summary, "picks": picks})


def _summary() -> str:
    return "\n\n".join(f"## {heading}\nText" for heading in ADVISOR_HEADINGS)


def test_parse_advisor_reply_accepts_fenced_json():
    text = (
        "```json\n"
        + _reply(_summary(), [{"symbol": "aaa", "weight": 12.5, "reason": "Growth"}])
        + "\n```"
    )
    parsed = parse_advisor_reply(text, {"AAA"})
    assert parsed == AdvisorReport(
        summary=_summary(),
        picks=(AdvisorPick("AAA", 12.5, "Growth"),),
    )


def test_parse_advisor_reply_drops_unknown_and_duplicate_symbols():
    text = _reply(
        _summary(),
        [
            {"symbol": "AAA", "weight": 10, "reason": "first"},
            {"symbol": "AAA", "weight": 8, "reason": "duplicate"},
            {"symbol": "ZZZ", "weight": 5, "reason": "not in pool"},
        ],
    )
    parsed = parse_advisor_reply(text, {"AAA", "BBB"})
    assert parsed.picks == (AdvisorPick("AAA", 10.0, "first"),)


def test_parse_advisor_reply_rejects_missing_heading():
    text = _reply(
        "## Summary\nOnly one heading",
        [{"symbol": "AAA", "weight": 10, "reason": "ok"}],
    )
    with pytest.raises(ValueError, match="headings"):
        parse_advisor_reply(text, {"AAA"})


def test_parse_advisor_reply_rejects_bad_weight():
    text = _reply(_summary(), [{"symbol": "AAA", "weight": -1, "reason": "bad"}])
    with pytest.raises(ValueError, match="weight"):
        parse_advisor_reply(text, {"AAA"})


def test_parse_advisor_reply_rejects_empty_picks():
    text = _reply(_summary(), [{"symbol": "ZZZ", "weight": 10, "reason": "unknown"}])
    with pytest.raises(ValueError, match="no valid picks"):
        parse_advisor_reply(text, {"AAA"})


def test_parse_advisor_reply_rejects_malformed_json():
    with pytest.raises(ValueError, match="not valid JSON"):
        parse_advisor_reply("{not json", {"AAA"})


from stonks.report import advisor_report_prompt


def test_advisor_prompt_uses_only_supplied_universe_and_holdings():
    rows = [
        {"symbol": "AAA", "price": 10, "pe_ratio": 12, "industry": "Software"},
        {"symbol": "BBB", "price": 20, "pe_ratio": 18, "industry": "Hardware"},
    ]
    holdings = [
        {
            "symbol": "HLD",
            "weight_pct": 60.0,
            "industry": "Energy",
            "correlation": None,
        },
    ]
    prompt = advisor_report_prompt(rows, 5, holdings, 0.42)
    assert "AAA" in prompt and "BBB" in prompt and "HLD" in prompt
    assert "ZZZ" not in prompt
    assert "5" in prompt
    assert "0.42" in prompt
    assert "JSON" in prompt
    assert all(heading in prompt for heading in ADVISOR_HEADINGS)


def test_advisor_prompt_lets_the_model_choose_the_pick_count():
    prompt = advisor_report_prompt(
        [{"symbol": "AAA", "price": 10}],
        None,
        [{"symbol": "HLD", "weight_pct": 60.0}],
        None,
    )

    assert "AI-selected (1–10)" in prompt
    assert "Choose the number of picks" in prompt
    assert "do not pad the list" in prompt


def test_advisor_prompt_marks_screener_highlights_and_allows_other_picks():
    prompt = advisor_report_prompt(
        [
            {"symbol": "AAA", "price": 10, "buy_tier": 1},
            {"symbol": "BBB", "price": 20, "buy_tier": 0},
        ],
        5,
        [],
        None,
    )

    assert "Screener highlight" in prompt
    assert "Top pick (5/5 signals)" in prompt
    assert "Not highlighted" in prompt
    assert "Prefer highlighted candidates" in prompt
    assert "may pick a non-highlighted candidate" in prompt


def test_advisor_prompt_states_weight_units_and_bans_citations():
    prompt = advisor_report_prompt(
        [{"symbol": "AAA", "price": 10}],
        5,
        [{"symbol": "HLD", "weight_pct": 60.0}],
        None,
    )
    assert "as a percent" in prompt
    assert "0.30" in prompt
    assert "source citations" in prompt


def test_advisor_prompt_requires_exact_field_labels_and_no_citations():
    prompt = advisor_report_prompt(
        [{"symbol": "AAA", "price": 10}],
        5,
        [{"symbol": "HLD", "weight_pct": 60.0}],
        None,
    )

    assert "exact displayed field label" in prompt
    assert "never rename" in prompt
    assert "source citations" in prompt


def test_advisor_system_instruction_requires_exact_field_labels():
    from stonks.report import ADVISOR_SYSTEM_INSTRUCTION

    assert "exact displayed field label" in ADVISOR_SYSTEM_INSTRUCTION
    assert "never rename" in ADVISOR_SYSTEM_INSTRUCTION
    assert "source citations" in ADVISOR_SYSTEM_INSTRUCTION


def test_advisor_system_instruction_states_weight_units():
    from stonks.report import ADVISOR_SYSTEM_INSTRUCTION

    assert "as a percent" in ADVISOR_SYSTEM_INSTRUCTION
    assert "0.30" in ADVISOR_SYSTEM_INSTRUCTION


@pytest.mark.parametrize(
    ("flag", "expected"),
    [
        (1, "Yes — whale"),
        (0, "No — not in largest buys"),
        (None, "Unknown — HedgeFollow unavailable"),
    ],
)
def test_advisor_prompt_explains_the_13f_whale_flag(flag, expected):
    prompt = advisor_report_prompt(
        [{"symbol": "AAA", "price": 10, "hedge_fund_buys": flag}],
        1,
        [],
        None,
    )

    assert f"| AAA | 10.00 | {expected} |" in prompt
    assert "13F Whale" in prompt
    assert "| 1.00 |" not in prompt


def test_advisor_prompt_bounds_candidate_rows_for_provider():
    rows = [{"symbol": f"S{i:03d}", "price": i + 1} for i in range(120)]
    holdings = [
        {"symbol": "HLD", "weight_pct": 40.0, "industry": None, "correlation": None}
    ]

    prompt = advisor_report_prompt(rows, 5, holdings, None)

    assert "S000" in prompt and "S099" in prompt
    assert "S100" not in prompt and "S119" not in prompt
    assert "bounded subset" in prompt
    assert "20" in prompt
    assert "HLD" in prompt


def test_prompt_tables_keep_multiline_cells_on_one_row():
    from stonks.report import _md_table

    table = _md_table(["Metric"], [["line1\nline2|pipe"]])
    assert table.splitlines() == ["| Metric |", "| --- |", "| line1 line2\\|pipe |"]


from stonks.advisor import advisor_candidate_rows, build_what_if, universe_fingerprint


def test_build_what_if_under_100_percent():
    result = build_what_if(
        [("H1", 60.0), ("H2", 40.0)],
        [AdvisorPick("AAA", 10.0, "a"), AdvisorPick("BBB", 20.0, "b")],
        [True, True],
    )
    assert result.total_target_pct == pytest.approx(30.0)
    assert result.current_total == pytest.approx(100.0)
    assert result.added_cash == pytest.approx(42.8571428571)
    assert result.after_total == pytest.approx(142.8571428571)
    assert result.after_weights == pytest.approx((42.0, 28.0, 10.0, 20.0))
    assert result.cap_applied is False


def test_build_what_if_caps_over_100_percent():
    result = build_what_if(
        [("H1", 100.0)],
        [AdvisorPick("AAA", 60.0, "a"), AdvisorPick("BBB", 60.0, "b")],
        [True, True],
    )
    assert result.cap_applied is True
    assert result.after_weights == pytest.approx((1.0, 49.5, 49.5))
    assert result.total_target_pct == pytest.approx(99.0)


def test_build_what_if_unchecked_pick_keeps_its_weight():
    result = build_what_if(
        [("H1", 60.0), ("H2", 40.0)],
        [AdvisorPick("AAA", 10.0, "a"), AdvisorPick("BBB", 20.0, "b")],
        [True, False],
    )
    assert result.after_weights == pytest.approx((54.0, 36.0, 10.0))
    assert result.total_target_pct == pytest.approx(10.0)


def test_build_what_if_zero_picks_leaves_allocation_unchanged():
    result = build_what_if(
        [("H1", 60.0), ("H2", 40.0)],
        [AdvisorPick("AAA", 10.0, "a")],
        [False],
    )
    assert result.after_symbols == result.current_symbols
    assert result.after_weights == pytest.approx(result.current_weights)
    assert result.added_cash == 0.0
    assert result.cap_applied is False


def test_build_what_if_clamps_float_overshoot_at_cap():
    result = build_what_if(
        [("H1", 100.0)],
        [AdvisorPick("AAA", 1e9, "a"), AdvisorPick("BBB", 1.0, "b")],
        [True, True],
    )
    assert result.cap_applied is True
    assert result.total_target_pct <= 99.0
    assert math.isfinite(result.after_total)
    assert result.after_total == pytest.approx(10000.0)


def test_prompt_allowed_symbols_matches_shown_rows_only():
    from stonks.advisor import prompt_allowed_symbols

    candidates = [
        {"symbol": f"S{i:03d}"} for i in range(ADVISOR_PROMPT_MAX_CANDIDATES + 1)
    ]
    allowed = prompt_allowed_symbols(candidates)
    assert "S000" in allowed
    assert f"S{ADVISOR_PROMPT_MAX_CANDIDATES - 1:03d}" in allowed
    assert f"S{ADVISOR_PROMPT_MAX_CANDIDATES:03d}" not in allowed


def test_build_what_if_without_holdings_has_no_rail():
    result = build_what_if([], [AdvisorPick("AAA", 10.0, "a")], [True])
    assert result.current_total == 0.0
    assert result.added_cash == 0.0
    assert result.after_symbols == ()


def test_universe_fingerprint_tracks_filters_and_search():
    assert universe_fingerprint({"a": 1, "b": 2}, "") == universe_fingerprint(
        {"b": 2, "a": 1}, ""
    )
    assert universe_fingerprint({"a": 1}, "") != universe_fingerprint({"a": 1}, "nvda")


def test_candidate_rows_exclude_held_symbols():
    calls = []

    class FakeStore:
        def get_stocks(
            self, *, filters, search_query, sort_column, sort_ascending, page, page_size
        ):
            calls.append((filters, search_query, page, page_size))
            return ([{"symbol": "AAA"}, {"symbol": "HOLD"}, {"symbol": "BBB"}], 0, 3)

    rows = advisor_candidate_rows(
        FakeStore(),
        active_filters={"pe_ratio": {"max": 20}},
        search_query="soft",
        sort_column=None,
        sort_ascending=True,
        held_symbols={"HOLD"},
    )
    assert [row["symbol"] for row in rows] == ["AAA", "BBB"]
    assert calls[0][1] == "soft"
    assert calls[0][3] >= 3


from stonks.backtest_view import queue_backtest_settings


def test_queue_backtest_settings_merges_defaults_and_forces_percent_mode():
    state = {}
    queue_backtest_settings(
        {
            "symbols": ["H1", "AAA"],
            "weights": [70.0, 30.0],
            "initial": 142.857,
            "contribution": 0.0,
        },
        state,
    )
    pending = state["backtest_pending_load"]
    assert pending["symbols"] == ["H1", "AAA"]
    assert pending["weights"] == [70.0, 30.0]
    assert pending["initial"] == 142.857
    assert pending["contribution"] == 0.0
    assert pending["allocation_mode"] == "percent"
    assert pending["rebalance"] == "annual"


from stonks import backtest_view


def test_queue_backtest_settings_defaults_to_streamlit_session_state(monkeypatch):
    state = {}
    monkeypatch.setattr(backtest_view.st, "session_state", state)
    queue_backtest_settings({"symbols": ["AAA"], "allocation_mode": "amount"})
    pending = state["backtest_pending_load"]
    assert pending["symbols"] == ["AAA"]
    assert pending["allocation_mode"] == "percent"


from stonks import report, report_view
from stonks.report import ADVISOR_SYSTEM_INSTRUCTION


def test_request_advisor_report_uses_advisor_instruction(monkeypatch):
    seen = {}

    def fake_request(prompt, **kwargs):
        seen.update(prompt=prompt, **kwargs)
        return "{}"

    monkeypatch.setattr(report, "request_report", fake_request)
    assert report_view.request_advisor_report("prompt", "key", "model") == "{}"
    assert seen == {
        "prompt": "prompt",
        "api_key": "key",
        "model": "model",
        "system_instruction": ADVISOR_SYSTEM_INSTRUCTION,
        "max_tokens": 4096,
        "reasoning": {"enabled": False},
    }


def test_request_advisor_report_does_not_cache_empty_replies(monkeypatch):
    calls = []

    def fake_request(prompt, **kwargs):
        calls.append(prompt)
        return ""

    monkeypatch.setattr(report, "request_report", fake_request)
    report_view._cached_report.clear()
    assert report_view.request_advisor_report("prompt", "key", "model") == ""
    assert report_view.request_advisor_report("prompt", "key", "model") == ""
    assert calls == ["prompt", "prompt"]


from streamlit.testing.v1 import AppTest

_DRAWER_APP = """
import streamlit as st
from stonks.report_view import render_advisor_report

render_advisor_report(
    scope_key="advisor-llm-report",
    heading="🧠 AI report",
    generate_clicked=False,
    generate_error=st.session_state["drawer_error"],
    cap_warning=st.session_state["drawer_cap"],
)
"""


def _drawer(state: dict, *, error: str | None = None, cap: bool = False) -> AppTest:
    at = AppTest.from_string(_DRAWER_APP, default_timeout=180)
    at.session_state["advisor-llm-report"] = state
    at.session_state["drawer_error"] = error
    at.session_state["drawer_cap"] = cap
    at.run()
    assert not at.exception, at.exception
    return at


def test_render_advisor_report_shows_summary_and_warnings():
    at = _drawer(
        {
            "report": AdvisorReport(summary="## Summary\nPick AAA", picks=()),
            "raw": "raw reply",
            "prompt": "PROMPT-AAA",
            "pick_count": 5,
            "fingerprint": "fp",
            "shortfall": 2,
        },
        error="provider failed",
        cap=True,
    )
    assert any("🧠 AI report" in str(e.label) for e in at.expander)
    assert any("## Summary" in str(md.value) for md in at.markdown)
    assert any("Model:" in str(c.value) for c in at.caption)
    assert any("provider failed" in str(err.value) for err in at.error)
    assert any("2 requested picks were unavailable" in str(w.value) for w in at.warning)
    assert any("99%" in str(w.value) for w in at.warning)
    assert not at.button


def test_render_advisor_report_shows_raw_reply_when_parse_failed():
    at = _drawer(
        {
            "report": None,
            "raw": "NOT JSON",
            "prompt": "PROMPT-RAW",
            "pick_count": 5,
            "fingerprint": "fp",
            "shortfall": 0,
        }
    )
    assert any(code.value == "NOT JSON" for code in at.code)
    assert not any("99%" in str(w.value) for w in at.warning)
    assert not any("were unavailable" in str(w.value) for w in at.warning)


def test_render_advisor_report_debug_toggle_shows_prompt():
    at = _drawer(
        {
            "report": None,
            "raw": "NOT JSON",
            "prompt": "PROMPT-DEBUG",
            "pick_count": 5,
            "fingerprint": "fp",
            "shortfall": 0,
        }
    )
    toggle = next(t for t in at.toggle if "Debug" in t.label)
    toggle.set_value(True).run()
    assert not at.exception, at.exception
    assert any(code.value == "PROMPT-DEBUG" for code in at.code)


_DRAWER_FACTORY_APP = """
import streamlit as st
from stonks.report_view import render_advisor_report


def factory():
    count = st.session_state.get("factory_count", 0) + 1
    st.session_state["factory_count"] = count
    return f"PROMPT-{count}"


render_advisor_report(
    scope_key="advisor-llm-report",
    heading="🧠 AI report",
    generate_clicked=False,
    generate_error=None,
    prompt_factory=factory,
)
"""

_DRAWER_PASTE_ERROR_APP = """
import streamlit as st
from stonks.report_view import render_advisor_report


def broken(raw):
    raise RuntimeError("paste boom")


render_advisor_report(
    scope_key="advisor-llm-report",
    heading="🧠 AI report",
    generate_clicked=False,
    generate_error=None,
    paste_handler=broken,
)
"""


def test_debug_prompt_is_rebuilt_when_no_result_is_stored():
    at = AppTest.from_string(_DRAWER_FACTORY_APP, default_timeout=180)
    at.run()
    toggle = next(t for t in at.toggle if "Debug" in t.label)
    toggle.set_value(True).run()
    assert any(code.value == "PROMPT-1" for code in at.code)

    at.run()
    assert not at.exception, at.exception
    assert any(code.value == "PROMPT-2" for code in at.code)


def test_drawer_shows_paste_handler_failure_without_crashing():
    at = AppTest.from_string(_DRAWER_PASTE_ERROR_APP, default_timeout=180)
    at.run()
    toggle = next(t for t in at.toggle if "Debug" in t.label)
    toggle.set_value(True).run()
    next(
        button for button in at.button if button.label == "Use pasted response"
    ).click().run()

    assert not at.exception, at.exception
    assert any(
        "Could not apply pasted advisor response" in str(e.value) for e in at.error
    )
