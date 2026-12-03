"""Read reference fair values from public valuation pages.

The screener provider omits 10-year EPS growth for every symbol, so local DCF
fair values cannot be computed. GuruFocus publishes both fair-value estimates
and the growth input on its term pages; those pages serve a Cloudflare challenge
to datacenter browsers, so a public reader proxy loads them. When a value is
missing, public valuation pages are read directly. An estimate is only used when
at least two sources agree within a small tolerance. No API keys are required.
"""

from __future__ import annotations

import html as html_lib
import re
import statistics
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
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
# Public valuation pages used when the primary term pages are blocked.
FALLBACK_URLS = (
    "https://valueinvesting.io/{symbol}/valuation/fair-value",
    "https://valueinvesting.io/{symbol}/valuation/dcf-growth-exit-5y",
    "https://vynnai.com/research/{symbol}",
    "https://quantaval.com/calculator/peter-lynch/{symbol}",
    "https://quantaval.com/calculator/dcf-calculator/{symbol}",
)
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)
# An estimate is only accepted when two sources are within this spread.
AGREEMENT_TOLERANCE = 0.20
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


def _agreed_estimate(estimates: Sequence[float]) -> float | None:
    """Return the median of the largest cluster within the tolerance band."""
    ordered = sorted(value for value in estimates if value > 0)
    if len(ordered) < 2:
        return None
    best: list[float] = []
    for index, low in enumerate(ordered):
        cluster = [low]
        for candidate in ordered[index + 1 :]:
            if (candidate - low) / candidate > AGREEMENT_TOLERANCE:
                break
            cluster.append(candidate)
        if len(cluster) > len(best):
            best = cluster
    if len(best) < 2:
        return None
    return round(statistics.median(best), 2)


def load_fallback_pages(symbol: str) -> list[str]:
    """Read the public valuation pages for one symbol without any credentials."""
    pages: list[str] = []
    for template in FALLBACK_URLS:
        symbol_part = symbol.lower() if "vynnai.com" in template else symbol
        url = template.format(symbol=symbol_part)
        try:
            response = httpx.get(
                url,
                headers={"User-Agent": BROWSER_USER_AGENT},
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
            response.raise_for_status()
        except httpx.HTTPError:
            continue
        pages.append(response.text)
    return pages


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


def load_pages(symbols: Sequence[str]) -> dict[str, tuple[str, str]]:
    """Read the GuruFocus term pages through the public reader proxy."""
    return _load_pages_jina(symbols)


def fetch_values(
    symbols: Sequence[str],
    *,
    loader: Callable[[Sequence[str]], dict[str, tuple[str, str]]] = load_pages,
    fallback_loader: Callable[[str], list[str]] = load_fallback_pages,
) -> dict[str, GuruFocusValues]:
    """Fetch reference values, using only agreements from public fallback pages."""
    pages = loader(list(symbols))
    values: dict[str, GuruFocusValues] = {}
    for symbol in symbols:
        if symbol not in pages:
            continue
        primary = parse_values(*pages[symbol])
        missing = [
            field
            for field in ("dcf_fair_value", "lynch_fair_value", "eps_growth_10y_pct")
            if getattr(primary, field) is None
        ]
        if not missing:
            values[symbol] = primary
            continue
        estimates: dict[str, list[float]] = {}
        for page in fallback_loader(symbol):
            for field, value in parse_fallback_values(page).items():
                estimates.setdefault(field, []).append(value)
        updates = {
            field: agreed
            for field in missing
            if (agreed := _agreed_estimate(estimates.get(field, []))) is not None
        }
        values[symbol] = replace(primary, **updates) if updates else primary
    return values


# Public aliases used by callers and tests that refer to the provider machinery
# by its short name.
load_pages_jina = _load_pages_jina
is_rendered_challenge = _is_rendered_challenge
