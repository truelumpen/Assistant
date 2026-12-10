# A user's cloud computer: Chromium (driven by Playwright) and a shell.
FROM python:3.12-slim

# Browsers go to a shared folder, readable by the unprivileged user below.
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

# Everyday command-line tools (and libatomic, which Playwright's driver needs),
# then the full Chromium (run headless) and the libraries it needs. Not the
# smaller "headless shell": sites see it as a bot and CAPTCHAs never end.
COPY requirements.txt /tmp/requirements.txt
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl git ca-certificates fonts-noto-color-emoji libatomic1 \
    && pip install --no-cache-dir -r /tmp/requirements.txt \
    && playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/*

# Everything runs as an ordinary user. Its home is kept between sessions (a volume).
RUN useradd --create-home --uid 1000 sandbox
WORKDIR /opt/computer
COPY daemon.py shell.py ./

USER sandbox
WORKDIR /home/sandbox
EXPOSE 8000
CMD ["uvicorn", "--app-dir", "/opt/computer", "daemon:app", "--host", "0.0.0.0", "--port", "8000"]
