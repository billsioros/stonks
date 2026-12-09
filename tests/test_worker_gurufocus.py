"""Worker integration for GuruFocus fair-value enrichment."""

from __future__ import annotations

from typing import Any

import pytest

from stonks import worker
from stonks.gurufocus import GuruFocusValues
from stonks.store import SQLiteStore


@pytest.fixture(autouse=True)
def _offline_gurufocus() -> None:
    """These tests exercise the real enrichment function with an injected fetch."""


@pytest.fixture
def screen(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        worker,
        "default_screen",
        lambda: {"filters": {"symbol": {"values": ["AAA", "BBB"]}}},
    )


def test_enrichment_records_provider_checks_without_changing_internal_values(
    tmp_path: Any, screen: None
) -> None:
    store = SQLiteStore(db_path=tmp_path / "guru-worker.db")
    store.save_stock("AAA", {"price": 100.0})
    store.save_stock("BBB", {"price": 200.0, "dcf_fair_value": 1.0})
    fetched = {"AAA": GuruFocusValues(238.78, 158.98, 55.6)}

    updated = worker.enrich_gurufocus_values(
        store, fetch=lambda symbols: fetched, max_symbols=10
    )

    assert updated == 2
    rows, _, _ = store.get_stocks()
    by_symbol = {row["symbol"]: row for row in rows}
    assert by_symbol["AAA"]["dcf_fair_value"] is None
    assert by_symbol["AAA"]["guru_dcf_fair_value"] is None
    checks = store.get_provider_checks("AAA")
    assert {check["model"] for check in checks} == {"gf_dcf", "gf_lynch"}
    assert {check["published_value"] for check in checks} == {238.78, 158.98}
    assert by_symbol["BBB"]["guru_dcf_fair_value"] is None
    assert by_symbol["BBB"]["dcf_fair_value"] == 1.0


def test_enrichment_can_target_only_the_visible_symbols(
    tmp_path: Any, screen: None
) -> None:
    store = SQLiteStore(db_path=tmp_path / "visible.db")
    for symbol in ("AAA", "BBB", "CCC"):
        store.save_stock(symbol, {"price": 100.0})
    seen: list[str] = []

    def fetch(symbols: list[str]) -> dict[str, GuruFocusValues]:
        seen.extend(symbols)
        return {"CCC": GuruFocusValues(dcf_fair_value=110.0)}

    updated = worker.enrich_gurufocus_values(store, symbols=["CCC"], fetch=fetch)

    assert seen == ["CCC"]
    assert updated == 1
    assert store.get_provider_checks("CCC")
    assert store.get_provider_checks("AAA") == []


def test_enrichment_with_no_visible_symbols_skips_the_fetch(
    tmp_path: Any, screen: None
) -> None:
    store = SQLiteStore(db_path=tmp_path / "empty-visible.db")
    store.save_stock("AAA", {"price": 100.0})

    def boom(symbols: list[str]) -> dict[str, GuruFocusValues]:
        raise AssertionError("no fetch expected")

    assert worker.enrich_gurufocus_values(store, symbols=[], fetch=boom) == 0


def test_enrichment_survives_a_failed_fetch(tmp_path: Any, screen: None) -> None:
    store = SQLiteStore(db_path=tmp_path / "guru-worker-fail.db")
    store.save_stock("AAA", {"price": 100.0, "dcf_fair_value": 42.0})

    def boom(symbols: list[str]) -> dict[str, GuruFocusValues]:
        raise RuntimeError("browser unavailable")

    assert worker.enrich_gurufocus_values(store, fetch=boom, max_symbols=10) == 0
    rows, _, _ = store.get_stocks()
    assert rows[0]["dcf_fair_value"] == 42.0


def test_provider_refresh_failure_preserves_dated_check(
    tmp_path: Any, screen: None
) -> None:
    store = SQLiteStore(db_path=tmp_path / "dated.db")
    store.save_stock("AAA", {"price": 100.0})
    store.save_valuation_provider_check(
        "AAA",
        "gurufocus",
        "gf_dcf",
        110.0,
        observed_at=500,
        internal_value=100.0,
        status="aligned",
    )

    def boom(symbols: list[str]) -> dict[str, GuruFocusValues]:
        raise RuntimeError("provider unavailable")

    assert worker.enrich_gurufocus_values(store, fetch=boom, max_symbols=10) == 0
    checks = store.get_provider_checks("AAA", now=501)
    assert checks[0]["observed_at"] == 500
    assert checks[0]["published_value"] == 110.0


def test_usd_published_value_is_not_compared_with_non_usd_internal_estimate(
    tmp_path: Any, screen: None
) -> None:
    store = SQLiteStore(db_path=tmp_path / "currency.db")
    store.save_stock("AAA", {"price": 100.0, "currency": "EUR"})
    store.save_internal_estimate(
        "AAA",
        "gf_dcf",
        100.0,
        model_version="1",
        currency="EUR",
        input_snapshot={"eps": 1.0},
        input_date="2026-12-04",
    )

    worker.enrich_gurufocus_values(
        store,
        fetch=lambda symbols: {"AAA": GuruFocusValues(dcf_fair_value=120.0)},
        max_symbols=10,
    )

    check = store.get_provider_checks("AAA")[0]
    assert check["status"] == "not comparable"
    assert check["variance_pct"] is None
