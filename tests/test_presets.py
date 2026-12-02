"""Tests for the presets module."""

from stonks.presets import POPULAR_SCREENS


def test_presets_structure():
    assert isinstance(POPULAR_SCREENS, list)
    assert len(POPULAR_SCREENS) > 0
    for screen in POPULAR_SCREENS:
        assert "name" in screen
        assert "description" in screen
        assert "filters" in screen
        assert "view_preset" in screen
        assert "sort_column" in screen
        assert "sort_ascending" in screen


def test_all_preset_filter_columns_are_supported():
    from stonks.config import NUMERIC_FILTER_COLUMNS
    from stonks.stockanalysis import SUPPORTED_COLUMNS

    supported = (
        SUPPORTED_COLUMNS
        | {"exchange", "currency", "type", "mic"}
        | set(NUMERIC_FILTER_COLUMNS)
    )
    for preset in POPULAR_SCREENS:
        assert set(preset["filters"]) <= supported


def test_long_horizon_quality_insider_filter_honors_not_zero():
    """The long-horizon screen's 'Shares Insiders Not Zero' filter must accept tiny
    nonzero fractions (e.g. DRD's 0.00069) while still excluding exact zero."""
    quality = next(s for s in POPULAR_SCREENS if "Long-Horizon Quality" in s["name"])
    threshold = quality["filters"]["shares_insiders_pct"]["min"]
    assert 0 < threshold < 0.00069


def test_short_horizon_quality_screen_sits_below_long_horizon():
    """The short-history variant is offered right after the original screen."""
    names = [screen["name"] for screen in POPULAR_SCREENS]
    long_horizon = next(
        i for i, name in enumerate(names) if "Long-Horizon Quality" in name
    )
    short_horizon = next(
        i for i, name in enumerate(names) if "Short-Horizon Quality" in name
    )
    assert short_horizon == long_horizon + 1


def test_short_horizon_quality_screen_uses_the_long_horizon_view():
    """Both quality screens share the same default view."""
    long_horizon = next(
        s for s in POPULAR_SCREENS if "Long-Horizon Quality" in s["name"]
    )
    short_horizon = next(
        s for s in POPULAR_SCREENS if "Short-Horizon Quality" in s["name"]
    )
    assert short_horizon["view_preset"] == long_horizon["view_preset"]


def test_short_horizon_quality_screen_avoids_long_history_metrics():
    """Younger listings lack 5Y/10Y/15Y history, so the variant must not filter on it."""
    short_horizon = next(
        screen
        for screen in POPULAR_SCREENS
        if "Short-Horizon Quality" in screen["name"]
    )
    long_history = ("_5y", "_10y", "_15y")
    assert not [
        column
        for column in short_horizon["filters"]
        if any(marker in column for marker in long_history)
    ]
