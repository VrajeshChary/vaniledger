FROM python:3.12-slim AS dependencies
WORKDIR /build
COPY requirements.txt .
RUN python -m venv /opt/venv && /opt/venv/bin/pip install --no-cache-dir -r requirements.txt

FROM python:3.12-slim
ENV PATH="/opt/venv/bin:$PATH" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 VANILEDGER_DB=/data/ledger.sqlite3 PORT=8080
WORKDIR /app
RUN groupadd --gid 10001 vaniledger && useradd --uid 10001 --gid 10001 --no-create-home vaniledger \
    && mkdir /data && chown 10001:10001 /data
COPY --from=dependencies /opt/venv /opt/venv
COPY app.py ledger.py voice.py cloud_ledger.py cloud_identity.py .
COPY templates templates
COPY static static
USER 10001:10001
EXPOSE 8080
CMD ["sh", "-c", "exec gunicorn --workers 2 --threads 4 --timeout 110 --bind 0.0.0.0:${PORT} app:app"]
