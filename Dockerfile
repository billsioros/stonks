FROM python:3.12-slim

# Install uv
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

# Set working directory
WORKDIR /app

# Copy dependency files
COPY pyproject.toml uv.lock ./

# Install dependencies only (cache this layer)
RUN uv sync --frozen --no-dev --no-install-project

# Copy source code and the Streamlit theme
COPY src ./src
COPY .streamlit ./.streamlit
COPY README.md ./

# Install the project itself
RUN uv sync --frozen --no-dev

# GuruFocus term pages render their estimates in the browser.
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
# Playwright's node launcher needs libatomic before `install --with-deps` can run.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libatomic1 \
    && rm -rf /var/lib/apt/lists/*
# Call the venv binary directly so `uv run` does not re-add the dev dependency group.
RUN .venv/bin/playwright install --with-deps chromium

# Create data directory
RUN mkdir -p data/cache

# Environment variables
ENV PYTHONUNBUFFERED=1
ENV STREAMLIT_SERVER_PORT=8501
ENV STREAMLIT_SERVER_ADDRESS=0.0.0.0
ENV PATH="/app/.venv/bin:$PATH"

# Default command
CMD ["streamlit", "run", "src/stonks/app.py"]
