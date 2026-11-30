"""Read reference fair values from GuruFocus term pages.

The screener provider omits 10-year EPS growth for every symbol, so local DCF
fair values cannot be computed. GuruFocus publishes both fair-value estimates
and the growth input on its per-symbol term pages. Those pages serve a
Cloudflare challenge to datacenter browsers, so a rendered-page reader proxy
loads them and the small parsers here extract the published numbers.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from time import sleep
from typing import Any

import httpx

from stonks.valuation import upside_pct

DCF_URL = "https://www.gurufocus.com/term/intrinsic-value-dcf-earnings-based/{symbol}"
LYNCH_URL = "https://www.gurufocus.com/term/peter-lynch-fair-value/{symbol}"
# GuruFocus serves a Cloudflare challenge to datacenter browsers. The public
# reader proxy returns the rendered term pages, which are plain public pages.
READER_PREFIX = "https://r.jina.ai/"
# A fixed query keeps the reader from serving a cached Cloudflare challenge.
READER_QUERY = "?ref=stonks"
READER_RETRY_QUERY = "&retry=1"
REQUEST_TIMEOUT_SECONDS = 30.0
RATE_LIMIT_BACKOFF_SECONDS = (1.0, 2.0, 4.0, 8.0)

_NUMBER = r"(-?[\d,]+(?:\.\d+)?)"
_DCF_VALUE = re.compile(
    rf"Intrinsic Value: DCF \(Earnings Based\)(?:\s+of|\s*:)\s*\${_NUMBER}",
    re.IGNORECASE,
)
_LYNCH_VALUE = re.compile(
    rf"Peter Lynch Fair Value(?:\s+is|\s+of|\s*:)\s+\${_NUMBER}", re.IGNORECASE
)
_GROWTH = re.compile(
    r"average EPS without NRI Growth Rate in the past\s+10 years was\s+"
    r"(-?[\d.]+)%",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class GuruFocusValues:
    """Published figures for one symbol; None means the page did not provide it."""

    dcf_fair_value: float | None = None
    lynch_fair_value: float | None = None
    eps_growth_10y_pct: float | None = None


def _number(pattern: re.Pattern[str], html: str) -> float | None:
    # The reader truncates its `Title:` line, which can cut a value in half
    # (e.g. `$857.35` becomes `$85`). The page body repeats the full value.
    body = re.sub(r"(?im)^[ \t]*Title:.*$", "", html or "")
    match = pattern.search(body)
    if not match:
        return None
    try:
        return float(match.group(1).replace(",", ""))
    except ValueError:
        return None


def parse_values(dcf_html: str, lynch_html: str) -> GuruFocusValues:
    """Extract the two fair values and the 10-year growth rate from page HTML."""
    return GuruFocusValues(
        dcf_fair_value=_number(_DCF_VALUE, dcf_html),
        lynch_fair_value=_number(_LYNCH_VALUE, lynch_html),
        eps_growth_10y_pct=_number(_GROWTH, dcf_html),
    )


def values_to_row(row: Mapping[str, Any], values: GuruFocusValues) -> dict[str, Any]:
    """Apply published values to a screener row without mutating the source."""
    updated = dict(row)
    if values.dcf_fair_value is not None:
        updated["dcf_fair_value"] = values.dcf_fair_value
        updated["guru_dcf_fair_value"] = values.dcf_fair_value
        updated["dcf_upside_pct"] = upside_pct(values.dcf_fair_value, row.get("price"))
    if values.lynch_fair_value is not None:
        updated["lynch_fair_value"] = values.lynch_fair_value
        updated["guru_lynch_fair_value"] = values.lynch_fair_value
        updated["lynch_upside_pct"] = upside_pct(
            values.lynch_fair_value, row.get("price")
        )
    if values.eps_growth_10y_pct is not None:
        updated["eps_growth_10y_pct"] = values.eps_growth_10y_pct
    return updated


def _rendered_page(url: str) -> str:
    """Read one page, retrying the reader's rate limit before giving up."""
    for delay in (*RATE_LIMIT_BACKOFF_SECONDS, None):
        try:
            response = httpx.get(url, timeout=REQUEST_TIMEOUT_SECONDS)
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 429 or delay is None:
                return ""
            sleep(delay)
        except httpx.HTTPError:
            return ""
        else:
            return response.text
    return ""


def _is_rendered_challenge(text: str) -> bool:
    return any(
        marker in text.lower()
        for marker in ("just a moment", "performing security verification")
    )


def load_pages(symbols: Sequence[str]) -> dict[str, tuple[str, str]]:
    """Read both term pages for every symbol through the rendered-page proxy."""
    pages: dict[str, tuple[str, str]] = {}
    for symbol in symbols:
        rendered: list[str] = []
        for template in (DCF_URL, LYNCH_URL):
            url = READER_PREFIX + template.format(symbol=symbol) + READER_QUERY
            page = _rendered_page(url)
            if _is_rendered_challenge(page):
                page = _rendered_page(url + READER_RETRY_QUERY)
            rendered.append(page)
        pages[symbol] = (rendered[0], rendered[1])
    return pages


def fetch_values(
    symbols: Sequence[str],
    *,
    loader: Callable[[Sequence[str]], dict[str, tuple[str, str]]] = load_pages,
) -> dict[str, GuruFocusValues]:
    """Fetch and parse GuruFocus values for the supplied symbols."""
    pages = loader(list(symbols))
    return {
        symbol: parse_values(*pages[symbol]) for symbol in symbols if symbol in pages
    }
