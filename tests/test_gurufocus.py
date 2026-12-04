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


@pytest.fixture(autouse=True)
def _disable_request_pacing(monkeypatch) -> None:
    """Keep the suite fast; pacing itself is covered by its own test."""
    monkeypatch.setattr(gurufocus, "REQUEST_PACING_SECONDS", 0.0)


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


@pytest.mark.parametrize(
    ("meta", "expected"),
    [
        (
            (
                "What is the fair value of NVIDIA? As of 2026-12-03, the Fair Value of "
                "NVIDIA Corp (NVDA) is 234.71 USD. Is NVIDIA a good investment?"
            ),
            {"lynch_fair_value": 234.71},
        ),
        (
            (
                "What is NVIDIA&#39;s DCF valuation? The Discounted Cash Flow (DCF) "
                "value of NVIDIA Corp (NVDA) is 197.53 USD Is NVIDIA a buy or a sell?"
            ),
            {"dcf_fair_value": 197.53},
        ),
        (
            (
                "VYNN valued NVIDIA at $364.34 a share on 18 Oct 2026, against a price "
                "of $214.13. See the DCF, the cost of capital, the sensitivity table."
            ),
            {"dcf_fair_value": 364.34},
        ),
        (
            (
                "NVDA Peter Lynch Valuation. Snapshot fair value $293.71 vs $125.53 "
                "price (134.0% implied upside). Explore saved inputs and calculation steps."
            ),
            {"lynch_fair_value": 293.71},
        ),
        (
            (
                "NVDA intrinsic value is $239.58 vs a price of $217.23 (+10.3%, "
                "undervalued) using the Discounted Cash Flow (DCF) model at a 15.3% WACC. Free."
            ),
            {"dcf_fair_value": 239.58},
        ),
    ],
)
def test_parse_fallback_values_reads_public_estimate_pages(
    meta: str, expected: dict[str, float]
) -> None:
    html = f'<html><head><meta name="description" content="{meta}" /></head></html>'

    assert gurufocus.parse_fallback_values(html) == expected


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


VI_DCF_HTML = (
    '<meta name="description" content="What is NVIDIA&#39;s DCF valuation? The '
    'Discounted Cash Flow (DCF) value of NVIDIA Corp (NVDA) is 197.53 USD" />'
)
VI_LYNCH_HTML = (
    '<meta name="description" content="What is the fair value of NVIDIA? As of '
    '2026-12-03, the Fair Value of NVIDIA Corp (NVDA) is 234.71 USD" />'
)
VYNN_HTML = (
    '<meta name="description" content="VYNN valued NVIDIA at $364.34 a share on '
    '18 Oct 2026, against a price of $214.13." />'
)
QUANT_DCF_HTML = (
    '<meta name="description" content="NVDA intrinsic value is $239.58 vs a price '
    'of $217.23 (+10.3%, undervalued) using the Discounted Cash Flow (DCF) model." />'
)
QUANT_LYNCH_HTML = (
    '<meta name="description" content="NVDA Peter Lynch Valuation. Snapshot fair '
    'value $293.71 vs $125.53 price (134.0% implied upside)." />'
)


def test_fetch_values_uses_fallback_estimates_without_gating() -> None:
    challenge = "Title: Just a moment...\nEnable JavaScript and cookies to continue"

    def loader(symbols: list[str]) -> dict[str, tuple[str, str]]:
        return {"NVDA": (challenge, challenge)}

    def fallback_loader(symbol: str) -> list[str]:
        return [VI_DCF_HTML, VI_LYNCH_HTML]

    values = gurufocus.fetch_values(
        ["NVDA"], loader=loader, fallback_loader=fallback_loader
    )

    assert values["NVDA"].dcf_fair_value == pytest.approx(197.53)
    assert values["NVDA"].lynch_fair_value == pytest.approx(234.71)
    assert values["NVDA"].eps_growth_10y_pct is None


def test_fetch_values_accepts_a_single_fallback_estimate() -> None:
    challenge = "Title: Just a moment..."

    values = gurufocus.fetch_values(
        ["NVDA"],
        loader=lambda symbols: {"NVDA": (challenge, challenge)},
        fallback_loader=lambda symbol: [VI_DCF_HTML],
    )

    assert values["NVDA"].dcf_fair_value == pytest.approx(197.53)
    assert values["NVDA"].lynch_fair_value is None


def test_load_fallback_pages_reads_the_kept_public_sources(monkeypatch) -> None:
    calls: list[tuple[str, dict[str, str]]] = []

    class Response:
        text = VI_DCF_HTML

        def raise_for_status(self) -> None:
            return None

    def fake_get(url: str, *, headers: dict[str, str], timeout: float) -> Response:
        calls.append((url, headers))
        return Response()

    monkeypatch.setattr(gurufocus.httpx, "get", fake_get)

    pages = gurufocus.load_fallback_pages("NVDA")

    assert len(pages) == 2
    assert [url for url, _ in calls] == [
        template.format(symbol="NVDA") for template in gurufocus.FALLBACK_URLS
    ]
    assert all("User-Agent" in headers for _, headers in calls)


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
    assert sleeps == [2.0]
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


def test_requests_are_paced_so_pages_are_not_read_in_a_burst(monkeypatch) -> None:
    clock = [100.0]
    sleeps: list[float] = []

    def fake_monotonic() -> float:
        return clock[0]

    def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        clock[0] += seconds

    class Response:
        text = VI_DCF_HTML

        def raise_for_status(self) -> None:
            return None

    monkeypatch.setattr(gurufocus, "REQUEST_PACING_SECONDS", 1.0)
    monkeypatch.setattr(gurufocus, "monotonic", fake_monotonic)
    monkeypatch.setattr(gurufocus, "sleep", fake_sleep)
    monkeypatch.setattr(gurufocus, "_last_request_at", 0.0)
    monkeypatch.setattr(gurufocus.httpx, "get", lambda url, **kwargs: Response())

    gurufocus.load_fallback_pages("NVDA")

    # The first request goes out immediately; the second waits the interval.
    assert sleeps == [1.0]


def test_load_pages_stops_the_batch_when_the_reader_is_rate_limited(
    monkeypatch,
) -> None:
    sleeps: list[float] = []
    calls: list[str] = []
    monkeypatch.setattr(gurufocus, "sleep", sleeps.append)

    class Response:
        status_code = 429
        text = ""

        def raise_for_status(self) -> None:
            raise httpx.HTTPStatusError(
                "rate limited",
                request=httpx.Request("GET", "https://r.jina.ai/"),
                response=httpx.Response(429),
            )

    def fake_get(url: str, *, timeout: float) -> Response:
        calls.append(url)
        return Response()

    monkeypatch.setattr(gurufocus.httpx, "get", fake_get)

    pages = gurufocus.load_pages(["NVDA", "AAPL"])

    # The whole backoff budget is spent once, then the batch gives up instead
    # of sending every remaining symbol into the same 429 wall.
    assert pages == {}
    assert len(sleeps) == len(gurufocus.RATE_LIMIT_BACKOFF_SECONDS)
    assert len(calls) == len(gurufocus.RATE_LIMIT_BACKOFF_SECONDS) + 1


def test_fetch_values_falls_back_when_the_reader_returns_no_pages() -> None:
    values = gurufocus.fetch_values(
        ["NVDA"],
        loader=lambda symbols: {},
        fallback_loader=lambda symbol: [VI_DCF_HTML, VI_LYNCH_HTML],
    )

    assert values["NVDA"].dcf_fair_value == pytest.approx(197.53)
    assert values["NVDA"].lynch_fair_value == pytest.approx(234.71)


def test_fetch_values_stops_reading_fallbacks_after_a_rate_limit() -> None:
    calls: list[str] = []

    def fallback_loader(symbol: str) -> list[str]:
        calls.append(symbol)
        if symbol == "NVDA":
            return [VI_DCF_HTML, VI_LYNCH_HTML]
        raise gurufocus.RateLimitedError(symbol)

    values = gurufocus.fetch_values(
        ["NVDA", "AAPL", "MSFT"],
        loader=lambda symbols: {},
        fallback_loader=fallback_loader,
    )

    assert calls == ["NVDA", "AAPL"]
    assert values["NVDA"].lynch_fair_value == pytest.approx(234.71)
    assert values["AAPL"].lynch_fair_value is None


def test_fetch_values_does_not_read_fallbacks_for_a_missing_growth_only() -> None:
    calls: list[str] = []
    dcf_without_growth = "Intrinsic Value: DCF (Earnings Based): $238.78"

    values = gurufocus.fetch_values(
        ["NVDA"],
        loader=lambda symbols: {"NVDA": (dcf_without_growth, LYNCH_HTML)},
        fallback_loader=lambda symbol: calls.append(symbol) or [],
    )

    assert values["NVDA"].dcf_fair_value == 238.78
    assert values["NVDA"].eps_growth_10y_pct is None
    # Fallback pages never publish the growth input, so they are not fetched.
    assert calls == []


def test_fallback_values_are_tagged_with_their_accounting_basis() -> None:
    challenge = "Title: Just a moment..."

    values = gurufocus.fetch_values(
        ["NVDA"],
        loader=lambda symbols: {"NVDA": (challenge, challenge)},
        fallback_loader=lambda symbol: [VI_DCF_HTML, VI_LYNCH_HTML],
    )

    assert values["NVDA"].dcf_source == gurufocus.SOURCE_VALUEINVESTING
    assert values["NVDA"].lynch_source == gurufocus.SOURCE_VALUEINVESTING


def test_values_to_row_never_writes_a_fallback_into_the_guru_reference() -> None:
    row = {
        "symbol": "NVDA",
        "price": 150.0,
        "guru_lynch_fair_value": 158.98,
    }
    values = GuruFocusValues(
        197.53,
        234.71,
        None,
        dcf_source=gurufocus.SOURCE_VALUEINVESTING,
        lynch_source=gurufocus.SOURCE_VALUEINVESTING,
    )

    updated = gurufocus.values_to_row(row, values)

    # The displayed value is the fresh fallback estimate, labelled as such...
    assert updated["lynch_fair_value"] == 234.71
    assert updated["lynch_fair_value_source"] == "valueinvesting"
    assert updated["dcf_fair_value_source"] == "valueinvesting"
    # ...and the operating-basis reference is left untouched.
    assert updated["guru_lynch_fair_value"] == 158.98
    assert "guru_dcf_fair_value" not in updated
