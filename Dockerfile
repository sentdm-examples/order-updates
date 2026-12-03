FROM python:3.15-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PORT=8000
WORKDIR /app
COPY pyproject.toml README.md ./
COPY order_updates ./order_updates
RUN pip install . \
    && useradd --system --uid 10001 --home-dir /app app \
    && mkdir -p /app/data
COPY docker-entrypoint.sh ./
RUN chmod +x docker-entrypoint.sh
VOLUME /app/data
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
    CMD python -c "import os, urllib.request; urllib.request.urlopen('http://localhost:' + os.environ.get('PORT', '8000') + '/healthz', timeout=4)"
ENTRYPOINT ["./docker-entrypoint.sh"]
CMD ["sh", "-c", "exec uvicorn order_updates.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers"]
