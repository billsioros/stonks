"""Store coverage for the hidden GuruFocus reference values."""

from pathlib import Path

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
