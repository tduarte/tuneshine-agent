# syntax=docker/dockerfile:1
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY agent.py .
COPY assets ./assets

# 568 is the TrueNAS "apps" user, which can read tinysecret's files.
USER 568:568

LABEL org.opencontainers.image.title="tuneshine-agent" \
      org.opencontainers.image.description="Shows a busy animation on a Tuneshine while your work calendar has a meeting; music artwork always wins" \
      org.opencontainers.image.source="https://github.com/tduarte/tuneshine-agent" \
      org.opencontainers.image.licenses="MIT"

CMD ["python", "agent.py"]
