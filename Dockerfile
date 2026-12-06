# syntax=docker/dockerfile:1

FROM python:3.11-slim AS builder

WORKDIR /build

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# Cache dependency layer separately from application source
COPY pyproject.toml requirements.lock ./
RUN pip install --upgrade pip \
    && pip install -r requirements.lock

COPY src ./src
RUN pip install --no-deps . \
    && cp src/vaudit/store/*.sql /opt/venv/lib/python3.11/site-packages/vaudit/store/


FROM python:3.11-slim AS runtime

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONPATH=/app/src:/app \
    JUDGE_PROVIDER=stub \
    VAUDIT_SEED=42 \
    VAUDIT_OUT=/app/out

COPY --from=builder /opt/venv /opt/venv
COPY pyproject.toml ./
COPY src ./src
COPY config ./config
COPY dashboard ./dashboard
COPY data/golden ./data/golden
COPY scripts ./scripts
COPY tests ./tests

RUN mkdir -p /app/data /app/out

CMD ["vaudit", "demo"]
