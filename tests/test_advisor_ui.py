import json

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from stonks import app, report
from stonks.advisor import universe_fingerprint
from stonks.report import AdvisorPick, AdvisorReport
from stonks.store import SQLiteStore


def _stock(symbol: str, price: float = 100.0) -> dict:
    return {
        "symbol": symbol,
        "description": f"{symbol} Inc",
        "industry": "Software",
        "price": price,
        "currency": "USD",
    }


def _app_with_db(db_path, monkeypatch) -> AppTest:
    real_init = SQLiteStore.__init__

    def _init(self, *args, **kwargs):
        kwargs.setdefault("db_path", db_path)
        return real_init(self, *args, **kwargs)

    monkeypatch.setattr(SQLiteStore, "__init__", _init)
    monkeypatch.setattr(app, "get_store", lambda: SQLiteStore(db_path=db_path))
    st.cache_resource.clear()
    at = AppTest.from_file("src/stonks/app.py", default_timeout=180)
    at.session_state["active_filters"] = {}
    at.run()
    return at


_ADVISOR_HEADINGS = (
    "Summary",
    "Why these picks",
    "Fit with your portfolio",
    "Diversification and concentration changes",
    "Risks and what would change the ranking",
    "TL;DR",
)


def _advisor_reply(picks: list[dict]) -> str:
    summary = "\n\n".join(
        f"## {heading}\nPasted text [Source: AAA, price]"
        for heading in _ADVISOR_HEADINGS
    )
    return json.dumps({"summary": summary, "picks": picks})


def _stored_state(picks, *, pick_count=5, auto_pick_count=False) -> dict:
    return {
        "report": AdvisorReport("## Summary\nAll six headings follow.", tuple(picks)),
        "raw": "raw reply",
        "prompt": "prompt with candidate rows",
        "pick_count": pick_count,
        "auto_pick_count": auto_pick_count,
        "fingerprint": universe_fingerprint({}, ""),
        "shortfall": 0,
    }


def _editor_table(at):
    editors = getattr(at, "data_editor", None) or at.dataframe
    return next(item for item in editors if "Weight %" in item.value.columns)


def _advisor_labels(at) -> list[str]:
    """Advisor tab labels in render order (AppTest has no public order API)."""
    main = at._tree.root[0]

    def _nodes(element):
        yield element
        for child in vars(element).get("children", {}).values():
            yield from _nodes(child)

    for root_child in main.children.values():
        for node in _nodes(root_child):
            if (
                type(node).__name__ == "Tab"
                and getattr(node, "label", "") == "🧠 Advisor"
            ):
                return [
                    str(getattr(descendant, "label", ""))
                    for child in vars(node).get("children", {}).values()
                    for descendant in _nodes(child)
                    if getattr(descendant, "label", "")
                ]
    raise AssertionError("Advisor tab not found")


def test_advisor_report_is_rendered_before_generate_controls(tmp_path, monkeypatch):
    store = SQLiteStore(db_path=tmp_path / "adv.db")
    store.replace_stocks([_stock("HLD", 100.0), _stock("AAA", 50.0)])
    store.add_position("HLD", 1, 100.0)
    at = _app_with_db(tmp_path / "adv.db", monkeypatch)
    at.session_state["advisor-llm-report"] = _stored_state(
        [AdvisorPick("AAA", 20.0, "Growth")]
    )
    at.run()
    labels = _advisor_labels(at)
    assert labels.index("🧠 AI report") < labels.index("✨ Generate recommendations")


def test_auto_pick_toggle_is_rendered_before_ai_report(tmp_path, monkeypatch):
    store = SQLiteStore(db_path=tmp_path / "adv.db")
    store.replace_stocks([_stock("HLD", 100.0), _stock("AAA", 50.0)])
    store.add_position("HLD", 1, 100.0)
    at = _app_with_db(tmp_path / "adv.db", monkeypatch)
    at.session_state["advisor-llm-report"] = _stored_state(
        [AdvisorPick("AAA", 20.0, "Growth")], auto_pick_count=True
    )
    at.run()
    labels = _advisor_labels(at)
    assert labels.index("Let AI choose the number of picks") < labels.index(
        "🧠 AI report"
    )
    assert "How many picks?" not in labels


def test_auto_pick_toggle_is_on_by_default(tmp_path, monkeypatch):
    store = SQLiteStore(db_path=tmp_path / "adv.db")
    store.replace_stocks([_stock("AAA", 50.0)])
    at = _app_with_db(tmp_path / "adv.db", monkeypatch)
    toggle = next(
        item for item in at.toggle if item.label == "Let AI choose the number of picks"
    )
    assert toggle.value is True
    assert not any(item.label == "How many picks?" for item in at.number_input)


def test_fixed_pick_count_shows_the_number_input(tmp_path, monkeypatch):
    store = SQLiteStore(db_path=tmp_path / "adv.db")
    store.replace_stocks([_stock("AAA", 50.0)])
    at = _app_with_db(tmp_path / "adv.db", monkeypatch)
    at.session_state["advisor_auto_pick_count"] = False
    at.run()

    toggle = next(
        item for item in at.toggle if item.label == "Let AI choose the number of picks"
    )
    assert toggle.value is False
    count = next(item for item in at.number_input if item.label == "How many picks?")
    assert count.value == 5


def test_auto_pick_count_stores_the_ai_selected_total(tmp_path, monkeypatch):
    from stonks import report_view

    monkeypatch.setattr(
        report_view,
        "request_advisor_report",
        lambda *args, **kwargs: _advisor_reply(
            [
                {"symbol": "AAA", "weight": 25.0, "reason": "Growth"},
                {"symbol": "BBB", "weight": 25.0, "reason": "Value"},
            ]
        ),
    )
    db_path = tmp_path / "adv.db"
    store = SQLiteStore(db_path=db_path)
    store.replace_stocks([_stock("AAA"), _stock("BBB")])
    at = _app_with_db(db_path, monkeypatch)
    next(
        button for button in at.button if button.label == "✨ Generate recommendations"
    ).click().run()

    assert not at.exception, at.exception
    state = at.session_state["advisor-llm-report"]
    assert state["auto_pick_count"] is True
    assert state["pick_count"] == 2
    assert state["shortfall"] == 0
    assert "AI-selected (1–10)" in state["prompt"]
    assert "Choose the number of picks" in state["prompt"]
    assert not any("stale" in str(w.value).lower() for w in at.warning)


def test_advisor_tab_comes_after_backtest(tmp_path, monkeypatch):
    at = _app_with_db(tmp_path / "adv.db", monkeypatch)
    assert [tab.label for tab in at.tabs] == [
        "📊 Screener",
        "⭐ Watchlist",
        "💼 Portfolio",
        "🧪 Backtest",
        "🧠 Advisor",
    ]


def test_empty_candidate_pool_skips_ai(tmp_path, monkeypatch):
    at = _app_with_db(tmp_path / "adv.db", monkeypatch)
    assert any(
        "No stocks match your current filters" in str(w.value) for w in at.warning
    )


def test_plain_rerun_does_not_call_provider(tmp_path, monkeypatch):
    from stonks import report_view

    store = SQLiteStore(db_path=tmp_path / "adv.db")
    store.replace_stocks([_stock("AAA")])

    def _forbidden(*args, **kwargs):
        raise AssertionError("provider called without Generate")

    monkeypatch.setattr(report_view, "request_advisor_report", _forbidden)
    at = _app_with_db(tmp_path / "adv.db", monkeypatch)
    assert not at.exception


def test_filter_change_marks_result_stale(tmp_path, monkeypatch):
    at = _app_with_db(tmp_path / "adv.db", monkeypatch)
    at.session_state["advisor-llm-report"] = {
        "report": None,
        "prompt": "old",
        "pick_count": 5,
        "fingerprint": "old-fingerprint",
    }
    at.run()
    assert any("stale" in str(w.value).lower() for w in at.warning)


def test_advisor_table_shows_pick_columns(tmp_path, monkeypatch):
    store = SQLiteStore(db_path=tmp_path / "adv.db")
    store.replace_stocks([_stock("AAA")])
    at = _app_with_db(tmp_path / "adv.db", monkeypatch)
    at.session_state["advisor-llm-report"] = {
        "report": AdvisorReport(
            "## Summary\nAll six headings follow.",
            (AdvisorPick("AAA", 20.0, "Growth"),),
        ),
        "prompt": "prompt",
        "pick_count": 5,
        "fingerprint": universe_fingerprint({}, ""),
    }
    at.run()
    # AppTest exposes st.data_editor as `dataframe` in Streamlit 1.56; newer
    # versions may expose a dedicated `data_editor` collection.
    editors = getattr(at, "data_editor", None) or at.dataframe
    table = next(item for item in editors if "Weight %" in item.value.columns)
    assert list(table.value.columns) == [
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
    ]


def test_handoff_uses_resulting_allocation_and_does_not_write_positions(
    tmp_path, monkeypatch
):
    db_path = tmp_path / "adv.db"
    store = SQLiteStore(db_path=db_path)
    store.replace_stocks([_stock("HLD", 100.0), _stock("AAA", 50.0)])
    store.add_position("HLD", 1, 100.0)
    at = _app_with_db(db_path, monkeypatch)
    at.session_state["advisor-llm-report"] = {
        "report": AdvisorReport(
            "## Summary\nAll six headings follow.",
            (AdvisorPick("AAA", 20.0, "Growth"),),
        ),
        "prompt": "prompt",
        "pick_count": 5,
        "fingerprint": universe_fingerprint({}, ""),
    }
    at.run()
    before = store.get_positions()
    next(
        button for button in at.button if button.label == "🧪 Send to backtest"
    ).click().run()
    settings = at.session_state["backtest_settings"]
    assert settings["symbols"] == ["HLD", "AAA"]
    assert settings["weights"] == pytest.approx([80.0, 20.0])
    assert settings["initial"] == pytest.approx(125.0)
    assert settings["contribution"] == 0.0
    assert store.get_positions() == before


def test_no_priced_holdings_shows_warning_and_disabled_handoff(tmp_path, monkeypatch):
    store = SQLiteStore(db_path=tmp_path / "adv.db")
    store.replace_stocks([_stock("AAA")])
    at = _app_with_db(tmp_path / "adv.db", monkeypatch)
    at.session_state["advisor-llm-report"] = {
        # A stored report with no picks must still reach the no-priced rail.
        "report": AdvisorReport("## Summary\nAll six headings follow.", ()),
        "prompt": "prompt",
        "pick_count": 5,
        "fingerprint": universe_fingerprint({}, ""),
    }
    at.run()
    assert any(
        "Add a priced portfolio to use what-if" in str(w.value) for w in at.warning
    )
    button = next(
        button for button in at.button if button.label == "🧪 Send to backtest"
    )
    assert button.proto.disabled


def test_generate_malformed_reply_shows_parse_error_and_raw(tmp_path, monkeypatch):
    from stonks import report_view

    db_path = tmp_path / "adv.db"
    store = SQLiteStore(db_path=db_path)
    store.replace_stocks([_stock("AAA"), _stock("BBB"), _stock("CCC")])
    monkeypatch.setattr(
        report_view, "request_advisor_report", lambda *a, **k: "NOT JSON"
    )
    at = _app_with_db(db_path, monkeypatch)
    at.session_state["advisor_auto_pick_count"] = False
    at.session_state["advisor_pick_count"] = 3
    next(
        button for button in at.button if button.label == "✨ Generate recommendations"
    ).click().run()
    assert not at.exception, at.exception

    assert any("Could not parse advisor response" in str(e.value) for e in at.error)
    assert any(code.value == "NOT JSON" for code in at.code)
    state = at.session_state["advisor-llm-report"]
    assert state["report"] is None
    assert state["raw"] == "NOT JSON"
    assert "AAA" in state["prompt"]
    assert state["shortfall"] == 3


def test_generate_empty_reply_shows_clear_provider_error(tmp_path, monkeypatch):
    from stonks import report_view

    db_path = tmp_path / "adv.db"
    store = SQLiteStore(db_path=db_path)
    store.replace_stocks([_stock("AAA"), _stock("BBB"), _stock("CCC")])
    monkeypatch.setattr(report_view, "request_advisor_report", lambda *a, **k: "")
    at = _app_with_db(db_path, monkeypatch)
    at.session_state["advisor_auto_pick_count"] = False
    at.session_state["advisor_pick_count"] = 3
    next(
        button for button in at.button if button.label == "✨ Generate recommendations"
    ).click().run()
    assert not at.exception, at.exception

    assert any("empty reply" in str(e.value).lower() for e in at.error)
    state = at.session_state["advisor-llm-report"]
    assert state["report"] is None
    assert state["raw"] == ""
    assert "AAA" in state["prompt"]
    assert state["shortfall"] == 3


def test_zero_matching_rows_skips_provider(tmp_path, monkeypatch):
    from stonks import report_view

    def _forbidden(*args, **kwargs):
        raise AssertionError("provider called with zero matching rows")

    monkeypatch.setattr(report_view, "request_advisor_report", _forbidden)
    at = _app_with_db(tmp_path / "adv.db", monkeypatch)
    assert any(
        "No stocks match your current filters" in str(w.value) for w in at.warning
    )
    assert not any(
        button.label == "✨ Generate recommendations" for button in at.button
    )


def test_all_matching_symbols_already_held_skips_provider(tmp_path, monkeypatch):
    from stonks import report_view

    def _forbidden(*args, **kwargs):
        raise AssertionError("provider called with no new candidates")

    db_path = tmp_path / "adv.db"
    store = SQLiteStore(db_path=db_path)
    store.replace_stocks([_stock("AAA"), _stock("BBB")])
    store.add_position("AAA", 1, 100.0)
    store.add_position("BBB", 1, 100.0)
    monkeypatch.setattr(report_view, "request_advisor_report", _forbidden)
    at = _app_with_db(db_path, monkeypatch)
    assert any(
        "No new stocks match your current filters" in str(w.value) for w in at.warning
    )
    assert not any(
        button.label == "✨ Generate recommendations" for button in at.button
    )


def test_pick_count_change_marks_stale_disables_handoff_and_keeps_picks(
    tmp_path, monkeypatch
):
    db_path = tmp_path / "adv.db"
    store = SQLiteStore(db_path=db_path)
    store.replace_stocks(
        [
            _stock("HLD", 100.0),
            _stock("AAA", 50.0),
            _stock("BBB", 50.0),
            _stock("CCC", 50.0),
        ]
    )
    store.add_position("HLD", 1, 100.0)
    at = _app_with_db(db_path, monkeypatch)
    at.session_state["advisor_auto_pick_count"] = False
    at.session_state["advisor-llm-report"] = _stored_state(
        [
            AdvisorPick("AAA", 10.0, "a"),
            AdvisorPick("BBB", 10.0, "b"),
            AdvisorPick("CCC", 10.0, "c"),
        ]
    )
    at.run()
    assert not any("stale" in str(w.value).lower() for w in at.warning)
    fresh = next(
        button for button in at.button if button.label == "🧪 Send to backtest"
    )
    assert not fresh.proto.disabled

    at.session_state["advisor_pick_count"] = 1
    at.run()
    assert any("stale" in str(w.value).lower() for w in at.warning)
    stale = next(
        button for button in at.button if button.label == "🧪 Send to backtest"
    )
    assert stale.proto.disabled
    assert len(_editor_table(at).value) == 5


def test_sort_change_alone_does_not_mark_results_stale(tmp_path, monkeypatch):
    db_path = tmp_path / "adv.db"
    store = SQLiteStore(db_path=db_path)
    store.replace_stocks([_stock("HLD", 100.0), _stock("AAA", 50.0)])
    store.add_position("HLD", 1, 100.0)
    at = _app_with_db(db_path, monkeypatch)
    at.session_state["advisor_auto_pick_count"] = False
    at.session_state["advisor-llm-report"] = _stored_state(
        [AdvisorPick("AAA", 20.0, "a")]
    )
    at.run()
    assert not any("stale" in str(w.value).lower() for w in at.warning)

    sort = next(box for box in at.selectbox if box.label == "📊 Sort by")
    sort.set_value("Stock Price").run()
    assert not at.exception, at.exception
    assert not any("stale" in str(w.value).lower() for w in at.warning)
    button = next(
        button for button in at.button if button.label == "🧪 Send to backtest"
    )
    assert not button.proto.disabled


def test_cap_warning_reaches_rail_and_drawer(tmp_path, monkeypatch):
    db_path = tmp_path / "adv.db"
    store = SQLiteStore(db_path=db_path)
    store.replace_stocks(
        [_stock("HLD", 100.0), _stock("AAA", 50.0), _stock("BBB", 50.0)]
    )
    store.add_position("HLD", 1, 100.0)
    at = _app_with_db(db_path, monkeypatch)
    at.session_state["advisor-llm-report"] = _stored_state(
        [AdvisorPick("AAA", 60.0, "a"), AdvisorPick("BBB", 60.0, "b")]
    )
    at.run()
    assert not at.exception, at.exception
    assert len([w for w in at.warning if "99%" in str(w.value)]) == 2


def test_pasted_advisor_reply_drives_table_and_handoff_without_provider(
    tmp_path, monkeypatch
):
    from stonks import report_view

    def _forbidden(*args, **kwargs):
        raise AssertionError("provider called for pasted advisor reply")

    monkeypatch.setattr(report_view, "request_advisor_report", _forbidden)
    db_path = tmp_path / "adv.db"
    store = SQLiteStore(db_path=db_path)
    store.replace_stocks([_stock("HLD", 100.0), _stock("AAA", 50.0)])
    store.add_position("HLD", 1, 100.0)
    at = _app_with_db(db_path, monkeypatch)
    at.session_state["advisor_auto_pick_count"] = False
    at.session_state["advisor-llm-report-debug"] = True
    at.run()

    paste = next(
        area for area in at.text_area if area.label == "Paste advisor response"
    )
    paste.set_value(
        _advisor_reply(
            [
                {
                    "symbol": "AAA",
                    "weight": 20.0,
                    "reason": "Growth [Source: AAA, price]",
                },
                {"symbol": "ZZZ", "weight": 10.0, "reason": "Unknown"},
            ]
        )
    ).run()
    next(
        button for button in at.button if button.label == "Use pasted response"
    ).click().run()

    assert not at.exception, at.exception
    assert any("🧠 AI report" in str(e.label) for e in at.expander)
    assert [row["Symbol"] for row in _editor_table(at).value.to_dict("records")] == [
        "HLD",
        "AAA",
        "Total",
    ]
    state = at.session_state["advisor-llm-report"]
    assert [pick.symbol for pick in state["report"].picks] == ["AAA"]
    assert "AAA" in state["prompt"]
    assert state["fingerprint"] == universe_fingerprint({}, "")
    assert state["shortfall"] == 4
    assert not any("stale" in str(warning.value).lower() for warning in at.warning)
    handoff = next(
        button for button in at.button if button.label == "🧪 Send to backtest"
    )
    assert not handoff.proto.disabled


def test_pasted_malformed_reply_shows_clear_parse_error(tmp_path, monkeypatch):
    db_path = tmp_path / "adv.db"
    SQLiteStore(db_path=db_path).replace_stocks([_stock("AAA")])
    at = _app_with_db(db_path, monkeypatch)
    at.session_state["advisor_auto_pick_count"] = False
    at.session_state["advisor-llm-report-debug"] = True
    at.run()

    paste = next(
        area for area in at.text_area if area.label == "Paste advisor response"
    )
    paste.set_value("NOT JSON").run()
    next(
        button for button in at.button if button.label == "Use pasted response"
    ).click().run()

    assert not at.exception, at.exception
    assert any(
        "Could not parse pasted advisor response" in str(e.value) for e in at.error
    )
    state = at.session_state["advisor-llm-report"]
    assert state["report"] is None
    assert state["raw"] == "NOT JSON"
    assert state["shortfall"] == 5


def test_pasted_empty_reply_shows_clear_error(tmp_path, monkeypatch):
    db_path = tmp_path / "adv.db"
    SQLiteStore(db_path=db_path).replace_stocks([_stock("AAA")])
    at = _app_with_db(db_path, monkeypatch)
    at.session_state["advisor-llm-report-debug"] = True
    at.run()

    paste = next(
        area for area in at.text_area if area.label == "Paste advisor response"
    )
    paste.set_value("   ").run()
    next(
        button for button in at.button if button.label == "Use pasted response"
    ).click().run()

    assert not at.exception, at.exception
    assert any(
        "pasted advisor response is empty" in str(e.value).lower() for e in at.error
    )
    state = at.session_state["advisor-llm-report"]
    assert state["report"] is None
    assert state["raw"] == "   "


def test_generate_refresh_does_not_show_stale_warning(tmp_path, monkeypatch):
    from stonks import report_view

    monkeypatch.setattr(
        report_view,
        "request_advisor_report",
        lambda *args, **kwargs: _advisor_reply(
            [
                {"symbol": "AAA", "weight": 25.0, "reason": "Growth"},
                {"symbol": "BBB", "weight": 25.0, "reason": "Value"},
            ]
        ),
    )
    db_path = tmp_path / "adv.db"
    store = SQLiteStore(db_path=db_path)
    store.replace_stocks([_stock("AAA"), _stock("BBB")])
    at = _app_with_db(db_path, monkeypatch)
    at.session_state["advisor_auto_pick_count"] = False
    at.session_state["advisor_pick_count"] = 2
    at.session_state["advisor-llm-report"] = _stored_state(
        [AdvisorPick("AAA", 20.0, "a")], pick_count=5
    )
    next(
        button for button in at.button if button.label == "✨ Generate recommendations"
    ).click().run()

    assert not at.exception, at.exception
    assert not any("stale" in str(w.value).lower() for w in at.warning)
    state = at.session_state["advisor-llm-report"]
    assert state["pick_count"] == 2
    assert [pick.symbol for pick in state["report"].picks] == ["AAA", "BBB"]


def test_paste_drops_symbol_outside_prompted_subset(tmp_path, monkeypatch):
    db_path = tmp_path / "adv.db"
    rows = [
        _stock(f"S{i:03d}") for i in range(report.ADVISOR_PROMPT_MAX_CANDIDATES + 1)
    ]
    SQLiteStore(db_path=db_path).replace_stocks(rows)
    at = _app_with_db(db_path, monkeypatch)
    at.session_state["advisor-llm-report-debug"] = True
    at.run()
    omitted = f"S{report.ADVISOR_PROMPT_MAX_CANDIDATES:03d}"
    paste = next(
        area for area in at.text_area if area.label == "Paste advisor response"
    )
    paste.set_value(
        _advisor_reply(
            [{"symbol": omitted, "weight": 20.0, "reason": "Not in the prompt"}]
        )
    ).run()
    next(
        button for button in at.button if button.label == "Use pasted response"
    ).click().run()

    assert not at.exception, at.exception
    assert any("no valid picks" in str(e.value).lower() for e in at.error)
    assert at.session_state["advisor-llm-report"]["report"] is None


def test_pasted_empty_reply_does_not_build_prompt(tmp_path, monkeypatch):
    db_path = tmp_path / "adv.db"
    SQLiteStore(db_path=db_path).replace_stocks([_stock("AAA")])
    at = _app_with_db(db_path, monkeypatch)
    at.session_state["advisor-llm-report-debug"] = True
    at.run()
    paste = next(
        area for area in at.text_area if area.label == "Paste advisor response"
    )
    paste.set_value("   ").run()
    next(
        button for button in at.button if button.label == "Use pasted response"
    ).click().run()

    assert not at.exception, at.exception
    assert any(
        "pasted advisor response is empty" in str(e.value).lower() for e in at.error
    )


def test_pasted_reply_with_prompt_failure_shows_clear_error(tmp_path, monkeypatch):
    from stonks import advisor

    def _broken(*args, **kwargs):
        raise RuntimeError("prompt boom")

    monkeypatch.setattr(advisor, "_build_advisor_prompt", _broken)
    db_path = tmp_path / "adv.db"
    SQLiteStore(db_path=db_path).replace_stocks([_stock("AAA")])
    at = _app_with_db(db_path, monkeypatch)
    at.session_state["advisor-llm-report-debug"] = True
    at.run()
    reply = _advisor_reply([{"symbol": "AAA", "weight": 20.0, "reason": "Growth"}])
    paste = next(
        area for area in at.text_area if area.label == "Paste advisor response"
    )
    paste.set_value(reply).run()
    next(
        button for button in at.button if button.label == "Use pasted response"
    ).click().run()

    assert not at.exception, at.exception
    assert any("Could not build advisor prompt" in str(e.value) for e in at.error)
    state = at.session_state["advisor-llm-report"]
    assert state["report"] is None
    assert state["raw"] == reply


def test_newly_held_pick_drops_from_table_and_disables_handoff(tmp_path, monkeypatch):
    db_path = tmp_path / "adv.db"
    store = SQLiteStore(db_path=db_path)
    store.replace_stocks(
        [_stock("HLD", 100.0), _stock("AAA", 50.0), _stock("BBB", 50.0)]
    )
    store.add_position("HLD", 1, 100.0)
    at = _app_with_db(db_path, monkeypatch)
    at.session_state["advisor-llm-report"] = _stored_state(
        [AdvisorPick("AAA", 20.0, "a")]
    )
    store.add_position("AAA", 1, 50.0)
    at.run()

    assert not at.exception, at.exception
    editors = getattr(at, "data_editor", None) or at.dataframe
    assert not [item for item in editors if "Weight %" in item.value.columns]
    handoff = next(
        button for button in at.button if button.label == "🧪 Send to backtest"
    )
    assert handoff.proto.disabled


def test_zero_weight_pick_does_not_reach_handoff(tmp_path, monkeypatch):
    db_path = tmp_path / "adv.db"
    store = SQLiteStore(db_path=db_path)
    store.replace_stocks([_stock("HLD", 100.0), _stock("AAA", 50.0)])
    store.add_position("HLD", 1, 100.0)
    at = _app_with_db(db_path, monkeypatch)
    at.session_state["advisor-llm-report"] = _stored_state(
        [AdvisorPick("AAA", 0.0, "a")]
    )
    at.run()

    assert not at.exception, at.exception
    editors = getattr(at, "data_editor", None) or at.dataframe
    assert not [item for item in editors if "Weight %" in item.value.columns]
    handoff = next(
        button for button in at.button if button.label == "🧪 Send to backtest"
    )
    assert handoff.proto.disabled
