# Assistant: the web app. Ollama runs separately on the host.
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim

WORKDIR /app

# Dependencies first: Docker reuses this layer as long as these two files don't change.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev
ENV PATH="/app/.venv/bin:$PATH"

COPY app ./app
COPY static ./static
COPY bridge ./bridge
COPY evals ./evals

# Listens on localhost only: Cloudflare Tunnel on the same machine is the one way in.
CMD ["uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8100"]
