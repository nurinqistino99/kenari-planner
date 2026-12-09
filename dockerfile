# Kenari planner service: live planner + planner screens + API in one Flask process.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DASHBOARD_HOST=0.0.0.0 \
    DASHBOARD_PORT=8050 \
    SERVICE_RUN_PLANNER=1 \
    PLANNER_DB=/data/planner.db \
    HISTORY_DIR=/history

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY planner/ planner/
COPY dashboard/ dashboard/
COPY tools/ tools/
COPY run.py live.py dashboard.py ./

# run as a normal user, not root; /data holds the SQLite database (a Docker volume)
RUN useradd --create-home appuser && mkdir -p /data && chown appuser /data
USER appuser

EXPOSE 8050
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8050/health', timeout=4)"

# ONE process on purpose: the planner keeps its state in this process (see README, Phase 7)
CMD ["python", "dashboard.py"]