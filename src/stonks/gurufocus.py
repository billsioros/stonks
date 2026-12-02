"""Read reference fair values from GuruFocus term pages.

The screener provider omits 10-year EPS growth for every symbol, so local DCF
fair values cannot be computed. GuruFocus publishes both fair-value estimates
and the growth input on its per-symbol term pages. Those pages serve a
Cloudflare challenge to datacenter browsers, so a rendered-page reader proxy
loads them and the small parsers here extract the published numbers.

When the primary reader is blocked, the loader chain below tries the configured
managed-scraping providers before falling back to Jina. GuruFocus remains
mandatory for a successful sync: a provider that only returns a challenge page
does not count as data.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from time import sleep
from typing import Any, Protocol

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
    r"average EPS without NRI Growth Rate in the past\s+"
    r"10 years was\s+"
    r"(-?[\d.]+)%",
    re.IGNORECASE,
)

_CHALLENGE_MARKERS = (
    "just a moment",
    "performing security verification",
    "enable javascript and cookies",
    "cf-challenge",
    "cloudflare",
)


class PageLoader(Protocol):
    """Common interface for a provider that can read GuruFocus term pages."""

    name: str

    def load_pages(self, symbols: Sequence[str]) -> dict[str, tuple[str, str]]:
        """Return ``(dcf_html, lynch_html)`` pairs for the supplied symbols."""
        ...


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


def _is_rendered_challenge(text: str) -> bool:
    lowered = (text or "").lower()
    return any(marker in lowered for marker in _CHALLENGE_MARKERS)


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


def _load_pages_jina(symbols: Sequence[str]) -> dict[str, tuple[str, str]]:
    """Read both term pages for every symbol through the Jina reader proxy."""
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


class _JinaPageLoader:
    name = "jina"

    def load_pages(self, symbols: Sequence[str]) -> dict[str, tuple[str, str]]:
        return _load_pages_jina(symbols)


class _FirecrawlPageLoader:
    name = "firecrawl"

    def load_pages(self, symbols: Sequence[str]) -> dict[str, tuple[str, str]]:
        api_key = os.getenv("FIRECRAWL_API_KEY", "").strip()
        if not api_key:
            return {}
        pages: dict[str, tuple[str, str]] = {}
        for symbol in symbols:
            dcf = _fetch_firecrawl(DCF_URL.format(symbol=symbol), api_key)
            lynch = _fetch_firecrawl(LYNCH_URL.format(symbol=symbol), api_key)
            pages[symbol] = (dcf, lynch)
        return pages


class _ScrapingBeePageLoader:
    name = "scrapingbee"

    def load_pages(self, symbols: Sequence[str]) -> dict[str, tuple[str, str]]:
        api_key = os.getenv("SCRAPINGBEE_API_KEY", "").strip()
        if not api_key:
            return {}
        pages: dict[str, tuple[str, str]] = {}
        for symbol in symbols:
            dcf = _fetch_scrapingbee(DCF_URL.format(symbol=symbol), api_key)
            lynch = _fetch_scrapingbee(LYNCH_URL.format(symbol=symbol), api_key)
            pages[symbol] = (dcf, lynch)
        return pages


class _ScrapflyPageLoader:
    name = "scrapfly"

    def load_pages(self, symbols: Sequence[str]) -> dict[str, tuple[str, str]]:
        api_key = os.getenv("SCRAPFLY_API_KEY", "").strip()
        if not api_key:
            return {}
        pages: dict[str, tuple[str, str]] = {}
        for symbol in symbols:
            dcf = _fetch_scrapfly(DCF_URL.format(symbol=symbol), api_key)
            lynch = _fetch_scrapfly(LYNCH_URL.format(symbol=symbol), api_key)
            pages[symbol] = (dcf, lynch)
        return pages


class _FlareSolverrPageLoader:
    name = "flaresolverr"

    def load_pages(self, symbols: Sequence[str]) -> dict[str, tuple[str, str]]:
        base_url = os.getenv("FLARESOLVERR_URL", "").strip()
        if not base_url:
            return {}
        pages: dict[str, tuple[str, str]] = {}
        for symbol in symbols:
            dcf = _fetch_flaresolverr(DCF_URL.format(symbol=symbol), base_url)
            lynch = _fetch_flaresolverr(LYNCH_URL.format(symbol=symbol), base_url)
            pages[symbol] = (dcf, lynch)
        return pages


def _fetch_firecrawl(url: str, api_key: str) -> str:
    try:
        response = httpx.post(
            "https://api.firecrawl.dev/v1/scrape",
            json={"url": url, "formats": ["html"]},
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        payload = response.json()
    except (httpx.HTTPError, ValueError):
        return ""
    data = payload.get("data") if isinstance(payload, dict) else None
    if isinstance(data, dict):
        html = data.get("html")
        if isinstance(html, str):
            return html
    if isinstance(payload, dict):
        html = payload.get("html")
        if isinstance(html, str):
            return html
    return ""


def _fetch_scrapingbee(url: str, api_key: str) -> str:
    try:
        response = httpx.get(
            "https://app.scrapingbee.com/api/v1/",
            params={"api_key": api_key, "url": url, "render_js": "true"},
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
    except httpx.HTTPError:
        return ""
    return response.text or ""


def _fetch_scrapfly(url: str, api_key: str) -> str:
    try:
        response = httpx.get(
            "https://api.scrapfly.io/scrape",
            params={
                "key": api_key,
                "url": url,
                "asp": "true",
                "render_js": "true",
            },
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        payload = response.json()
    except (httpx.HTTPError, ValueError):
        return ""
    result = payload.get("result") if isinstance(payload, dict) else None
    if isinstance(result, dict):
        content = result.get("content")
        if isinstance(content, str):
            return content
    return ""


def _fetch_flaresolverr(url: str, base_url: str) -> str:
    endpoint = base_url.rstrip("/") + "/v1"
    try:
        response = httpx.post(
            endpoint,
            json={"cmd": "request.get", "url": url, "maxTimeout": 60000},
            timeout=60.0,
        )
        response.raise_for_status()
        payload = response.json()
    except (httpx.HTTPError, ValueError):
        return ""
    solution = payload.get("solution") if isinstance(payload, dict) else None
    if isinstance(solution, dict):
        html = solution.get("response")
        if isinstance(html, str):
            return html
    return ""


def _available_page_loaders() -> list[Any]:
    """Configured providers, most capable first, with Jina always available."""
    # Short-term recommendation: keep Jina first so the current behavior and
    # tests stay unchanged, then try a managed provider when it is configured.
    loaders: list[Any] = [_JinaPageLoader()]
    if os.getenv("FIRECRAWL_API_KEY", "").strip():
        loaders.append(_FirecrawlPageLoader())
    if os.getenv("SCRAPINGBEE_API_KEY", "").strip():
        loaders.append(_ScrapingBeePageLoader())
    if os.getenv("SCRAPFLY_API_KEY", "").strip():
        loaders.append(_ScrapflyPageLoader())
    if os.getenv("FLARESOLVERR_URL", "").strip():
        loaders.append(_FlareSolverrPageLoader())
    return loaders


def _preferred_page(current: str | None, candidate: str | None) -> str:
    """Keep a challenge-free page when one is available."""
    if current is None:
        return candidate or ""
    if candidate is None:
        return current
    if _is_rendered_challenge(current) and not _is_rendered_challenge(candidate):
        return candidate
    if not current and candidate:
        return candidate
    return current


def load_pages(symbols: Sequence[str]) -> dict[str, tuple[str, str]]:
    """Read both term pages, trying configured providers before Jina.

    A provider that returns a Cloudflare challenge is not treated as data, so
    the next configured provider is tried for the missing pages. The last
    successful (non-challenge) page wins; if every provider is blocked, the
    challenge text (or an empty string) is retained so callers can report the
    failure rather than silently treating it as a parsed value.
    """
    symbols = list(symbols)
    pages: dict[str, list[str | None]] = {symbol: [None, None] for symbol in symbols}
    for loader in _available_page_loaders():
        pending = [
            symbol
            for symbol in symbols
            if pages[symbol][0] is None
            or pages[symbol][1] is None
            or _is_rendered_challenge(str(pages[symbol][0]))
            or _is_rendered_challenge(str(pages[symbol][1]))
        ]
        if not pending:
            break
        try:
            result = loader.load_pages(pending)
        except Exception:  # noqa: BLE001 - one provider must not sink the chain
            result = {}
        if not isinstance(result, dict):
            continue
        for symbol in pending:
            pair = result.get(symbol)
            if not isinstance(pair, (tuple, list)) or len(pair) < 2:
                continue
            pages[symbol][0] = _preferred_page(
                pages[symbol][0], pair[0] if isinstance(pair[0], str) else None
            )
            pages[symbol][1] = _preferred_page(
                pages[symbol][1], pair[1] if isinstance(pair[1], str) else None
            )

    output: dict[str, tuple[str, str]] = {}
    for symbol in symbols:
        first = pages[symbol][0]
        second = pages[symbol][1]
        output[symbol] = (
            first if isinstance(first, str) else "",
            second if isinstance(second, str) else "",
        )
    return output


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


# Public aliases used by callers and tests that refer to the provider machinery
# by its short name.
load_pages_jina = _load_pages_jina
is_rendered_challenge = _is_rendered_challenge
