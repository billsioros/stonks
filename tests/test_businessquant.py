"""Business Quant revenue estimates are independent inputs, not valuations."""

from __future__ import annotations

from typing import Any

from stonks.businessquant import (
    fetch_annual_revenue_estimates,
    parse_annual_revenue_estimates,
)


def test_parser_keeps_only_valid_forward_annual_revenue_estimates() -> None:
    payload = {
        "data": [
            {
                "dimension": "annual",
                "estimates": [
                    {"period": "2025", "data_type": "reported", "value_estimate": 100},
                    {"period": "2026", "data_type": "estimate", "value_estimate": 110},
                    {
                        "period": "2027",
                        "data_type": "estimate",
                        "value_estimate": float("nan"),
                    },
                ],
            },
            {
                "dimension": "quarter",
                "estimates": [
                    {"period": "Q1 27", "data_type": "estimate", "value_estimate": 30}
                ],
            },
        ]
    }

    assert parse_annual_revenue_estimates(payload) == [{"year": 2026, "revenue": 110.0}]


def test_fetch_does_not_make_a_request_without_api_key() -> None:
    def forbidden(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("network call without configured key")

    assert fetch_annual_revenue_estimates("AAA", api_key="", get=forbidden) == []
