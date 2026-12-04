"""External company-page URLs shown by the screener."""

from urllib.parse import quote


def _encoded_symbol(symbol: str) -> str:
    return quote(symbol.strip().upper(), safe="")


def stockanalysis_url(symbol: str) -> str:
    """Build the StockAnalysis overview URL for a ticker."""
    ticker = _encoded_symbol(symbol).lower()
    return f"https://stockanalysis.com/stocks/{ticker}/"


def gurufocus_url(symbol: str) -> str:
    """Build the GuruFocus earnings DCF page URL for a ticker."""
    ticker = _encoded_symbol(symbol)
    return f"https://www.gurufocus.com/term/intrinsic-value-dcf-earnings-based/{ticker}"
