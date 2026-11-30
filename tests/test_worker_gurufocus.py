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


def test_enrichment_updates_default_screen_rows(tmp_path: Any, screen: None) -> None:
    store = SQLiteStore(db_path=tmp_path / "guru-worker.db")
    store.save_stock("AAA", {"price": 100.0})
    store.save_stock("BBB", {"price": 200.0, "dcf_fair_value": 1.0})
    fetched = {"AAA": GuruFocusValues(238.78, 158.98, 55.6)}

    updated = worker.enrich_gurufocus_values(
        store, fetch=lambda symbols: fetched, max_symbols=10
    )

    assert updated == 1
    rows, _, _ = store.get_stocks()
    by_symbol = {row["symbol"]: row for row in rows}
    assert by_symbol["AAA"]["dcf_fair_value"] == 238.78
    assert by_symbol["AAA"]["guru_dcf_fair_value"] == 238.78
    assert by_symbol["AAA"]["lynch_fair_value"] == 158.98
    assert by_symbol["AAA"]["guru_lynch_fair_value"] == 158.98
    assert by_symbol["AAA"]["eps_growth_10y_pct"] == 55.6
    assert by_symbol["AAA"]["dcf_upside_pct"] == pytest.approx(138.78)
    assert by_symbol["BBB"]["guru_dcf_fair_value"] is None
    assert by_symbol["BBB"]["dcf_fair_value"] == 1.0


def test_enrichment_survives_a_failed_fetch(tmp_path: Any, screen: None) -> None:
    store = SQLiteStore(db_path=tmp_path / "guru-worker-fail.db")
    store.save_stock("AAA", {"price": 100.0, "dcf_fair_value": 42.0})

    def boom(symbols: list[str]) -> dict[str, GuruFocusValues]:
        raise RuntimeError("browser unavailable")

    assert worker.enrich_gurufocus_values(store, fetch=boom, max_symbols=10) == 0
    rows, _, _ = store.get_stocks()
    assert rows[0]["dcf_fair_value"] == 42.0
