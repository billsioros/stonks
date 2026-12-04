"""Store coverage for the hidden GuruFocus reference values."""

from pathlib import Path

import pytest

from stonks.store import GURU_REFERENCE_COLUMNS, SQLiteStore


def test_schema_has_gurufocus_reference_columns(tmp_path: Path) -> None:
    store = SQLiteStore(db_path=tmp_path / "test_migration.db")

    with store._connect() as conn:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(stocks)")}

    assert set(GURU_REFERENCE_COLUMNS) <= cols


def test_gurufocus_reference_values_round_trip(tmp_path: Path) -> None:
    store = SQLiteStore(db_path=tmp_path / "guru.db")
    store.save_stock(
        "NVDA",
        {
            "dcf_fair_value": 238.78,
            "guru_dcf_fair_value": 238.78,
            "lynch_fair_value": 158.98,
            "guru_lynch_fair_value": 158.98,
        },
    )

    rows, _, _ = store.get_stocks(filters={"symbol": {"values": ["NVDA"]}})

    assert rows[0]["guru_dcf_fair_value"] == 238.78
    assert rows[0]["guru_lynch_fair_value"] == 158.98


def test_internal_estimates_and_provider_checks_have_separate_storage(
    tmp_path: Path,
) -> None:
    store = SQLiteStore(db_path=tmp_path / "separate.db")
    store.save_internal_estimate(
        "NVDA",
        "gf_lynch",
        120.0,
        model_version="1",
        currency="USD",
        input_snapshot={"eps": 4.0, "growth": 30.0},
        input_date="2026-12-04",
        calculated_at=1000,
    )
    store.save_valuation_provider_check(
        "NVDA",
        "gurufocus",
        "gf_lynch",
        135.0,
        observed_at=1001,
        internal_value=120.0,
        status="divergent",
    )

    assert store.get_internal_estimates("NVDA")[0]["value"] == 120.0
    assert store.get_provider_checks("NVDA")[0]["published_value"] == 135.0
    assert (
        store.get_internal_estimates("NVDA")[0]["value"]
        != store.get_provider_checks("NVDA")[0]["published_value"]
    )


def test_provider_check_becomes_stale_after_seven_days(tmp_path: Path) -> None:
    store = SQLiteStore(db_path=tmp_path / "stale.db")
    store.save_valuation_provider_check(
        "NVDA",
        "gurufocus",
        "gf_dcf",
        130.0,
        observed_at=100,
        internal_value=120.0,
        status="divergent",
    )

    assert (
        store.get_provider_checks("NVDA", now=100 + 7 * 86400 + 1)[0]["status"]
        == "stale"
    )


def test_legacy_guru_columns_are_not_migrated_as_verified_values(
    tmp_path: Path,
) -> None:
    path = tmp_path / "legacy.db"
    store = SQLiteStore(db_path=path)
    store.save_stock("NVDA", {"guru_dcf_fair_value": 100, "dcf_fair_value": 100})

    migrated = SQLiteStore(db_path=path)
    row = migrated.get_stocks()[0][0]

    assert row["guru_dcf_fair_value"] is None
    assert migrated.get_provider_checks("NVDA") == []


def test_screener_range_uses_only_internal_estimates_and_can_sort_lowest_first(
    tmp_path: Path,
) -> None:
    store = SQLiteStore(db_path=tmp_path / "range.db")
    store.save_stock("AAA", {"price": 50.0})
    store.save_internal_estimate(
        "AAA",
        "gf_dcf",
        80.0,
        model_version="1",
        currency="USD",
        input_snapshot={"eps": 2.0},
        input_date="2026-12-04",
    )
    store.save_internal_estimate(
        "AAA",
        "vi_growth_exit_5y",
        60.0,
        model_version="1",
        currency="USD",
        input_snapshot={"forecast_years": 5},
        input_date="2026-12-04",
    )
    store.save_valuation_provider_check(
        "AAA",
        "gurufocus",
        "gf_dcf",
        500.0,
        observed_at=100,
        internal_value=80.0,
        status="divergent",
    )

    row = store.get_stocks(sort_column="dcf_fair_value_low")[0][0]
    assert row["dcf_fair_value_low"] == 60.0
    assert row["dcf_fair_value_high"] == 80.0
    assert row["dcf_model_count"] == 2
    assert row["dcf_upside_low_pct"] == pytest.approx(20.0)


def test_provider_call_budget_is_enforced_across_store_instances(
    tmp_path: Path,
) -> None:
    path = tmp_path / "budget.db"
    first = SQLiteStore(db_path=path)
    second = SQLiteStore(db_path=path)

    assert first.claim_provider_call("businessquant", limit=1, call_date="2026-12-04")
    assert not second.claim_provider_call(
        "businessquant", limit=1, call_date="2026-12-04"
    )
    assert second.claim_provider_call("businessquant", limit=1, call_date="2026-12-05")


def test_stale_internal_estimates_are_not_returned_as_current_range(
    tmp_path: Path,
) -> None:
    store = SQLiteStore(db_path=tmp_path / "stale-internal.db")
    store.save_stock("AAA", {"price": 50.0})
    store.save_internal_estimate(
        "AAA",
        "gf_dcf",
        100.0,
        model_version="1",
        currency="USD",
        input_snapshot={"eps": 2.0},
        input_date="2020-01-01",
        calculated_at=1,
    )

    row = store.get_stocks()[0][0]
    assert row["dcf_model_count"] == 0
    assert row["dcf_fair_value_low"] is None


def test_buy_opportunities_use_lower_internal_range_bounds(tmp_path: Path) -> None:
    store = SQLiteStore(db_path=tmp_path / "buy-range.db")
    store.save_stock(
        "AAA",
        {
            "price": 100.0,
            "week_52_low": 96.0,
            "dcf_fair_value": 1000.0,
            "lynch_fair_value": 1000.0,
            "dcf_upside_pct": 900.0,
            "lynch_upside_pct": 900.0,
        },
    )
    store.save_internal_estimate(
        "AAA",
        "gf_dcf",
        90.0,
        model_version="1",
        currency="USD",
        input_snapshot={"eps": 1.0},
        input_date="2026-12-04",
    )
    store.save_internal_estimate(
        "AAA",
        "vi_lynch",
        80.0,
        model_version="1",
        currency="USD",
        input_snapshot={"growth": 10.0},
        input_date="2026-12-04",
    )

    row = store.get_buy_opportunities()[0]
    assert row["dcf_fair_value"] == 90.0
    assert row["lynch_fair_value"] == 80.0
    assert row["dcf_upside_pct"] == pytest.approx(-10.0)
