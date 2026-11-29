# Nightly NeTEx-NL validation: mirrors data.ndovloket.nl, validates it, writes an HTML report.
FROM python:3.13-slim-bookworm

# lxml ships manylinux wheels, so no build toolchain is needed; tzdata lets RUN_AT mean local time.
RUN apt-get update \
 && apt-get install -y --no-install-recommends tzdata ca-certificates \
 && rm -rf /var/lib/apt/lists/*

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    TZ=Europe/Amsterdam \
    DATA_DIR=/data \
    OUT_DIR=/reports \
    RUN_AT=03:00

WORKDIR /app
COPY pyproject.toml README.md ./
COPY netex_nl_validator ./netex_nl_validator
RUN pip install --no-cache-dir .

COPY docker/entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod +x /usr/local/bin/entrypoint.sh \
 && useradd --create-home --uid 10001 validator \
 && mkdir -p /data /data-reference /reports \
 && chown -R validator /data /data-reference /reports
USER validator

VOLUME ["/data", "/reports"]
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
# "schedule" waits until RUN_AT each night; "once" validates and exits (for an external scheduler).
CMD ["schedule"]
