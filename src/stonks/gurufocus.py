"""Read reference fair values from public valuation pages.

The screener provider omits 10-year EPS growth for every symbol, so local DCF
fair values cannot be computed. GuruFocus publishes both fair-value estimates
and the growth input on its term pages; those pages serve a Cloudflare challenge
to datacenter browsers, so a public reader proxy loads them. When a value is
missing, the public ValueInvesting pages are read directly. No API keys are
required.
"""

from __future__ import annotations

import html as html_lib
import logging
import os
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from time import monotonic, sleep
from typing import Any

import httpx

try:
    import cloudscraper  # type: ignore[import-not-found, unused-ignore]
except ImportError:  # pragma: no cover - optional before dependency sync
    cloudscraper = None  # type: ignore[assignment, unused-ignore]


DCF_URL = "https://www.gurufocus.com/term/intrinsic-value-dcf-earnings-based/{symbol}"
LYNCH_URL = "https://www.gurufocus.com/term/peter-lynch-fair-value/{symbol}"
# GuruFocus serves a Cloudflare challenge to datacenter browsers. The public
# reader proxy returns the rendered term pages, which are plain public pages.
READER_PREFIX = "https://r.jina.ai/"
# A fixed query keeps the reader from serving a cached Cloudflare challenge.
READER_QUERY = "?ref=stonks"
READER_RETRY_QUERY = "&retry=1"
# Public valuation pages used when the primary term pages are blocked. Only
# providers that agreed with ValueInvesting across multiple symbols are kept;
# VYNN and QuantaVal were removed because their estimates did not agree.
FALLBACK_URLS = (
    "https://valueinvesting.io/{symbol}/valuation/fair-value",
    "https://valueinvesting.io/{symbol}/valuation/dcf-growth-exit-5y",
)
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)
REQUEST_TIMEOUT_SECONDS = 30.0
RATE_LIMIT_BACKOFF_SECONDS = (2.0, 4.0, 8.0)
# A `Retry-After` header must never stall the sync thread for minutes.
MAX_RATE_LIMIT_SLEEP_SECONDS = 30.0
# Both public sources rate-limit bursts, so every request is spaced instead of
# firing four per symbol back to back. Raise the gap if 429s persist.
REQUEST_PACING_SECONDS = float(os.getenv("GURUFOCUS_REQUEST_PACING_SECONDS", "1.0"))
# The direct Cloudflare-bypass scraper can hang indefinitely while solving a
# challenge, which blocks a manual refresh. Keep it off unless explicitly
# enabled; the public reader and fallback pages are bounded.
USE_DIRECT_SCRAPER = os.getenv("GURUFOCUS_DIRECT_SCRAPER", "0").strip().lower() in {
    "1",
    "true",
    "yes",
}

logger = logging.getLogger("stonks.gurufocus")
_cloudscraper_session: Any = None


class RateLimitedError(RuntimeError):
    """A public source kept answering 429 after every backoff attempt."""


_last_request_at = 0.0


def _pace() -> None:
    """Sleep the rest of the pacing interval before the next request."""
    global _last_request_at
    if REQUEST_PACING_SECONDS > 0:
        remaining = REQUEST_PACING_SECONDS - (monotonic() - _last_request_at)
        if remaining > 0:
            sleep(remaining)
    _last_request_at = monotonic()


def _retry_after_seconds(response: httpx.Response, fallback: float) -> float:
    """Honor `Retry-After` when the source sends it, never below the backoff."""
    raw = response.headers.get("Retry-After")
    if raw is None:
        return fallback
    try:
        return max(fallback, float(raw))
    except ValueError:
        return fallback


def _get_page(url: str, *, headers: Mapping[str, str] | None = None) -> str:
    """Read one page, paced and backing off on 429 until the budget runs out.

    Any other failure returns an empty page: a symbol the source does not cover
    must not abort the batch. An exhausted rate limit raises so the caller can
    stop requesting instead of burning the rest of the batch on 429s.
    """
    for delay in (*RATE_LIMIT_BACKOFF_SECONDS, None):
        _pace()
        try:
            if headers:
                response = httpx.get(
                    url, headers=headers, timeout=REQUEST_TIMEOUT_SECONDS
                )
            else:
                response = httpx.get(url, timeout=REQUEST_TIMEOUT_SECONDS)
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 429:
                return ""
            if delay is None:
                raise RateLimitedError(url) from exc
            sleep(
                min(
                    _retry_after_seconds(exc.response, delay),
                    MAX_RATE_LIMIT_SLEEP_SECONDS,
                )
            )
        except httpx.HTTPError:
            return ""
        else:
            return response.text
    return ""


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

_FALLBACK_DCF = re.compile(
    rf"Discounted Cash Flow \(DCF\) value of .*? is\s+{_NUMBER}\s*USD", re.IGNORECASE
)
_FALLBACK_LYNCH = re.compile(rf"Fair Value of .*? is\s+{_NUMBER}\s*USD", re.IGNORECASE)
_FALLBACK_VYNN = re.compile(rf"valued .*? at \${_NUMBER}\s+a share", re.IGNORECASE)
_FALLBACK_SNAPSHOT_LYNCH = re.compile(
    rf"Snapshot fair value \${_NUMBER}", re.IGNORECASE
)
_FALLBACK_SNAPSHOT_DCF = re.compile(rf"intrinsic value is \${_NUMBER}", re.IGNORECASE)
_META_DESCRIPTION = re.compile(
    r'<meta\s+(?:name|property)="(?:description|og:description)"\s+content="([^"]*)"',
    re.IGNORECASE,
)

_CHALLENGE_MARKERS = (
    "just a moment",
    "performing security verification",
    "enable javascript and cookies",
    "cf-challenge",
    "cloudflare",
)


# Which accounting basis a fair value came from. GuruFocus publishes the
# operating (ex-non-recurring-items) basis; ValueInvesting publishes the GAAP
# trailings-twelve-months basis. They are never interchangeable.
SOURCE_GURUFOCUS = "gurufocus"
SOURCE_VALUEINVESTING = "valueinvesting"


@dataclass(frozen=True)
class GuruFocusValues:
    """Published figures for one symbol; None means the page did not provide it."""

    dcf_fair_value: float | None = None
    lynch_fair_value: float | None = None
    eps_growth_10y_pct: float | None = None
    dcf_source: str | None = SOURCE_GURUFOCUS
    lynch_source: str | None = SOURCE_GURUFOCUS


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


def parse_fallback_values(html: str) -> dict[str, float]:
    """Extract fair-value estimates published in a fallback page's description."""
    meta = _META_DESCRIPTION.search(html or "")
    if not meta:
        return {}
    description = html_lib.unescape(meta.group(1))
    values: dict[str, float] = {}
    patterns = (
        ("dcf_fair_value", _FALLBACK_DCF),
        ("lynch_fair_value", _FALLBACK_LYNCH),
        ("dcf_fair_value", _FALLBACK_VYNN),
        ("lynch_fair_value", _FALLBACK_SNAPSHOT_LYNCH),
        ("dcf_fair_value", _FALLBACK_SNAPSHOT_DCF),
    )
    for field, pattern in patterns:
        match = pattern.search(description)
        if not match:
            continue
        try:
            values[field] = float(match.group(1).replace(",", ""))
        except ValueError:
            continue
    return values


def load_fallback_pages(symbol: str) -> list[str]:
    """Read the public valuation pages for one symbol without any credentials."""
    pages: list[str] = []
    for template in FALLBACK_URLS:
        url = template.format(symbol=symbol)
        try:
            page = _get_page(url, headers={"User-Agent": BROWSER_USER_AGENT})
        except RateLimitedError:
            logger.warning(
                "Fallback source rate limited on %s; leaving the rest unfetched", symbol
            )
            break
        if page:
            pages.append(page)
    return pages


def _is_rendered_challenge(text: str) -> bool:
    lowered = (text or "").lower()
    return any(marker in lowered for marker in _CHALLENGE_MARKERS)


def _rendered_page(url: str) -> str:
    """Read one reader page, retrying the reader's rate limit before giving up."""
    return _get_page(url)


def _read_symbol_pages(symbol: str) -> tuple[str, str]:
    """Read both term pages for one symbol through the Jina reader proxy."""
    rendered: list[str] = []
    for template in (DCF_URL, LYNCH_URL):
        url = READER_PREFIX + template.format(symbol=symbol) + READER_QUERY
        page = _rendered_page(url)
        if _is_rendered_challenge(page):
            page = _rendered_page(url + READER_RETRY_QUERY)
        rendered.append(page)
    return rendered[0], rendered[1]


def _load_pages_jina(symbols: Sequence[str]) -> dict[str, tuple[str, str]]:
    """Read both term pages for every symbol through the Jina reader proxy.

    A rate-limited reader stops the batch: the symbols already read keep their
    values, and the caller falls back to the public pages for the missing ones.
    """
    pages: dict[str, tuple[str, str]] = {}
    for symbol in symbols:
        try:
            pair = _read_symbol_pages(symbol)
        except RateLimitedError:
            logger.warning(
                "Reader rate limited after %s of %s symbols; stopping the batch",
                len(pages),
                len(symbols),
            )
            break
        if not any(pair):
            # An empty pair means the reader refused every request (for example
            # its anonymous-access block). Stop asking and let the fallback
            # pages supply the values for this and the remaining symbols.
            logger.info(
                "Reader unavailable at %s of %s symbols; using fallback pages",
                len(pages),
                len(symbols),
            )
            break
        pages[symbol] = pair
    return pages


def load_pages(symbols: Sequence[str]) -> dict[str, tuple[str, str]]:
    """Try direct pages in one reused scraper session, then use the Jina reader."""
    direct = _load_pages_cloudscraper(symbols) if USE_DIRECT_SCRAPER else {}
    missing = [symbol for symbol in symbols if symbol not in direct]
    if not missing:
        return direct
    return {**_load_pages_jina(missing), **direct}


def _load_pages_cloudscraper(
    symbols: Sequence[str],
) -> dict[str, tuple[str, str]]:
    """Fetch direct pages with one persistent cloudscraper session when installed."""
    global _cloudscraper_session
    if cloudscraper is None:
        return {}
    if _cloudscraper_session is None:
        _cloudscraper_session = cloudscraper.create_scraper()
    pages: dict[str, tuple[str, str]] = {}
    for symbol in symbols:
        rendered: list[str] = []
        for template in (DCF_URL, LYNCH_URL):
            _pace()
            try:
                response = _cloudscraper_session.get(
                    template.format(symbol=symbol), timeout=REQUEST_TIMEOUT_SECONDS
                )
                response.raise_for_status()
            except Exception as exc:  # noqa: BLE001 - optional scraper raises requests errors
                logger.debug("Direct GuruFocus request failed for %s: %s", symbol, exc)
                rendered = []
                break
            page = response.text
            if _is_rendered_challenge(page):
                rendered = []
                break
            rendered.append(page)
        if len(rendered) == 2:
            pages[symbol] = (rendered[0], rendered[1])
    return pages


def fetch_values(
    symbols: Sequence[str],
    *,
    loader: Callable[[Sequence[str]], dict[str, tuple[str, str]]] = load_pages,
    fallback_loader: Callable[[str], list[str]] = load_fallback_pages,
) -> dict[str, GuruFocusValues]:
    """Fetch reference values from public valuation pages.

    GuruFocus is the primary source; when a field is missing there (or the
    pages are blocked), the public fallback pages fill it in. Fallback values
    are used directly because the kept providers were verified to agree.
    """
    pages = loader(list(symbols))
    values: dict[str, GuruFocusValues] = {}
    fallback_blocked = False
    for symbol in symbols:
        # A symbol missing from the reader batch is not skipped: the fallback
        # pages can still supply its estimates.
        primary = parse_values(*pages.get(symbol, ("", "")))
        dcf = primary.dcf_fair_value
        lynch = primary.lynch_fair_value
        growth = primary.eps_growth_10y_pct
        dcf_source = SOURCE_GURUFOCUS
        lynch_source = SOURCE_GURUFOCUS
        # The fallback pages publish fair values only, never the 10-year
        # growth input, so a missing growth rate alone must not fetch them.
        if (dcf is None or lynch is None) and not fallback_blocked:
            try:
                fallback_pages = fallback_loader(symbol)
            except RateLimitedError:
                fallback_blocked = True
                logger.warning(
                    "Fallback rate limit reached; leaving the remaining symbols unfetched"
                )
                fallback_pages = []
            for page in fallback_pages:
                fallback = parse_fallback_values(page)
                if dcf is None and "dcf_fair_value" in fallback:
                    dcf = fallback["dcf_fair_value"]
                    dcf_source = SOURCE_VALUEINVESTING
                if lynch is None and "lynch_fair_value" in fallback:
                    lynch = fallback["lynch_fair_value"]
                    lynch_source = SOURCE_VALUEINVESTING
                if dcf is not None and lynch is not None:
                    break
        values[symbol] = GuruFocusValues(
            dcf_fair_value=dcf,
            lynch_fair_value=lynch,
            eps_growth_10y_pct=growth,
            dcf_source=dcf_source if dcf is not None else None,
            lynch_source=lynch_source if lynch is not None else None,
        )
    return values


# Public aliases used by callers and tests that refer to the provider machinery
# by its short name.
load_pages_jina = _load_pages_jina
is_rendered_challenge = _is_rendered_challenge
