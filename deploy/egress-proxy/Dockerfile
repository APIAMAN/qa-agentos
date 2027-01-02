# The egress proxy of the test runners. Holds only what it needs: no API code, drivers or keys.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/app

COPY deploy/egress-proxy/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --no-deps --only-binary :all: -r /tmp/requirements.txt && rm /tmp/requirements.txt

COPY apps/api/src/qa_agentos/__init__.py /app/qa_agentos/__init__.py
COPY apps/api/src/qa_agentos/execution_contracts /app/qa_agentos/execution_contracts
COPY apps/api/src/qa_agentos/egress /app/qa_agentos/egress

USER 65534:65534
EXPOSE 3128
HEALTHCHECK --interval=10s --timeout=3s --start-period=5s \
    CMD ["python", "-c", "import urllib.request as u; u.build_opener(u.ProxyHandler({})).open('http://127.0.0.1:3128/health', timeout=2)"]
CMD ["python", "-m", "qa_agentos.egress"]
