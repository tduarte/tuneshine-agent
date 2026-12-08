# syntax=docker/dockerfile:1
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# ffmpeg converts uploaded videos into short Tuneshine clips.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY agent.py web.py ./
COPY assets ./assets
COPY web ./web

EXPOSE 8765

# 568 is the TrueNAS "apps" user, which can read tinysecret's files.
USER 568:568

LABEL org.opencontainers.image.title="tuneshine-agent" \
      org.opencontainers.image.description="Busy light, idle art, a plant reminder and a small web app for a Tuneshine; music artwork always wins" \
      org.opencontainers.image.source="https://github.com/tduarte/tuneshine-agent" \
      org.opencontainers.image.licenses="MIT"

CMD ["python", "agent.py"]
