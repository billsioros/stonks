"""Business Quant analyst estimates used only as independent model inputs.

Free-plan estimates are retained for internal analysis and are never exposed as
provider fair values or redistributed through an API.
"""

from __future__ import annotations

import math
import os
from typing import Any

import httpx

ESTIMATES_URL = "https://data.businessquant.com/estimates"
REQUEST_TIMEOUT_SECONDS = 20.0


def parse_annual_revenue_estimates(payload: object) -> list[dict[str, Any]]:
    """Return ordered forward annual revenue consensus rows from an API body."""
    if not isinstance(payload, dict):
        return []
    data = payload.get("data")
    if not isinstance(data, list):
        return []
    annual: list[dict[str, Any]] = []
    for section in data:
        if not isinstance(section, dict) or section.get("dimension") != "annual":
            continue
        estimates = section.get("estimates")
        if not isinstance(estimates, list):
            continue
        for item in estimates:
            if not isinstance(item, dict) or item.get("data_type") != "estimate":
                continue
            period = item.get("period")
            value = item.get("value_estimate")
            if not isinstance(period, str) or not period.isdigit():
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                continue
            if not math.isfinite(float(value)) or value <= 0:
                continue
            annual.append({"year": int(period), "revenue": float(value)})
    return sorted(annual, key=lambda row: row["year"])


def fetch_annual_revenue_estimates(
    symbol: str,
    *,
    api_key: str | None = None,
    get: Any = httpx.get,
) -> list[dict[str, Any]]:
    """Fetch one annual revenue estimate series, or return empty without a key."""
    key = api_key if api_key is not None else os.getenv("BUSINESSQUANT_API_KEY")
    if not key:
        return []
    response = get(
        ESTIMATES_URL,
        params={"ticker": symbol, "mode": "revenue", "api_key": key},
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    response.raise_for_status()
    return parse_annual_revenue_estimates(response.json())
