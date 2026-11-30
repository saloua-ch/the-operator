# The Operator as a web service (e.g. Render). Locally you do not need this: python install.py && python run.py
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    OPERATOR_HOSTED=1 \
    BROWSER_HEADLESS=true \
    BROWSER_USE=off

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY . .

EXPOSE 8000
CMD ["sh", "start.sh"]
