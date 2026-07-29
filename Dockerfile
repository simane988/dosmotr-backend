FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

WORKDIR /srv

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app/ ./app/

# Written to by the image cache, so the process has to own it before it drops root.
RUN mkdir -p /var/cache/dosmotr/img \
    && useradd --system --uid 10001 dosmotr \
    && chown -R dosmotr /var/cache/dosmotr
USER dosmotr

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s \
    CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8080/healthz')" || exit 1

# One worker on purpose: the JSON cache and the rate-limit buckets live in the
# process, so a second worker would halve the hit rate and double the limits.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--proxy-headers", "--no-server-header"]
