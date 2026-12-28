ARG PYTHON=python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76
FROM ${PYTHON} AS build
COPY docker/cards.txt .
RUN python -m pip install --no-cache-dir --disable-pip-version-check --only-binary=:all: \
    --require-hashes --prefix=/runtime -r cards.txt

FROM ${PYTHON}
WORKDIR /app
COPY --from=build /runtime /usr/local
COPY scripts/card_service.py scripts/card.py scripts/vcard.py scripts/avatar.py scripts/qr.py ./
COPY scripts/fonts/ttf/ fonts/ttf/
COPY scripts/fonts/LICENSE.md fonts/
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/nonexistent
USER 10001:10001
EXPOSE 8080
HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import http.client as h; c=h.HTTPConnection('127.0.0.1',8080,timeout=2); c.request('GET','/ready'); exit(c.getresponse().status != 200)"]
# One worker gives per-pod backpressure and metrics. Scale by adding pods.
CMD ["gunicorn", "--bind=0.0.0.0:8080", "--no-control-socket", "--workers=1", "--threads=4", "--worker-tmp-dir=/tmp", "--graceful-timeout=20", "card_service:application"]
