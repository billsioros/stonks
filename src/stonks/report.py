"""Prompt construction and the opt-in OpenRouter reports.

The screener builder turns the filtered universe into aggregate prompt text;
the symbol builder turns one ticker's screener row and StockAnalysis pages into
a decision memo. Both are pure: no network call and no Streamlit, so payloads
are testable without a runtime. `request_report` is the one network call, made
only when the user opts in; `report_view.py` owns the widgets.
"""

from __future__ import annotations

import json
import math
import re
import statistics
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import httpx
from openrouter import OpenRouter, errors
from openrouter.components import ChatSystemMessageTypedDict, ChatUserMessageTypedDict

from stonks.config import COLUMN_DISPLAY_NAMES
from stonks.dossier import Check, Dossier, gate_status

__all__ = [
    "ADVISOR_CAP_WARNING",
    "ADVISOR_HEADINGS",
    "ADVISOR_MAX_TOKENS",
    "ADVISOR_PROMPT_MAX_CANDIDATES",
    "ADVISOR_SECTIONS",
    "ADVISOR_SYSTEM_INSTRUCTION",
    "BUY_TIER_LABELS",
    "REPORT_MODEL",
    "SYMBOL_MAX_TOKENS",
    "SYMBOL_SYSTEM_INSTRUCTION",
    "SYSTEM_INSTRUCTION",
    "AdvisorPick",
    "AdvisorReport",
    "advisor_report_prompt",
    "buy_tier",
    "dossier_block",
    "explain_error",
    "notifications_report_prompt",
    "parse_advisor_reply",
    "request_report",
    "screener_report_prompt",
    "symbol_report_prompt",
]

REPORT_MODEL: str = "openrouter/free"
SYMBOL_MAX_TOKENS = 4000
UNVERIFIED_HEADING = "## What this dossier could not verify"

GAP_DISCLAIMER = (
    "Scope disclaimer: this is a deterministic evidence snapshot, not a complete "
    "investment decision engine. It cannot prove a moat, forecast catalysts or "
    "replace primary-filing review; it does not cover portfolio sizing, "
    "correlations, tax or liquidity."
)
DEEP_DIVE_NEXT_STEPS = (
    "Suggested deep-dive next steps: open the symbol dossier, verify the cited "
    "quality.* and forward.* checks, read the accession-linked filing snippets, "
    "check the watchlist fit proxy, and state what evidence would change the "
    "answer. Do not trade on this summary alone."
)

SYSTEM_INSTRUCTION: str = (
    "You are a stock-screening assistant. Be concise and informative: short, "
    "scannable markdown with no filler. Use only the figures provided -- do not "
    "invent data or make price predictions. Do not add source citations or "
    "bracketed field names. Name figures plainly and tie them to the symbol or "
    "metric they describe. "
    f"{GAP_DISCLAIMER} "
    "This is research support, not financial advice."
)


NOTIFICATIONS_REPORT_PROMPT = """\
You are a markets briefing assistant. Write a concise news-style briefing from \
the unread notifications below.

Use only the notifications provided. All unread notifications are included; \
decide which ones matter, but do not invent facts or news.

Focus on information that could move price: earnings/guidance, analyst rating \
or target changes, valuation/fair-value shifts, unusual price moves, 52-week \
high/low signals, short-interest changes, insider/ownership changes, and \
company news catalysts. Ignore routine noise unless it changes the picture.

Format as markdown:
## Briefing
2-5 short bullets, most important first. Group by symbol and consolidate \
overlapping/duplicate alerts into one bullet per symbol; do not repeat the \
same ticker in multiple bullets.
## What to watch
One bullet per symbol mentioned: `TICKER` - consolidated catalysts and \
possible price impact.
## Noise / low impact
One bullet per symbol, or `None`. Consolidate duplicates.
## TL;DR
One short sentence: the single most important takeaway.

Be scannable and factual. No filler, no disclaimers, no buy/sell instructions.
"""

# The report skeleton, held to the same shape as the roomies report so the two
# read alike; the data follows the final "Data:" line.
REPORT_SECTIONS: str = (
    "Write a stock-screener report as markdown with exactly these sections, in this order:\n"
    "\n"
    "## Summary\n"
    "One or two sentences: the character of this filtered universe, and whether "
    "its valuation and growth figures point to a coherent theme or a mixed bag.\n"
    "\n"
    "## Key numbers\n"
    "The most telling figures, as a short bullet list (e.g., stocks matching, "
    "median valuation, largest upside, industry concentration).\n"
    "\n"
    "## Observations\n"
    "What stands out in the screened set, one bullet per point, each backed by "
    "an exact figure from the data below. Separate broad patterns from a single "
    "symbol's outlier reading.\n"
    "\n"
    "## What to look at\n"
    "4 to 6 concrete follow-ups, ordered by how much the figures support them: "
    "name the exact symbols and figures that warrant a closer look, and say what "
    "would confirm or rule each out. Do not recommend trades.\n"
    "\n"
    "## Evidence gaps and next steps\n"
    f"{GAP_DISCLAIMER}\n"
    f"{DEEP_DIVE_NEXT_STEPS}\n"
    "\n"
    "## TL;DR\n"
    "Three or four short, plain sentences condensing the report: the most telling "
    "figures and the 1-2 names worth researching further -- every claim backed by "
    "figures from the data. No recap of above headings.\n"
    "\n"
    "Context: hedge_fund_buys (13F Whale) marks stocks in HedgeFollow's latest "
    "largest 13F buys. Filings lag up to 45 days and a crowded position is not "
    "a signal by itself; do not penalize a stock because hedge_fund_buys is 0.\n"
    "\n"
    "Style: do not add source citations or bracketed field names. Name figures "
    "plainly and tie them to the symbol or metric they describe.\n"
    "\n"
    "Data:\n"
)

SYMBOL_SYSTEM_INSTRUCTION: str = (
    "You are a rigorous equity research analyst writing an investment decision "
    "memo. Use the supplied dossier as the primary source. Prioritize accuracy, "
    "traceability, and analytical rigor over a confident-sounding thesis.\n"
    "\n"
    "Data integrity: preserve TTM/latest-quarter/FY/forward/historical distinctions "
    "and identify the reporting period for every figure. Never combine figures from "
    "different periods to calculate ratios. When sources conflict, show the "
    "discrepancy explicitly; do not silently prefer SEC/XBRL over vendor values "
    "without verifying accession numbers, reporting periods, fiscal periods, units, "
    "contexts, and quarterly vs year-to-date basis. Flag stale/mismatched/incorrectly "
    "mapped filing observations. Do not treat a failed automated reconciliation as "
    "proof statements are incorrect. Distinguish reported facts, vendor estimates, "
    "analyst consensus, derived calculations, and unverified observations. If a "
    "material discrepancy cannot be resolved, mark the metric unreliable and explain "
    "its impact.\n"
    "\n"
    "Financial validation: independently check key consistency before concluding: "
    "P/E = price/EPS; P/FCF = market cap/TTM FCF; FCF = operating cash flow - capex; "
    "net cash = cash+relevant short-term investments-total debt; growth uses comparable "
    "periods; margins use matching revenue/profit figures; distinguish ROIC from ROE/ROA; "
    "forward P/E uses forward EPS. If a ratio is inconsistent, show supplied value, "
    "independently calculated value, and likely reason; never silently correct it. "
    "Assess earnings/FCF quality (unusual investment gains, working-capital moves, SBC, "
    "capex).\n"
    "\n"
    "Valuation: do not produce arbitrary fair values or unsupported targets. Evaluate "
    "TTM and forward earnings/cash flow, historical growth/profitability, supplied DCF/"
    "fair values, analyst consensus/target distribution, and downside scenarios. For any "
    "independently calculated valuation state the base, multiple/discount assumptions, why "
    "reasonable, implied share price, and downside/base/upside when possible. Do not "
    "mistake analyst targets for intrinsic value. Distinguish inexpensive stock, "
    "attractive business, and attractive investment at today's price. If evidence is "
    "insufficient for a defensible fair value, say so.\n"
    "\n"
    "Evidence: use primary sources where possible for SEC filings, internal-control "
    "disclosures, litigation/regulatory exposure, competition, and guidance changes. "
    "For every material external claim provide source/date and distinguish confirmed "
    "disclosures from allegations/speculation; say whether already reflected in the "
    "dossier. Never infer misconduct/fraud/investigations from snippets or ambiguous "
    "references. Omit or label unverified claims.\n"
    "\n"
    "Dossier checks: treat quality.*, forward.*, and filings.* checks as screening "
    "signals, not conclusions. Cite the check id behind every dossier claim. For filing "
    "facts cite accession number and filing date too, e.g. [Source: "
    "filings.material_weakness, 0000320193-26-000001, 2026-02-01]. When a filing snippet "
    "is supplied, quote it with its accession, filing date, form and link; a missing "
    "snippet is unknown, not a clean filing. Explain evidence behind important failed "
    "checks; distinguish failed from unverified; a phrase-search hit is not proof; no hit "
    "is not proof of absence. An unverified check must never be presented as confirmed "
    "negative or positive. Bad source mapping must not count against business quality. "
    "Cite moat-proxy quality check IDs (quality.*) and state explicitly when a moat is not "
    "proven by the evidence. Cite forward.guidance_present with its filing date and say "
    "when guidance is stale; guidance is evidence, not proof. Cite forward.event_risk and "
    "state the next earnings date when provided. Never assert a moat, catalyst, or filing "
    "fact absent from the dossier. If the filings gate fails, lead with that failure.\n"
    "\n"
    "Decision: start with YES or NO on whether buying at the supplied current price is "
    "justified. Base it on business quality/durability, growth/profitability, cash "
    "generation/balance-sheet resilience, current and forward valuation, downside risks, "
    "and evidence reliability/completeness. A high-quality business is not automatically "
    "a good investment; a failed screening gate is not automatically a reject. When "
    "evidence limits confidence, name the single unresolved issue that matters most and "
    "how it affects the decision. Name dossier check coverage and the single most "
    "important unknown in the TL;DR.\n"
    "\n"
    f"{GAP_DISCLAIMER} "
    "This is research support, not financial advice."
)

# A decision memo, not a screener summary: the verdict is about buying at the
# price shown in the data, and the risk section is deliberately prominent.
SYMBOL_REPORT_SECTIONS: str = (
    "Write an investment decision memo as markdown. Before the sections below, "
    "output a markdown table named `Data reconciliation` (plain text line, not a "
    "## heading) comparing material conflicting/duplicate metrics with columns: "
    "Metric | Source A | Source B | Period | Resolution. If there are no material "
    "conflicts, include one row: `No material conflicts detected`.\n"
    "\n"
    "Then use exactly these sections, in exactly this order. Do not add, remove, "
    "rename, or reorder headings:\n"
    "\n"
    "## Business and moat\n"
    "What the company does, its industry, and the durable advantages or "
    "weaknesses the data actually supports. Cite moat-proxy quality check IDs "
    "(quality.*) and state explicitly when a moat is not proven by the evidence.\n"
    "\n"
    "## Growth and profitability\n"
    "Revenue and earnings trends, margins, returns on capital, and whether "
    "growth is translating into profit. Cite exact figures and distinguish TTM, "
    "quarterly and annual periods.\n"
    "\n"
    "## Cash flow and balance sheet\n"
    "Cash generation, capital spending, liquidity, debt and coverage. Separate "
    "accounting profit from cash the business actually keeps. Address any "
    "discrepancies affecting these figures.\n"
    "\n"
    "## Valuation at today's price\n"
    "Judge today's price against earnings, cash flow, the supplied fair values "
    "and analyst targets. Show relevant valuation calculations and explicitly "
    "state what is already priced in. Do not invent a fair value.\n"
    "\n"
    "## Risks\n"
    "The strongest case against buying now. Lead with the two or three biggest "
    "threats, quantify each with figures from the data, and include leverage, "
    "coverage, short interest, valuation, dividend durability and the supplied "
    "risk scores where present. Do not soften them.\n"
    "\n"
    "## What would change the answer\n"
    "Concrete figures or events that would flip the verdict either way. Make "
    "these measurable and specific.\n"
    "\n"
    "## Evidence gaps and next steps\n"
    f"{GAP_DISCLAIMER}\n"
    f"{DEEP_DIVE_NEXT_STEPS}\n"
    "\n"
    "## TL;DR\n"
    "Start with a single word, YES or NO, meaning whether to buy at today's "
    "price. Follow with two to four short sentences naming the deciding figures, "
    "the main risk, the dossier's check coverage and the single most important "
    "unknown. No hedging, and no recap of the headings above.\n"
    "\n"
    "Data:\n"
)

# The advisor returns one JSON object: a markdown summary holding these six
# headings in order, plus a ranked list of picks with weights. The parser below
# enforces both halves so the UI never renders a half-valid recommendation.
ADVISOR_HEADINGS: tuple[str, ...] = (
    "Summary",
    "Why these picks",
    "Fit with your portfolio",
    "Diversification and concentration changes",
    "Risks and what would change the ranking",
    "TL;DR",
)

ADVISOR_SECTIONS: str = (
    "The `summary` value must be markdown with exactly these six `##` headings "
    "in this order, and no other `##` headings:\n"
    "\n"
    "## Summary\n"
    "One or two sentences on the ranked picks and the single objective: "
    "maximize growth with diversification in mind.\n"
    "\n"
    "## Why these picks\n"
    "One bullet per pick, naming only the figures that make it outrank the "
    "other candidate rows.\n"
    "\n"
    "## Fit with your portfolio\n"
    "Two or three sentences on how the picks complement the listed holdings, "
    "using only supplied figures.\n"
    "\n"
    "## Diversification and concentration changes\n"
    "The concentration and overlap changes, described with supplied figures "
    "only. Do not compute or invent portfolio statistics.\n"
    "\n"
    "## Risks and what would change the ranking\n"
    "One bullet per pick: the strongest case against it and the supplied "
    "figures that would reorder the ranking.\n"
    "\n"
    "## TL;DR\n"
    "Two or three short sentences condensing the ranking and its main risk.\n"
    "\n"
    "Style: terse and skimmable. No source citations, no field names in "
    "brackets, and no restating the prompt or the headings. Use the exact "
    "displayed field label when naming a figure; never rename or reinterpret "
    "one.\n"
)

ADVISOR_SYSTEM_INSTRUCTION: str = (
    "You are a stock-selection assistant. Return ONLY one JSON object with two "
    "keys: `summary`, a markdown string, and `picks`, an array of objects with "
    "`symbol`, `weight` (target weight in the resulting portfolio as a percent: "
    "30 means 30%, not 0.30; finite and non-negative) and `reason` (a string). "
    "Choose symbols only from the supplied candidate rows. Use only the "
    "figures provided -- do not invent data, do not make price predictions, "
    "and do not supply portfolio statistics. Be concise: state the figures "
    "that matter and skip the rest. Do not add source citations or bracketed "
    "field names. Use the exact displayed field label when naming a figure; "
    "never rename, abbreviate, or reinterpret a field. "
    f"{GAP_DISCLAIMER} "
    "This is research support, not financial advice."
)

ADVISOR_MAX_TOKENS: int = 4096
ADVISOR_PROMPT_MAX_CANDIDATES: int = 100
ADVISOR_CAP_WARNING = "Suggested weights were scaled to 99%."


@dataclass(frozen=True)
class AdvisorPick:
    """One AI-ranked candidate and its target weight in the resulting portfolio."""

    symbol: str
    weight: float
    reason: str


@dataclass(frozen=True)
class AdvisorReport:
    """A validated advisor reply: the six-section summary and ranked picks."""

    summary: str
    picks: tuple[AdvisorPick, ...]


# The leaderboards shown below: prompt title, row key, column label.
_LEADERBOARDS: tuple[tuple[str, str, str], ...] = (
    ("Largest analyst price-target upside", "pt_upside_pct", "PT upside"),
    ("Largest DCF upside (range low)", "dcf_upside_low_pct", "DCF upside low"),
    ("Highest dividend yield", "dividend_yield_pct", "Div yield"),
    ("Fastest 5-year revenue growth", "revenue_growth_5y_pct", "Rev growth 5Y"),
)
_LEADER_LIMIT = 5

# Every screener field goes into the prompt. The ticker is the key of every
# table instead of a metric of its own; every other column is summarised, and
# the provider's description is carried in the company profile block.
_OMITTED_COLUMNS = frozenset({"symbol"})
_DESCRIPTION_LIMIT = 240
_PROFILE_LIMIT = 60
_CATEGORICAL_COLUMNS = frozenset(
    {"exchange", "type", "mic", "currency", "industry", "rating"}
)


def _number(value: Any) -> float | None:
    """A finite number, or None for a missing/blank/non-numeric cell."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


# Green, blue and amber tiers in the screener table, strongest first. The
# advisor prompt uses the same grades so its hint cannot drift from the table.
BUY_TIER_LABELS: dict[int, str] = {
    1: "Top pick (5/5 signals)",
    2: "Strong (4/5 signals)",
    3: "Watch (3/5 signals)",
}


def buy_tier(row: Mapping[str, Any]) -> int:
    """Grade a screener row by how many of the five buy signals agree.

    Tier 1 is all five: Lynch upside, DCF upside, a 13F whale buy, a Buy or
    Strong Buy rating, and a Strong Consensus model agreement. Tiers 2 and 3
    are four and three of those signals. A positive average model upside and
    no cyclical-peak flag are required for any tier.
    """
    if _number(row.get("cyclical_peak_risk")) == 1:
        return 0
    average_upside = _number(row.get("valuation_upside_capped_pct"))
    if average_upside is None or average_upside <= 0:
        return 0

    lynch_upside = (
        row.get("lynch_upside_low_pct")
        if "lynch_upside_low_pct" in row
        else row.get("lynch_upside_pct")
    )
    dcf_upside = (
        row.get("dcf_upside_low_pct")
        if "dcf_upside_low_pct" in row
        else row.get("dcf_upside_pct")
    )
    signals = (
        (_number(lynch_upside) or 0) > 0,
        (_number(dcf_upside) or 0) > 0,
        _number(row.get("hedge_fund_buys")) == 1,
        str(row.get("rating") or "").strip().lower() in {"buy", "strong buy"},
        str(row.get("valuation_triangulation") or "").strip().lower()
        == "strong consensus",
    )
    return {5: 1, 4: 2, 3: 3}.get(sum(signals), 0)


def _tier_text(value: Any) -> str:
    """Highlight label for a graded row, naming an ungraded row explicitly."""
    return BUY_TIER_LABELS.get(int(_number(value) or 0), "Not highlighted")


_CITATION_RE = re.compile(
    r"\s*\[(?:Source|Sources):[^\]]*\]",
    re.IGNORECASE,
)


def strip_citations(text: str) -> str:
    """Drop `[Source: ...]` / `[Sources: ...]` citations and tidy the spacing."""
    cleaned = _CITATION_RE.sub("", text)
    cleaned = re.sub(r"[ \t]+", " ", cleaned)
    cleaned = re.sub(r" +([.,;:!?)])", r"\1", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def parse_advisor_reply(text: str, allowed_symbols: Collection[str]) -> AdvisorReport:
    """Validate one advisor JSON reply into an AdvisorReport.

    An optional ```json fence is tolerated. The summary must contain exactly
    ADVISOR_HEADINGS as its `##` headings, in order. Picks are uppercased,
    restricted to `allowed_symbols`, de-duplicated keeping the first occurrence,
    and checked for finite non-negative weights and non-empty reasons. Every
    failure raises ValueError so the caller can show the raw reply instead of a
    half-rendered table.
    """
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[^\n]*\n", "", cleaned)
        cleaned = re.sub(r"\n?```$", "", cleaned)
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise ValueError(f"advisor reply is not valid JSON: {exc}") from exc
    if not isinstance(data, Mapping):
        raise ValueError(  # noqa: TRY004 - every parse failure is a ValueError for the caller
            "advisor reply must be a JSON object with 'summary' and 'picks'"
        )
    summary = data.get("summary")
    picks = data.get("picks")
    if not isinstance(summary, str) or not isinstance(picks, list):
        raise ValueError(  # noqa: TRY004 - every parse failure is a ValueError for the caller
            "advisor reply must contain a 'summary' string and a 'picks' list"
        )

    headings = tuple(re.findall(r"^##\s+(.+?)\s*$", summary, re.MULTILINE))
    if headings != ADVISOR_HEADINGS:
        raise ValueError(f"summary headings must be exactly {ADVISOR_HEADINGS!r}")

    allowed = {str(symbol).upper() for symbol in allowed_symbols}
    parsed: list[AdvisorPick] = []
    seen: set[str] = set()
    for item in picks:
        if not isinstance(item, Mapping):
            continue
        raw_symbol = item.get("symbol")
        if not isinstance(raw_symbol, str):
            continue
        symbol = raw_symbol.strip().upper()
        if symbol in seen or symbol not in allowed:
            continue
        weight = _number(item.get("weight"))
        if weight is None or weight < 0:
            raise ValueError(
                f"invalid weight for {symbol}: must be finite and non-negative"
            )
        reason = item.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError(f"empty reason for {symbol}")
        seen.add(symbol)
        parsed.append(AdvisorPick(symbol, weight, strip_citations(reason)))

    if not parsed:
        raise ValueError("no valid picks in advisor reply")
    return AdvisorReport(summary=strip_citations(summary), picks=tuple(parsed))


def _num(value: Any) -> str:
    """A two-decimal figure, or a dash when there is nothing to average."""
    number = _number(value)
    return "n/a" if number is None else f"{number:.2f}"


def _pct(value: Any) -> str:
    """A signed percentage, or a dash when the figure is absent."""
    number = _number(value)
    return "n/a" if number is None else f"{number:+.1f}%"


def _md_table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    """A markdown table whose cells stay on one line and cannot break a row."""
    head = "| " + " | ".join(headers) + " |"
    rule = "| " + " | ".join("---" for _ in headers) + " |"
    body = [
        "| "
        + " | ".join(
            str(cell).replace("|", "\\|").replace("\r", " ").replace("\n", " ")
            for cell in row
        )
        + " |"
        for row in rows
    ]
    return "\n".join([head, rule, *body])


def _median(rows: Sequence[Mapping[str, Any]], key: str) -> float | None:
    values = [number for row in rows if (number := _number(row.get(key))) is not None]
    return statistics.median(values) if values else None


def _filter_text(filters: Mapping[str, Any] | None) -> str:
    """The active filters as plain bounds, or a dash when none are set."""
    if not filters:
        return "- (none)"
    parts: list[str] = []
    for column, spec in filters.items():
        if not isinstance(spec, Mapping):
            continue
        bounds: list[str] = []
        if spec.get("min") is not None:
            bounds.append(f">= {spec['min']}")
        if spec.get("max") is not None:
            bounds.append(f"<= {spec['max']}")
        if spec.get("values"):
            bounds.append("in " + ", ".join(str(value) for value in spec["values"]))
        if bounds:
            parts.append(f"{column} " + " ".join(bounds))
    return "; ".join(parts) if parts else "- (none)"


def _profile_block(rows: Sequence[Mapping[str, Any]]) -> str:
    """One line per stock: ticker, company name and description.

    Descriptions are vendor prose, so they are truncated rather than trusted to
    fit a token budget; the remainder of a long universe is named, not dropped
    silently.
    """
    shown = rows[:_PROFILE_LIMIT]
    table = _md_table(
        ["Symbol", "Company"],
        [
            (
                str(row.get("symbol") or "-"),
                str(row.get("description") or "-")[:_DESCRIPTION_LIMIT] or "- (none)",
            )
            for row in shown
        ],
    )
    if len(rows) > len(shown):
        return f"{table}\n(First {len(shown)} of {len(rows)} companies.)"
    return table


def _leaderboard(rows: Sequence[Mapping[str, Any]], key: str, label: str) -> str:
    """The highest values of one metric, with ticker labels and no other prose."""
    scored: list[tuple[str, float]] = []
    for row in rows:
        symbol = row.get("symbol")
        value = _number(row.get(key))
        if symbol and value is not None:
            scored.append((str(symbol), value))
    scored.sort(key=lambda pair: pair[1], reverse=True)
    if not scored:
        return "- (none)"
    return _md_table(
        ["Symbol", label],
        [(symbol, _pct(value)) for symbol, value in scored[:_LEADER_LIMIT]],
    )


def _screener_columns() -> list[tuple[str, str]]:
    """The screener fields and their UI labels, minus symbol and company prose."""
    return [
        (key, label)
        for key, label in COLUMN_DISPLAY_NAMES.items()
        if key not in _OMITTED_COLUMNS
    ]


def _numeric_summary(
    rows: Sequence[Mapping[str, Any]], key: str, label: str
) -> tuple[str, str, str, str, str]:
    """Median, range and coverage for one numeric screener field."""
    values = [number for row in rows if (number := _number(row.get(key))) is not None]
    if not values:
        return (label, "n/a", "n/a", "n/a", "0")
    return (
        label,
        f"{statistics.median(values):.2f}",
        f"{min(values):.2f}",
        f"{max(values):.2f}",
        str(len(values)),
    )


def _category_summary(rows: Sequence[Mapping[str, Any]], key: str, label: str) -> str:
    """How many stocks hold each value of a categorical screener field."""
    counts = Counter(str(row[key]) for row in rows if row.get(key) not in (None, ""))
    if not counts:
        return f"{label} (stocks per value):\n- (none)"
    return f"{label} (stocks per value):\n" + _md_table(
        [label, "Stocks"],
        [(value, str(count)) for value, count in counts.most_common()],
    )


def notifications_report_prompt(alerts: Sequence[Mapping[str, Any]]) -> str:
    """Build a copy-paste prompt that briefs all unread notifications.

    Every supplied alert is included so the external chatbot sees the full
    unread context and can decide what is important. Alerts are grouped by
    symbol so the prompt does not repeat ticker references redundantly.
    """
    from datetime import datetime

    grouped: dict[str, list[Mapping[str, Any]]] = {}
    for alert in alerts:
        symbol = str(alert.get("symbol") or "-")
        grouped.setdefault(symbol, []).append(alert)

    sections: list[str] = []
    for symbol, items in grouped.items():
        rows = []
        for alert in items:
            created = alert.get("created_at")
            when = "-"
            if isinstance(created, (int, float)):
                when = datetime.fromtimestamp(float(created)).strftime("%Y-%m-%d %H:%M")
            rows.append(
                (
                    str(alert.get("severity") or "-"),
                    str(alert.get("kind") or "-"),
                    str(alert.get("title") or "-")
                    .replace("|", "\\|")
                    .replace("\n", " "),
                    str(alert.get("detail") or "-")
                    .replace("|", "\\|")
                    .replace("\n", " "),
                    when,
                )
            )
        table = _md_table(["Severity", "Kind", "Title", "Detail", "When"], rows)
        sections.append(f"### {symbol} ({len(items)} alerts)\n{table}")

    return (
        NOTIFICATIONS_REPORT_PROMPT
        + f"\nUnread notifications ({len(alerts)}) grouped by symbol ({len(grouped)} symbols):\n\n"
        + "\n\n".join(sections)
    )


def screener_report_prompt(
    rows: Sequence[Mapping[str, Any]],
    total_matching: int,
    filters: Mapping[str, Any] | None = None,
    search_query: str = "",
    view_preset: str = "",
) -> str:
    """The filtered screener universe as a prompt of markdown tables.

    `rows` holds every stock matching the current filters and search, so the
    report cannot drift from the universe behind the table. Empty and
    non-numeric cells are skipped rather than dividing or crashing. Every
    screener field supplied on the rows reaches the prompt: aggregates for the
    numeric columns, value counts for the categorical ones, and one profile
    line per company.
    """
    hedge_fund_buys = sum(1 for row in rows if _number(row.get("hedge_fund_buys")) == 1)
    overview = _md_table(
        ["Metric", "Value"],
        [
            ("Matching stocks", str(total_matching)),
            ("Rows summarized", str(len(rows))),
            ("Filters", _filter_text(filters)),
            ("Search", f'"{search_query}"' if search_query else "- (none)"),
            ("View", view_preset or "- (none)"),
            ("Median price", _num(_median(rows, "price"))),
            ("Median P/E", _num(_median(rows, "pe_ratio"))),
            ("Median PT upside", _pct(_median(rows, "pt_upside_pct"))),
            (
                "Median DCF upside (range low)",
                _pct(_median(rows, "dcf_upside_low_pct")),
            ),
            ("Hedge fund buys", str(hedge_fund_buys)),
        ],
    )

    numeric_rows: list[tuple[str, str, str, str, str]] = []
    category_sections: list[str] = []
    for key, label in _screener_columns():
        if key in _CATEGORICAL_COLUMNS:
            category_sections.append(_category_summary(rows, key, label))
        else:
            numeric_rows.append(_numeric_summary(rows, key, label))

    sections: list[str] = [
        overview,
        "Company profiles:\n" + _profile_block(rows),
        "All screener fields (median / min / max / stocks with data):",
        _md_table(["Metric", "Median", "Min", "Max", "With data"], numeric_rows),
        *category_sections,
    ]
    for title, key, label in _LEADERBOARDS:
        sections.extend([f"{title} (highest first):", _leaderboard(rows, key, label)])
    return REPORT_SECTIONS + "\n".join(sections)


def advisor_report_prompt(
    rows: Sequence[Mapping[str, Any]],
    pick_count: int | None,
    holdings: Sequence[Mapping[str, Any]],
    correlation_factor: float | None,
) -> str:
    """The candidate universe, requested picks and holdings as prompt tables.

    A `None` pick count lets the advisor choose between 1 and 10 picks from the
    evidence instead of filling a fixed target. Only the supplied candidate rows
    and holdings reach the prompt, so the advisor cannot rank a symbol the user
    never supplied. A missing screener field is named rather than guessed, and
    the correlation factor is passed through verbatim -- including `None` -- so
    the advisor cannot invent one.
    """
    candidate_rows = list(rows)
    prompt_rows = candidate_rows[:ADVISOR_PROMPT_MAX_CANDIDATES]
    omitted = len(candidate_rows) - len(prompt_rows)
    fields = [
        (key, label)
        for key, label in _screener_columns()
        if any(key in row for row in prompt_rows)
    ]
    request = _md_table(
        ["Metric", "Value"],
        [
            (
                "Requested picks",
                "AI-selected (1–10)" if pick_count is None else str(pick_count),
            ),
            ("Candidate rows", str(len(candidate_rows))),
            ("Candidate rows shown", str(len(prompt_rows))),
            ("Candidate rows omitted", str(omitted)),
            ("Holding rows", str(len(holdings))),
            (
                "Correlation factor",
                "None" if correlation_factor is None else str(correlation_factor),
            ),
        ],
    )
    # Highlight grades come from `buy_tier` on the supplied rows, so the
    # advisor sees exactly the tint the screener table shows.
    highlighted = any("buy_tier" in row for row in prompt_rows)
    headers = (
        ["Symbol", "Screener highlight", *[label for _, label in fields]]
        if highlighted
        else ["Symbol", *[label for _, label in fields]]
    )
    candidates = _md_table(
        headers,
        [
            (
                str(row.get("symbol") or "-"),
                *([_tier_text(row.get("buy_tier"))] if highlighted else []),
                *[
                    _whale_text(row.get(key))
                    if key == "hedge_fund_buys"
                    else _value_text(row.get(key))
                    for key, _ in fields
                ],
            )
            for row in prompt_rows
        ],
    )
    holdings_table = _md_table(
        ["Symbol", "Weight %", "Industry", "Correlation"],
        [
            (
                str(holding.get("symbol") or "-"),
                _value_text(holding.get("weight_pct")),
                _value_text(holding.get("industry")),
                _value_text(holding.get("correlation")),
            )
            for holding in holdings
        ],
    )
    count_instruction = (
        "Choose the number of picks the evidence supports, between 1 and 10; "
        "do not pad the list to a target count. "
        if pick_count is None
        else ""
    )
    highlight_instruction = (
        "Rows marked `Top pick`, `Strong` or `Watch` are the screener's graded "
        "buy signals, strongest first. Prefer highlighted candidates, but you "
        "may pick a non-highlighted candidate when the evidence supports it; "
        "say why in that pick's reason. "
        if highlighted
        else ""
    )
    instruction = (
        "Return ONLY one JSON object with exactly two keys: `summary` (a "
        "markdown string) and `picks` (an array of objects with `symbol`, "
        "`weight` and `reason`). `weight` is the target weight in the resulting "
        "portfolio as a percent: 30 means 30%, not 0.30. Choose picks only from "
        "the candidate symbols "
        "below; do not introduce any other symbol. The candidates below are a "
        "bounded subset of the current screen; "
        f"{omitted} supplied rows were omitted to keep the prompt within the "
        f"model limit. {count_instruction}{highlight_instruction}Be concise: "
        "state the figures that matter and skip the rest; do not add source "
        "citations or bracketed field names.\n\n"
    )
    data = "\n\n".join(
        [
            "Request:\n" + request,
            "Candidates:\n" + candidates,
            "Holdings:\n" + holdings_table,
        ]
    )
    return instruction + ADVISOR_SECTIONS + "\nData:\n" + data


_STATEMENT_LABELS: dict[str, str] = {
    "income-statement": "Income statement",
    "balance-sheet": "Balance sheet",
    "cash-flow-statement": "Cash flow statement",
    "ratios": "Ratios",
}


def _value_text(value: Any) -> str:
    """Render a cell for the prompt, naming missing data explicitly."""
    if value is None or value == "":
        return "not available"
    if isinstance(value, str):
        return value
    number = _number(value)
    return f"{number:.2f}" if number is not None else str(value)


def _symbol_row_pairs(row: Mapping[str, Any]) -> list[tuple[str, str]]:
    """Every screener field for one ticker, with today's price called out."""
    pairs: list[tuple[str, str]] = []
    for key, label in COLUMN_DISPLAY_NAMES.items():
        if key == "price":
            label = "Price today"
        value = row.get(key)
        if key == "hedge_fund_buys":
            text = _whale_text(value)
        else:
            text = _pct(value) if key.endswith("_pct") else _value_text(value)
        pairs.append((label, text))
    return pairs


def _whale_text(value: Any) -> str:
    """Explain the 13F flag instead of showing a bare 1.00 or 0.00."""
    if value is None:
        return "Unknown — HedgeFollow unavailable"
    try:
        flagged = float(value) == 1.0
    except (TypeError, ValueError):
        return "Unknown — HedgeFollow unavailable"
    return "Yes — whale" if flagged else "No — not in largest buys"


_OVERVIEW_LABELS: tuple[tuple[str, str], ...] = (
    ("summary", "Business description"),
    ("revenue", "Revenue"),
    ("revenue_growth", "Revenue growth"),
    ("net_income", "Net income"),
    ("net_income_growth", "Net income growth"),
    ("eps", "EPS"),
    ("pe_ratio", "P/E"),
    ("forward_pe", "Forward P/E"),
    ("shares_out", "Shares outstanding"),
    ("beta", "Beta"),
    ("dividend", "Dividend"),
    ("ex_dividend_date", "Ex-dividend date"),
    ("analyst_rating", "Analyst rating"),
    ("analyst_target", "Analyst target"),
    ("earnings_date", "Earnings date"),
)


def _statistics_block(sections: Sequence[Mapping[str, Any]]) -> str:
    blocks: list[str] = []
    for section in sections:
        title = section.get("title") or section.get("key") or "Statistics"
        blocks.append(f"### {title}")
        if section.get("text"):
            blocks.append(str(section["text"]))
        items = section.get("items") or []
        if not items:
            blocks.append("not available")
            continue
        rows = [
            (
                item.get("title") or item.get("id") or "",
                _value_text(item.get("value")),
                _value_text(item.get("hover")),
            )
            for item in items
            if isinstance(item, Mapping)
        ]
        blocks.append(_md_table(["Field", "Value", "Exact"], rows))
    return "\n\n".join(blocks) if blocks else "not available"


def _statement_table(data: Mapping[str, Any]) -> str:
    all_periods = data.get("periods") or []
    periods = all_periods[
        :3
    ]  # Most recent first; keeps the prompt within model limits.
    note = (
        f"Showing the 3 most recent periods of {len(all_periods)}.\n"
        if len(all_periods) > 3
        else ""
    )
    headers = ["Metric", *[str(p.get("label") or p.get("key") or "") for p in periods]]
    rows: list[list[str]] = []
    for item in data.get("rows") or []:
        values = [_value_text(value) for value in item.get("values") or []][
            : len(periods)
        ]
        values += ["not available"] * (len(headers) - 1 - len(values))
        rows.append([str(item.get("label") or item.get("id") or ""), *values])
    return note + _md_table(headers, rows)


def _forecast_block(forecast: Mapping[str, Any] | None) -> str:
    if not forecast:
        return "not available"
    parts: list[str] = []
    targets = forecast.get("targets") or {}
    parts.append(
        "Analyst price targets:\n"
        + _md_table(
            ["Metric", "Value"],
            [
                ("Low", _value_text(targets.get("low"))),
                ("Analyst price target (median)", _value_text(targets.get("median"))),
                ("Average", _value_text(targets.get("average"))),
                ("High", _value_text(targets.get("high"))),
                ("Count", _value_text(targets.get("count"))),
                ("Updated", _value_text(targets.get("updated"))),
            ],
        )
    )
    consensus = forecast.get("current_ratings") or {}
    parts.append(
        "Analyst consensus:\n"
        + _md_table(
            ["Metric", "Value"],
            [(key, _value_text(value)) for key, value in consensus.items()],
        )
    )
    estimate_rows: list[tuple[str, str, str, str, str]] = []
    for basis, metrics in (forecast.get("estimates") or {}).items():
        for metric, values in metrics.items():
            estimate_rows.append(
                (
                    str(basis),
                    str(metric),
                    _value_text(values.get("last")),
                    _value_text(values.get("this")),
                    _pct(values.get("growth")),
                )
            )
    parts.append(
        "Analyst estimates:\n"
        + _md_table(
            ["Basis", "Metric", "Last", "This", "Growth"],
            estimate_rows or [("not available", "", "", "", "")],
        )
    )
    actions = forecast.get("ratings") or []
    parts.append(
        "Recent analyst actions:\n"
        + _md_table(
            ["Date", "Firm", "Action", "Target now", "Target before", "Rating"],
            [
                (
                    _value_text(item.get("date")),
                    _value_text(item.get("firm")),
                    _value_text(item.get("action")),
                    _value_text(item.get("target_now")),
                    _value_text(item.get("target_old")),
                    _value_text(item.get("rating_new")),
                )
                for item in actions
                if isinstance(item, Mapping)
            ]
            or [("not available", "", "", "", "", "")],
        )
    )
    return "\n\n".join(parts)


def _history_block(history: Sequence[Mapping[str, Any]]) -> str:
    if len(history) < 2:
        return "not available"
    first, last = history[0], history[-1]
    start, end = _number(first.get("close")), _number(last.get("close"))
    change = ((end / start - 1.0) * 100.0) if start and end else None
    return _md_table(
        ["Metric", "Value"],
        [
            ("First date", _value_text(first.get("date"))),
            ("First close", _num(start)),
            ("Last date", _value_text(last.get("date"))),
            ("Last close", _num(end)),
            ("Change", _pct(change)),
        ],
    )


def _news_block(news: Sequence[Mapping[str, Any]]) -> str:
    if not news:
        return "not available"
    return _md_table(
        ["Headline", "Source", "When", "Summary"],
        [
            (
                _value_text(item.get("title")),
                _value_text(item.get("source")),
                _value_text(item.get("ago")),
                _value_text(item.get("summary")),
            )
            for item in news
            if isinstance(item, Mapping)
        ],
    )


def dossier_block(dossier: Dossier) -> str:
    """A compact, table-only rendering of the deterministic verdict.

    Passing checks omit their evidence strings: the number and threshold are
    enough there, while a fail or an unverifiable check keeps the reason that a
    reader needs to audit the memo.
    """
    lines = [
        "## Verdict",
        (
            f"Symbol: {dossier.symbol} | as of {dossier.as_of} | "
            f"coverage {dossier.coverage:.0%}"
        ),
        "",
        _md_table(
            ["Gate", "Status", "Summary"],
            [
                (
                    gate.label,
                    gate_status(gate.checks),
                    gate.summary,
                )
                for gate in dossier.gates
            ],
        ),
    ]
    for gate in dossier.gates:
        lines.extend(
            [
                "",
                f"### {gate.label}",
                _md_table(
                    ["id", "check", "status", "value", "threshold", "evidence"],
                    [
                        (
                            check.id,
                            check.label,
                            check.status,
                            check.value,
                            check.threshold,
                            check.evidence if check.status != "pass" else "",
                        )
                        for check in gate.checks
                    ],
                ),
            ]
        )
    lines.extend(
        [
            "",
            f"Conflicts: {'; '.join(dossier.conflicts) if dossier.conflicts else 'none'}",
            f"Red flags: {'; '.join(dossier.red_flags) if dossier.red_flags else 'none'}",
            "Provenance:\n"
            + _md_table(
                ["Source", "What", "Age"],
                [tuple(source) for source in dossier.provenance],
            ),
        ]
    )
    return "\n".join(lines)


def _unverified_section(dossier: Dossier) -> str:
    missing = [
        check
        for gate in dossier.gates
        for check in gate.checks
        if check.status == "unverified"
    ]

    def reason(check: Check) -> str:
        value = str(check.value).strip()
        if value and value.lower() not in {"n/a", "—", "unknown"}:
            return value
        return str(check.evidence or "no reason recorded")

    body = (
        "\n".join(f"- {check.id}: {reason(check)}" for check in missing)
        if missing
        else "None: every applicable check was verified."
    )
    return (
        f"{UNVERIFIED_HEADING}\n{body}\n\n"
        "In the TL;DR, name the check coverage and the single most important "
        "unknown; do not treat any item above as a fact."
    )


def symbol_report_prompt(
    symbol: str,
    *,
    row: Mapping[str, Any] | None = None,
    overview: Mapping[str, Any] | None = None,
    statistics: Sequence[Mapping[str, Any]] | None = None,
    forecast: Mapping[str, Any] | None = None,
    statements: Mapping[str, Mapping[str, Any]] | None = None,
    history: Sequence[Mapping[str, Any]] | None = None,
    news: Sequence[Mapping[str, Any]] | None = None,
    dossier: Dossier | None = None,
) -> str:
    """One symbol's cached data as the input to an investment decision memo.

    Every supplied field is included so the verdict can be checked against the
    figures; missing provider sections are named rather than silently skipped.
    A dossier, when present, leads with the deterministic verdict and forces a
    section naming everything that could not be verified.
    """
    overview = overview or {}
    statement_blocks: list[str] = []
    for key, data in (statements or {}).items():
        if not data:  # PRO-gated or failed pages carry no rows.
            continue
        statement, _, period = key.partition(" ")
        label = _STATEMENT_LABELS.get(statement, statement)
        statement_blocks.append(f"### {label} — {period}\n" + _statement_table(data))
    sections = [
        f"Symbol: {symbol}",
        "Screener row:\n"
        + _md_table(["Metric", "Value"], _symbol_row_pairs(row or {})),
        "Overview:\n"
        + _md_table(
            ["Metric", "Value"],
            [
                (label, _value_text(overview.get(key)))
                for key, label in _OVERVIEW_LABELS
            ],
        ),
        "Statistics:\n" + _statistics_block(statistics or []),
        "Forecast:\n" + _forecast_block(forecast),
        "Financial statements:\n"
        + ("\n\n".join(statement_blocks) if statement_blocks else "not available"),
        "Price history:\n" + _history_block(history or []),
        "Recent news:\n"
        + _news_block(news if news is not None else overview.get("news") or []),
    ]
    if dossier is not None:
        sections.insert(0, dossier_block(dossier))
        skeleton = SYMBOL_REPORT_SECTIONS.replace(
            "## TL;DR\n", _unverified_section(dossier) + "\n\n## TL;DR\n"
        )
    else:
        skeleton = SYMBOL_REPORT_SECTIONS
    return skeleton + "\n\n".join(sections)


def request_report(
    prompt: str,
    *,
    api_key: str,
    model: str = REPORT_MODEL,
    client: OpenRouter | None = None,
    system_instruction: str = SYSTEM_INSTRUCTION,
    max_tokens: int = 1024,
    reasoning: dict[str, Any] | None = None,
) -> str:
    """Send `prompt` to OpenRouter and return the reply text, or "" when absent.

    The only network call in the module, and only made when the user opts in.
    An injected `client` is used as-is and never closed; with no `client` one is
    built from `api_key`. Errors are not caught -- the caller decides how to
    surface them. The symbol report overrides the instruction and token budget.
    """
    messages: list[ChatSystemMessageTypedDict | ChatUserMessageTypedDict] = [
        {"role": "system", "content": system_instruction},
        {"role": "user", "content": prompt},
    ]
    send_kwargs: dict[str, Any] = {
        "messages": messages,
        "model": model,
        "temperature": 0.4,
        "max_tokens": max_tokens,
        "stream": False,
    }
    if reasoning is not None:
        send_kwargs["reasoning"] = reasoning
    owned = client if client is not None else OpenRouter(api_key=api_key)
    result = owned.chat.send(**send_kwargs)
    if not result.choices:
        return ""
    content = result.choices[0].message.content
    if not isinstance(content, str):
        return ""
    return content


def explain_error(exc: Exception) -> str:
    """Turn an OpenRouter failure into a short, actionable message."""
    if isinstance(exc, errors.OpenRouterError):
        code = exc.status_code
        if code in (500, 502, 503, 504, 529):
            return (
                "OpenRouter is busy right now — the free models see the "
                "heaviest spikes in demand, usually temporary. Try again in "
                "a moment."
            )
        if code == 429:
            return (
                "OpenRouter's rate limit was reached. Free models have the "
                "tightest limits; try again in a moment."
            )
        if code == 401:
            return "OpenRouter rejected the API key. Check OPENROUTER_API_KEY."
        if code == 403:
            return (
                "OpenRouter says this API key lacks permission. Check "
                "OPENROUTER_API_KEY."
            )
        if code in (400, 402, 404):
            return (
                "OpenRouter could not serve this request with the configured "
                "model. Check OPENROUTER_MODEL."
            )
        return f"OpenRouter returned HTTP {code}."
    if isinstance(exc, httpx.HTTPError):
        return (
            "Could not reach OpenRouter — check the network connection and try again."
        )
    return "Could not reach OpenRouter — check the network connection and try again."
