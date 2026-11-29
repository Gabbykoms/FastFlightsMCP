# The hosted FastFlightsMCP server. Built from this checkout, so what is deployed is exactly the
# commit that was tested. Secrets (SEARCHAPI_API_KEY, FASTFLIGHTS_CALLER_TOKENS) and the public hostname
# (FASTFLIGHTS_ALLOWED_HOSTS) are supplied by the platform when the container starts, never baked in.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    FASTFLIGHTS_HOST=0.0.0.0

WORKDIR /app
COPY pyproject.toml LICENSE PYPI.md ./
COPY src ./src
RUN pip install . && rm -rf /app/src /app/build

RUN useradd --system --no-create-home --shell /usr/sbin/nologin fastflights
USER fastflights

CMD ["fastflights-mcp", "--http"]
