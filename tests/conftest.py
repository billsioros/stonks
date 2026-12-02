"""Shared test setup."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _offline_gurufocus(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep worker tests offline unless a test opts into GuruFocus enrichment."""
    monkeypatch.setattr(
        "stonks.worker.enrich_gurufocus_values",
        lambda store, **kwargs: 1,
        raising=False,
    )
