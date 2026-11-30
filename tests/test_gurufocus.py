"""Tests for reading reference valuations from GuruFocus term pages."""

from __future__ import annotations

import httpx
import pytest

from stonks import gurufocus
from stonks.gurufocus import GuruFocusValues

DCF_HTML = """
<html><head>
<meta property="og:title" content="NVIDIA Intrinsic Value: DCF (Earnings Based): $238.78" />
</head><body>
<p>1. Discount Rate: d = 11%</p>
<p>2. Growth Rate in the growth stage: g1 = 20%</p>
<p>NVIDIA's average EPS without NRI Growth Rate in the past
10 years was 55.60%, which is no less than 20%. GuruFocus defaults =&gt; Growth Rate: 20%</p>
<p>EPS without NRI = $7.641.</p>
<p>7.641 * 31.2501 = 238.78</p>
</body></html>
"""

LYNCH_HTML = """
<html><head>
<meta property="og:title" content="NVIDIA Peter Lynch Fair Value: $158.98 | Possible Value Trap" />
</head><body>
<p>NVDA (NVIDIA) Peter Lynch Fair Value is $158.98 (Nov. 29, 2026).</p>
<p>What does a Peter Lynch Fair Value of $158.98 mean?</p>
</body></html>
"""


def test_parse_values_reads_both_fair_values_and_ten_year_growth() -> None:
    values = gurufocus.parse_values(DCF_HTML, LYNCH_HTML)

    assert values == GuruFocusValues(
        dcf_fair_value=238.78, lynch_fair_value=158.98, eps_growth_10y_pct=55.6
    )


def test_parse_values_accepts_comma_separated_fair_values() -> None:
    dcf = DCF_HTML.replace("$238.78", "$1,238.78")
    lynch = LYNCH_HTML.replace("$158.98", "$1,158.98")

    values = gurufocus.parse_values(dcf, lynch)

    assert values.dcf_fair_value == 1238.78
    assert values.lynch_fair_value == 1158.98


def test_parse_values_ignores_truncated_reader_title() -> None:
    dcf = """
    Title: MICRON TECHNOLOGY Intrinsic Value: DCF (Earnings Based): $85
    What does a Intrinsic Value: DCF (Earnings Based) of $857.35 mean?
    """
    lynch = """
    Title: MICRON TECHNOLOGY Peter Lynch Fair Value: $1,857.25
    What does a Peter Lynch Fair Value of $1,857.25 mean?
    """

    values = gurufocus.parse_values(dcf, lynch)

    assert values.dcf_fair_value == 857.35
    assert values.lynch_fair_value == 1857.25


def test_parse_values_accepts_negative_growth() -> None:
    dcf = DCF_HTML.replace("55.60%", "-12.50%")

    values = gurufocus.parse_values(dcf, LYNCH_HTML)

    assert values.eps_growth_10y_pct == -12.5


def test_parse_values_never_turns_a_bot_challenge_into_zero() -> None:
    values = gurufocus.parse_values("<html>Access denied</html>", "")

    assert values == GuruFocusValues(None, None, None)


def test_values_to_row_copies_reference_values_and_recomputes_upsides() -> None:
    row = {"symbol": "NVDA", "price": 150.0, "eps_growth_10y_pct": None}
    values = GuruFocusValues(238.78, 158.98, 55.6)

    updated = gurufocus.values_to_row(row, values)

    assert updated["dcf_fair_value"] == 238.78
    assert updated["guru_dcf_fair_value"] == 238.78
    assert updated["dcf_upside_pct"] == pytest.approx(59.18666666666667)
    assert updated["lynch_fair_value"] == 158.98
    assert updated["guru_lynch_fair_value"] == 158.98
    assert updated["lynch_upside_pct"] == pytest.approx(5.986666666666675)
    assert updated["eps_growth_10y_pct"] == 55.6
    # The source row stays untouched so callers can still use the provider data.
    assert row == {"symbol": "NVDA", "price": 150.0, "eps_growth_10y_pct": None}


def test_values_to_row_ignores_missing_references() -> None:
    row = {"symbol": "NVDA", "price": 150.0, "dcf_fair_value": 99.0}
    updated = gurufocus.values_to_row(row, GuruFocusValues(None, None, None))

    assert updated == row


def test_fetch_values_uses_the_supplied_page_loader() -> None:
    seen: list[list[str]] = []

    def loader(symbols: list[str]) -> dict[str, tuple[str, str]]:
        seen.append(symbols)
        return {"NVDA": (DCF_HTML, LYNCH_HTML)}

    values = gurufocus.fetch_values(["NVDA"], loader=loader)

    assert seen == [["NVDA"]]
    assert values["NVDA"] == GuruFocusValues(238.78, 158.98, 55.6)


def test_load_pages_retries_a_rate_limited_page(monkeypatch) -> None:
    sleeps: list[float] = []
    calls: list[str] = []
    monkeypatch.setattr(gurufocus, "sleep", sleeps.append)

    class Response:
        def __init__(self, status_code: int, text: str) -> None:
            self.status_code = status_code
            self.text = text

        def raise_for_status(self) -> None:
            if self.status_code != 200:
                raise httpx.HTTPStatusError(
                    "rate limited",
                    request=httpx.Request("GET", "https://r.jina.ai/"),
                    response=httpx.Response(self.status_code),
                )

    def fake_get(url: str, *, timeout: float) -> Response:
        calls.append(url)
        if len(calls) == 1:
            return Response(429, "")
        return Response(200, DCF_HTML if "intrinsic-value" in url else LYNCH_HTML)

    monkeypatch.setattr(gurufocus.httpx, "get", fake_get)

    pages = gurufocus.load_pages(["NVDA"])

    assert pages == {"NVDA": (DCF_HTML, LYNCH_HTML)}
    assert sleeps == [1.0]
    assert len(calls) == 3


def test_load_pages_reads_both_gurufocus_pages_through_the_reader(monkeypatch) -> None:
    calls: list[tuple[str, float]] = []

    class Response:
        status_code = 200

        def __init__(self, text: str) -> None:
            self.text = text

        def raise_for_status(self) -> None:
            return None

    def fake_get(url: str, *, timeout: float) -> Response:
        calls.append((url, timeout))
        return Response(DCF_HTML if "intrinsic-value" in url else LYNCH_HTML)

    monkeypatch.setattr(gurufocus.httpx, "get", fake_get)

    pages = gurufocus.load_pages(["NVDA"])

    assert calls == [
        (
            (
                "https://r.jina.ai/https://www.gurufocus.com/term/"
                "intrinsic-value-dcf-earnings-based/NVDA?ref=stonks"
            ),
            30.0,
        ),
        (
            (
                "https://r.jina.ai/https://www.gurufocus.com/term/"
                "peter-lynch-fair-value/NVDA?ref=stonks"
            ),
            30.0,
        ),
    ]
    assert pages == {"NVDA": (DCF_HTML, LYNCH_HTML)}


def test_load_pages_retries_a_rendered_challenge_page(monkeypatch) -> None:
    calls: list[str] = []
    challenge = "Title: Just a moment...\nEnable JavaScript and cookies to continue"

    class Response:
        status_code = 200

        def __init__(self, text: str) -> None:
            self.text = text

        def raise_for_status(self) -> None:
            return None

    def fake_get(url: str, *, timeout: float) -> Response:
        calls.append(url)
        if "retry=1" not in url:
            return Response(challenge)
        return Response(DCF_HTML if "intrinsic-value" in url else LYNCH_HTML)

    monkeypatch.setattr(gurufocus.httpx, "get", fake_get)

    pages = gurufocus.load_pages(["NVDA"])

    assert pages == {"NVDA": (DCF_HTML, LYNCH_HTML)}
    assert calls == [
        (
            "https://r.jina.ai/https://www.gurufocus.com/term/"
            "intrinsic-value-dcf-earnings-based/NVDA?ref=stonks"
        ),
        (
            "https://r.jina.ai/https://www.gurufocus.com/term/"
            "intrinsic-value-dcf-earnings-based/NVDA?ref=stonks&retry=1"
        ),
        (
            "https://r.jina.ai/https://www.gurufocus.com/term/"
            "peter-lynch-fair-value/NVDA?ref=stonks"
        ),
        (
            "https://r.jina.ai/https://www.gurufocus.com/term/"
            "peter-lynch-fair-value/NVDA?ref=stonks&retry=1"
        ),
    ]
