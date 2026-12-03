#!/usr/bin/env bash
set -e

# Start FastAPI Webhook Gateway in the background
uvicorn app.main:app --host 0.0.0.0 --port 8000 &

# Wait briefly for FastAPI health check
for i in $(seq 1 15); do
  if python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=1)" >/dev/null 2>&1; then
    break
  fi
  sleep 1
done

# Start Streamlit Control Center on the platform-assigned PORT (default 8501)
exec streamlit run dashboard.py --server.port "${PORT:-8501}" --server.address 0.0.0.0
