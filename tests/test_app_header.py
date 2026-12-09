"""AppTest coverage for the masthead's evidence-backed status badges."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from stonks import app, worker
from stonks.store import SQLiteStore


def _app(tmp_path: Path, monkeypatch) -> AppTest:
    db_path = tmp_path / "stonks.db"
    real_init = SQLiteStore.__init__

    def _init(self, *args, **kwargs):
        kwargs.setdefault("db_path", db_path)
        return real_init(self, *args, **kwargs)

    monkeypatch.setattr(SQLiteStore, "__init__", _init)
    monkeypatch.setattr(app, "get_store", lambda: SQLiteStore(db_path=db_path))
    st.cache_resource.clear()
    at = AppTest.from_file("src/stonks/app.py", default_timeout=180)
    at.run()
    return at


@pytest.fixture(autouse=True)
def _clear_resource_cache_after_each_test() -> None:
    """Prevent a temp-DB AppTest from leaking its cached store into later tests."""
    yield
    st.cache_resource.clear()


def test_provider_state_uses_gurufocus_key_is_ok_after_a_recent_refresh() -> None:
    now = time.time()
    info = {
        "last_gurufocus_success_at": now - 3600,
        "last_gurufocus_error": "",
    }

    badge = app.provider_state(info, label="Fair Values", key="gurufocus", now=now)

    assert badge.level == "ok"
    assert badge.label == "Fair Values"
    assert "1h 0m ago" in badge.detail


def test_provider_state_reports_a_failure_with_the_last_good_age_using_gurufocus() -> (
    None
):
    now = time.time()
    info = {
        "last_gurufocus_success_at": now - 7200,
        "last_gurufocus_error": "No agreeing public estimate",
    }

    badge = app.provider_state(info, label="Fair Values", key="gurufocus", now=now)

    assert badge.level == "fail"
    assert "2h 0m ago" in badge.detail
    assert "No agreeing public estimate" in badge.detail


def test_provider_state_without_a_refresh_is_unknown_using_gurufocus() -> None:
    badge = app.provider_state({}, label="Fair Values", key="gurufocus")

    assert badge.level == "unknown"
    assert badge.label == "Fair Values"
    assert "No Fair Values refresh recorded" in badge.detail


def test_provider_state_is_ok_after_a_recent_refresh() -> None:
    now = time.time()
    info = {
        "last_stockanalysis_success_at": now - 600,
        "last_stockanalysis_error": "",
    }

    badge = app.provider_state(
        info, label="StockAnalysis", key="stockanalysis", now=now
    )

    assert badge.level == "ok"
    assert badge.label == "StockAnalysis"
    assert "10m ago" in badge.detail


def test_provider_state_reports_a_failure_with_the_last_good_age() -> None:
    now = time.time()
    info = {
        "last_hedgefollow_success_at": now - 7200,
        "last_hedgefollow_error": "largest-buys fetch failed",
    }

    badge = app.provider_state(info, label="HedgeFollow", key="hedgefollow", now=now)

    assert badge.level == "fail"
    assert "2h 0m ago" in badge.detail
    assert "largest-buys fetch failed" in badge.detail


def test_provider_state_without_a_refresh_is_unknown() -> None:
    badge = app.provider_state({}, label="HedgeFollow", key="hedgefollow")

    assert badge.level == "unknown"
    assert badge.label == "HedgeFollow"
    assert "No HedgeFollow refresh recorded" in badge.detail


def test_masthead_shows_one_badge_per_provider(tmp_path: Path, monkeypatch) -> None:
    store = SQLiteStore(db_path=tmp_path / "stonks.db")
    now = time.time()
    for key in ("stockanalysis", "gurufocus", "hedgefollow"):
        store.save_metadata(f"last_{key}_success_at", str(now))
        store.save_metadata(f"last_{key}_error", "")

    at = _app(tmp_path, monkeypatch)

    assert not at.exception
    html = " ".join(str(md.value) for md in at.markdown)
    assert "StockAnalysis" in html
    assert "Fair Values" in html
    assert "HedgeFollow" in html


def test_masthead_shows_only_the_provider_badges(tmp_path: Path, monkeypatch) -> None:
    at = _app(tmp_path, monkeypatch)
    assert not at.exception
    html = " ".join(str(md.value) for md in at.markdown)
    assert 'class="sk-badge sk-badge-unknown"' in html
    assert "StockAnalysis" in html
    assert "Fair Values" in html
    assert "HedgeFollow" in html
    # The superseded aggregate badges are gone; each provider is listed instead.
    assert "Live Sync" not in html
    assert "Checks pending" not in html


def test_masthead_offers_a_sync_button_per_provider(
    tmp_path: Path, monkeypatch
) -> None:
    at = _app(tmp_path, monkeypatch)
    assert not at.exception
    assert {"sync_stockanalysis", "sync_gurufocus", "sync_hedgefollow"} <= {
        button.key for button in at.button
    }


def test_fair_values_sync_button_refetches_and_turns_the_badge_green(
    tmp_path: Path, monkeypatch
) -> None:
    at = _app(tmp_path, monkeypatch)
    captured: dict[str, object] = {}

    def _refresh(store, **kwargs):
        captured.update(kwargs)
        store.save_metadata("last_gurufocus_success_at", str(time.time()))
        store.save_metadata("last_gurufocus_error", "")
        return 1

    monkeypatch.setattr(worker, "enrich_gurufocus_values", _refresh)

    at.button(key="sync_gurufocus").click().run()

    assert not at.exception
    # The manual refresh is always scoped to the symbols currently on screen.
    assert "symbols" in captured
    html = " ".join(str(md.value) for md in at.markdown)
    assert 'class="sk-badge sk-badge-ok"' in html


def test_visible_symbols_follow_the_current_screener_page(
    tmp_path: Path, monkeypatch
) -> None:
    store = SQLiteStore(db_path=tmp_path / "visible.db")
    for symbol in ("AAA", "BBB"):
        store.save_stock(symbol, {"price": 100.0})
    monkeypatch.setattr(
        app.st,
        "session_state",
        {
            "page": "screener",
            "active_filters": {},
            "search_query": "",
            "current_page": 1,
            "page_size": 25,
        },
    )

    assert app._visible_symbols(store) == ["AAA", "BBB"]


def test_visible_symbols_follow_the_open_detail_page(
    tmp_path: Path, monkeypatch
) -> None:
    store = SQLiteStore(db_path=tmp_path / "visible-detail.db")
    monkeypatch.setattr(
        app.st,
        "session_state",
        {"page": "detail", "detail_symbol": "ZZZ"},
    )

    assert app._visible_symbols(store) == ["ZZZ"]


def test_masthead_badges_reflect_a_provider_failure(
    tmp_path: Path, monkeypatch
) -> None:
    at = _app(tmp_path, monkeypatch)
    store = SQLiteStore(db_path=tmp_path / "stonks.db")
    store.save_metadata("last_stockanalysis_error", "field renamed")
    st.cache_resource.clear()
    at.run()
    assert not at.exception
    html = " ".join(str(md.value) for md in at.markdown)
    assert 'class="sk-badge sk-badge-fail"' in html
    assert "StockAnalysis" in html
