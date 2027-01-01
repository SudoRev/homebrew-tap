FROM python:3.11-slim

WORKDIR /app

# Install dependencies first (cache layer)
COPY pyproject.toml .
RUN pip install --no-cache-dir ".[dev]"

# Copy source. No tests: the Homebrew copy ships without them, and make mounts them.
COPY src/ src/

# Re-install with source
RUN pip install --no-cache-dir ".[dev]"

ENTRYPOINT ["sudojira"]
