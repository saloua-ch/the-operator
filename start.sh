#!/bin/sh
# Start command for a server (Docker / Render). Locally, use: python run.py
# Runs the test job board (sandbox, inside the container only) and the web app on the port the host gives ($PORT).
set -e
PORT="${PORT:-8000}"
python -m uvicorn sandbox.jobboard:app --host 127.0.0.1 --port 8100 --log-level warning &
exec python -m uvicorn app.server:app --host 0.0.0.0 --port "$PORT" --proxy-headers --forwarded-allow-ips="*"
