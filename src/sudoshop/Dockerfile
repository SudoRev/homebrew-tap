FROM python:3.11-slim

WORKDIR /app

# The wrappers look for this: the image stops Claude from changing a real store without a yes (client.py).
# 2: a container that is not told who runs it counts as Claude; the wrappers pass an empty CLAUDECODE for a person.
LABEL com.sudorev.store-lock="2"
ENV CLAUDECODE=1

# Install dependencies first (cache layer)
COPY pyproject.toml .
RUN pip install --no-cache-dir ".[dev]"

# Copy source. No tests: the Homebrew copy ships without them, and make mounts them.
COPY src/ src/

# Re-install with source
RUN pip install --no-cache-dir ".[dev]"

ENTRYPOINT ["sudoshop"]
