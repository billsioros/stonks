<h1 align="center">📈 Stonks Screener 💰</h1>

<p align="center"><em>A local-first stock screener dashboard powered by StockAnalysis.com 🔗</em></p>

<p align="center">
    <a href="https://github.com/billsioros/stonks/actions/workflows/ci.yml">
        <img src="https://github.com/billsioros/stonks/actions/workflows/ci.yml/badge.svg" alt="CI" />
    </a>
    <a href="https://github.com/billsioros/stonks/actions/workflows/cd.yml">
        <img src="https://github.com/billsioros/stonks/actions/workflows/cd.yml/badge.svg" alt="CD" />
    </a>
</p>
<br>

> **The Story**: It all started when I found myself constantly hitting refresh on [StockAnalysis.com](https://stockanalysis.com/stocks/screener/), wishing I had a local-first, lightning-fast version of their legendary screener. I wanted the same depth of data, the same "Quality" filters, and the same sleek experience—but without the subscription walls or browser lag. So, I built **Stonks**: a high-performance local screener that mirrors the powerful filters of the web's best tools, powered by a persistent local database and a background worker that keeps the data fresh while I focus on finding the next 10-bagger.

<br>

## :rocket: Features

- 📊 **Dynamic Screener** — Filter, sort, and paginate through thousands of stocks.
- 🎯 **Advanced Filtering** — P/E, ROE, Market Cap, Growth, and 20+ other fundamental metrics.
- 📋 **Smarter Views** — Switch between Valuation, Profitability, Growth, and Financial Health presets.
- 🌟 **One-Click Screens** — Quality Compounders, Dividend Champions, Growth Machines, and more.
- ⭐ **Persistent Watchlist** — Track your favorite symbols across sessions (SQLite backed).
- 💾 **Saved Configurations** — Save your complex filter setups for later use.
- 🔍 **Symbol Detail Pages** — Click any screener or watchlist row for an in-app page with Overview, Financials (annual and quarterly statements), Statistics, Metrics, and Forecast, fetched live from StockAnalysis and cached per symbol.
- 🔔 **Watchlist Alerts** — The worker flags watched symbols that get cheap, drop or jump sharply, or hit the news, and the app shows them in a banner plus a badge on the Watchlist tab. Watchlist-only headlines are buffered for 72 hours and shown once the stock moves 5% on the day; portfolio headlines appear immediately.
- 🧪 **Portfolio Backtest** — Allocate a handful of tickers by percentage or fixed sums, add recurring contributions on a chosen cadence, and let holdings rebalance or drift. See CAGR, money-weighted return when contributions are active, volatility, max drawdown, best/worst year and a growth curve over up to ten years of adjusted monthly closes. Amounts are used as-is with no currency conversion. Portfolio Visualizer is linked for deeper analysis.
- 🛡️ **Reference-Site Cross-Checks** — Every twelve hours the worker re-runs the reference implementations (the 36-symbol StockAnalysis default screen, HedgeFollow's largest buys, the GuruFocus DCF/Lynch models and a Portfolio Visualizer 60/40 backtest) and shows a banner naming any platform that diverged, with the numbers.
- 🧠 **Internal Fair-Value Ranges** — The screener shows low-to-high fair-value and upside endpoints from fresh internal estimates. The lower bound drives valuation ranking and alerts. GuruFocus and ValueInvesting pages are stored as dated provider checks and never supply or widen internal values. The detail page shows each internal model, its input date/version, provider value, variance, and check status. Models without adequate inputs are marked unavailable. Set `BUSINESSQUANT_API_KEY` to pilot independent annual revenue estimates; requests are capped at 30 per UTC day and the free-plan data is for internal analysis only. GuruFocus fetches read the Jina reader and fall back to ValueInvesting pages; the pinned `cloudscraper` session is opt-in with `GURUFOCUS_DIRECT_SCRAPER=1` because a Cloudflare challenge can hang it indefinitely. Requests remain paced by `GURUFOCUS_REQUEST_PACING_SECONDS` (default 1s).
- 📥 **Export Ready** — Download your results or watchlist to CSV.

## Fair-Value Calculations and Interpretation

The background worker refreshes fundamentals and internal estimates during each successful data sync. Each model result is stored separately with its model version, currency, input snapshot, input date, and calculation time. Estimates older than seven days are excluded from the screener ranges.

The screener shows the lowest and highest eligible internal estimates as `low – high`. It prints both endpoints even when they are equal; equal endpoints mean the available estimates match or only one distinct estimate is available. The upside range converts both endpoints against the same current share price:

```text
upside (%) = (fair value / current share price - 1) × 100
```

These ranges show model spread, not a statistical confidence interval. Valuation ranking and alerts use the low fair-value and low-upside endpoints. When no fresh estimate has sufficient inputs, the screener shows `Unavailable`.

### GuruFocus-style earnings DCF

This is an earnings-based DCF proxy, not a free-cash-flow DCF. It starts with trailing twelve-month EPS and uses 10-year EPS growth when available. If that field is missing, it falls back to 5-year EPS growth; the selected rate and period are recorded with the estimate. The growth assumption is bounded to 5–20%.

The model projects EPS growth for ten years, then grows the year-ten earnings by 4% annually for a further ten years. It discounts the projected earnings at:

```text
min(max(ceil(10-year Treasury yield) + 6%, 6%), 20%)
```

If the Treasury yield cannot be fetched, the discount rate is 10%. Non-positive EPS or missing growth produces no estimate.

The separate ValueInvesting Growth Exit 5Y DCF is currently unavailable: the calculation needs a complete independent five-year revenue forecast and exit assumptions, which the app does not yet have. Business Quant forecasts are an optional input pilot: the worker makes at most 30 requests per UTC day when `BUSINESSQUANT_API_KEY` is configured, and free-plan data is intended for internal analysis only. Forecasts that do not cover the required horizon are not extended with invented values.

### Peter Lynch-style estimates

Both variants calculate `trailing EPS × growth rate (%)`, with growth floored at 5% and capped at 25%:

- **GuruFocus-style Lynch:** uses five-year EBITDA growth except for banks, which use five-year net-income growth.
- **ValueInvesting-style Lynch:** uses five-year net-income growth.

The estimate is unavailable when EPS is non-positive or the required growth input is missing or below 5%. When both variants use the same input, such as for banks, their estimates can be identical and the displayed endpoints will match.

### Provider checks and limitations

Published GuruFocus and ValueInvesting values are kept in a separate verification table. The app records the published value, observation time, variance, and status; a provider value never becomes an internal estimate or widens a range. Checks older than seven days are marked stale. Provider comparisons are currently considered comparable only for USD rows; other currencies are marked not comparable.

These calculations depend on the accuracy and definitions of the underlying feeds. Growth inputs can be missing, and different providers may calculate EPS or growth differently. The DCF fallback uses a five-year rate when the preferred ten-year rate is absent, which changes the input horizon. Both models impose growth bounds, and the DCF is especially sensitive to its growth, discount-rate, and terminal-growth assumptions. Equal endpoints do not imply low uncertainty, and a displayed value should not be read as a forecast or guaranteed price.

## 🛠️ Getting Started

### Prerequisites

- [Docker](https://www.docker.com/) & [Docker Compose](https://docs.docker.com/compose/)
- No API key required — data comes from StockAnalysis.com

### Running with Docker

1. **Build and start the services**:

   ```shell
   docker compose up -d --build
   ```

2. **Access the Dashboard**:
   Open [http://localhost:8501](http://localhost:8501) in your browser.

## 💻 Local Development

### Installation

We use [uv](https://docs.astral.sh/uv/) for lightning-fast dependency management:

```bash
uv sync --all-groups
```

### Running the App

```bash
uv run poe app
```

### Running Tests

```bash
uv run poe test      # Run full suite
uv run poe coverage  # Run with coverage report
```

## 🏗️ Architecture

```
src/stonks/
├── app.py          # Dashboard UI (Streamlit)
├── config.py       # Settings and column definitions
├── presets.py      # One-click screens
├── store.py        # SQLite persistence, filtering, sorting
├── stockanalysis.py # Bulk screener data provider
├── backtest.py     # Portfolio backtesting over monthly closes
├── backtest_view.py # Backtest tab UI
├── sanity.py       # Cross-checks against the reference sites
└── worker.py       # Background sync service
```

## 📄 License

This project is licensed under the MIT License.
