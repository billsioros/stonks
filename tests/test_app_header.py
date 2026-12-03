"""AppTest coverage for the masthead's evidence-backed status badges."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from stonks import app, config, sanity
from stonks.store import SQLiteStore

STALE_SECONDS = config.SYNC_ACTIVE_WINDOW_MINUTES * 60 + 1
FRESH_SECONDS = config.SYNC_ACTIVE_WINDOW_MINUTES * 60 - 1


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


def _report(results: list[dict[str, Any]], checked_at: float) -> dict[str, Any]:
    return {"checked_at": checked_at, "results": results}


def _sync(status: str | None, success_age: float | None) -> dict[str, Any]:
    now = time.time()
    info: dict[str, Any] = {}
    if status is not None:
        info["last_sync_status"] = status
        info["last_run"] = now
    if success_age is not None:
        info["last_successful_sync_at"] = now - success_age
    return info


def test_live_sync_state_is_green_only_for_a_recent_success() -> None:
    badge = app.live_sync_state(_sync("success", FRESH_SECONDS))
    assert badge.level == "ok"
    assert badge.label == "Live Sync"
    assert f"{int(FRESH_SECONDS // 60)}m" in badge.detail


def test_live_sync_state_is_red_when_success_is_stale() -> None:
    badge = app.live_sync_state(_sync("success", STALE_SECONDS))
    assert badge.level == "fail"
    assert f"{int(STALE_SECONDS // 60)}m" in badge.detail


def test_failed_last_attempt_overrides_a_recent_success() -> None:
    badge = app.live_sync_state(_sync("failed", FRESH_SECONDS))
    assert badge.level == "fail"
    assert "failed" in badge.detail.lower()


def test_no_sync_is_unknown() -> None:
    badge = app.live_sync_state({})
    assert badge.level == "unknown"
    assert badge.label == "Live Sync"


def test_failed_badge_tells_you_when_the_next_attempt_is() -> None:
    now = time.time()
    info = _sync("failed", FRESH_SECONDS)
    info["next_sync_at"] = now + 90

    badge = app.live_sync_state(info, now=now)

    assert badge.level == "fail"
    assert "Next attempt in 1m" in badge.detail


def test_failed_badge_describes_a_sub_minute_wait() -> None:
    now = time.time()
    info = _sync("failed", FRESH_SECONDS)
    info["next_sync_at"] = now + 45

    badge = app.live_sync_state(info, now=now)

    assert "Next attempt in <1m" in badge.detail


def test_badge_clamps_a_stale_future_attempt_to_the_interval() -> None:
    now = time.time()
    info = _sync("failed", FRESH_SECONDS)
    info["next_sync_at"] = now + 3600

    badge = app.live_sync_state(info, now=now)

    assert "Next attempt in 15m" in badge.detail


def test_healthy_badge_tells_you_when_the_next_sync_is() -> None:
    now = time.time()
    info = _sync("success", 10)
    info["next_sync_at"] = now + 120

    badge = app.live_sync_state(info, now=now)

    assert "Next attempt in 2m" in badge.detail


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
    assert "Fair Values (GuruFocus, ValueInvesting, VYNN, QuantaVal)" in html
    assert "HedgeFollow" in html


def test_masthead_shows_both_badges_and_no_hardcoded_sync_claim(
    tmp_path: Path, monkeypatch
) -> None:
    at = _app(tmp_path, monkeypatch)
    assert not at.exception
    html = " ".join(str(md.value) for md in at.markdown)
    assert 'class="sk-badge sk-badge-unknown"' in html
    assert "Live Sync" in html
    assert "Fair Values" in html
    assert "Checks pending" in html
    assert "Live Sync Active" not in html


def test_masthead_shows_the_recorded_next_attempt(tmp_path: Path, monkeypatch) -> None:
    store = SQLiteStore(db_path=tmp_path / "stonks.db")
    store.save_metadata("last_sync_status", "failed")
    store.save_metadata("next_sync_at", str(time.time() + 90))

    at = _app(tmp_path, monkeypatch)

    assert not at.exception
    html = " ".join(str(md.value) for md in at.markdown)
    assert "Next attempt in 1m" in html


def test_masthead_badges_reflect_a_seeded_report(tmp_path: Path, monkeypatch) -> None:
    at = _app(tmp_path, monkeypatch)
    store = SQLiteStore(db_path=tmp_path / "stonks.db")
    store.save_metadata(
        sanity.REPORT_KEY,
        sanity.json.dumps(
            _report(
                [{"platform": "StockAnalysis", "ok": False, "detail": "field renamed"}],
                time.time(),
            )
        ),
    )
    st.cache_resource.clear()
    at.run()
    assert not at.exception
    html = " ".join(str(md.value) for md in at.markdown)
    assert 'class="sk-badge sk-badge-fail"' in html
    assert "StockAnalysis" in html
