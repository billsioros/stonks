"""AppTest coverage for the screener AI report and the single screener heading."""

from streamlit.testing.v1 import AppTest

from stonks.store import SQLiteStore

TEST_SYMBOL = "ZZSCR"


def _app() -> AppTest:
    at = AppTest.from_file("src/stonks/app.py", default_timeout=180)
    at.run()
    return at


def _seed_row(store: SQLiteStore) -> None:
    """The report lives below the table, so the screener needs at least one row."""
    store.save_stock(
        TEST_SYMBOL,
        {
            "description": "Screener report fixture",
            "market_cap": 1_000_000_000.0,
            "price": 10.0,
            "pe_ratio": 12.0,
            # Make the fixture a top-tier row so the tinted render path is exercised.
            "lynch_upside_pct": 10.0,
            "dcf_upside_pct": 10.0,
            "hedge_fund_buys": 1,
            "rating": "Buy",
            "valuation_triangulation": "Strong Consensus",
            "valuation_upside_capped_pct": 10.0,
            "cyclical_peak_risk": 0,
        },
    )


def _drop_row(store: SQLiteStore) -> None:
    with store._connect() as conn:
        conn.execute("DELETE FROM stocks WHERE symbol = ?", (TEST_SYMBOL,))
        conn.commit()


def test_screener_heading_appears_only_as_the_tab_label() -> None:
    at = _app()
    assert "📊 Screener" in [tab.label for tab in at.tabs]
    assert not [md for md in at.markdown if "📊 Screener" in str(md.value)]


def test_screener_renders_a_tinted_table_without_an_exception() -> None:
    store = SQLiteStore()
    _seed_row(store)
    try:
        at = AppTest.from_file("src/stonks/app.py", default_timeout=180)
        at.session_state["active_filters"] = {"symbol": {"values": [TEST_SYMBOL]}}
        at.run()
        assert not at.exception
        assert at.dataframe
        table = next(
            item
            for item in at.dataframe
            if {"StockAnalysis", "GuruFocus"} <= set(item.value.columns)
        )
        assert table.value.loc[0, "StockAnalysis"] == (
            f"https://stockanalysis.com/stocks/{TEST_SYMBOL.lower()}/"
        )
        assert table.value.loc[0, "GuruFocus"] == (
            "https://www.gurufocus.com/term/"
            f"intrinsic-value-dcf-earnings-based/{TEST_SYMBOL}"
        )
        assert any("Row tint" in str(caption.value) for caption in at.caption)
    finally:
        _drop_row(store)


def test_ai_report_is_an_opt_in_expander() -> None:
    store = SQLiteStore()
    _seed_row(store)
    try:
        at = AppTest.from_file("src/stonks/app.py", default_timeout=180)
        # The default screen filters hard enough to hide a single seeded row.
        at.session_state["active_filters"] = {}
        at.run()
        assert [e for e in at.expander if "AI report" in str(e.label)]
        assert any(button.label == "Generate report" for button in at.button)
        assert not [md for md in at.markdown if "## Summary" in str(md.value)]
    finally:
        _drop_row(store)


def test_screener_uses_fresh_rows_after_data_changes(tmp_path, monkeypatch) -> None:
    import streamlit as st

    from stonks import app
    from stonks.store import SQLiteStore

    db_path = tmp_path / "fresh.db"
    store = SQLiteStore(db_path=db_path)
    store.replace_stocks(
        [
            {"symbol": "AAA", "ev_to_ebitda": 5.0},
            {"symbol": "BBB", "ev_to_ebitda": 10.0},
            {"symbol": "CCC", "ev_to_ebitda": 15.0},
        ]
    )

    real_init = SQLiteStore.__init__

    def _init(self, *args, **kwargs):
        kwargs.setdefault("db_path", db_path)
        return real_init(self, *args, **kwargs)

    monkeypatch.setattr(SQLiteStore, "__init__", _init)
    monkeypatch.setattr(app, "get_store", lambda: SQLiteStore(db_path=db_path))
    st.cache_resource.clear()

    at = AppTest.from_file("src/stonks/app.py", default_timeout=180)
    at.session_state["active_filters"] = {"symbol": {"values": ["AAA", "BBB", "CCC"]}}
    at.session_state["sort_column"] = "ev_to_ebitda"
    at.session_state["sort_ascending"] = False
    at.session_state["sort_select"] = "EV/EBITDA"
    at.session_state["sort_order"] = "Descending"
    at.run()
    assert not at.exception

    store.save_stock("BBB", {"ev_to_ebitda": 1.0})
    with store._connect() as conn:
        conn.execute("DELETE FROM stocks WHERE symbol = ?", ("AAA",))
        conn.commit()

    at.run()
    assert not at.exception
    table = next(item for item in at.dataframe if "Symbol" in item.value.columns)
    assert table.value["Symbol"].tolist() == ["CCC", "BBB"]
