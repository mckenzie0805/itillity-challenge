# syntax=docker/dockerfile:1.7
# Itility Ops Center — single image: Streamlit + LangGraph backend in-process.
FROM python:3.12-slim AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# System deps: curl for the healthcheck, build-essential just in case a wheel
# needs compiling.
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl build-essential \
    && rm -rf /var/lib/apt/lists/*

# Install Python deps in two layers (more cacheable).
COPY backend/requirements.txt /tmp/backend-requirements.txt
COPY frontend/requirements.txt /tmp/frontend-requirements.txt
RUN pip install -r /tmp/backend-requirements.txt -r /tmp/frontend-requirements.txt

# App code.
COPY backend/ /app/backend/
COPY frontend/ /app/frontend/
COPY .streamlit/ /app/.streamlit/
# Data dir is bind-mounted at runtime; create the placeholder so paths resolve
# during cold-start before the volume mount.
RUN mkdir -p /app/data

# Run as non-root.
RUN useradd --create-home --shell /bin/bash app && chown -R app:app /app
USER app

EXPOSE 8501

# Streamlit listens on 0.0.0.0 inside the container; binding port 8501 maps to
# the host via docker-compose.
CMD ["streamlit", "run", "frontend/streamlit_app.py", \
     "--server.port=8501", "--server.address=0.0.0.0", \
     "--browser.gatherUsageStats=false"]
