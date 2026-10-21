# ---- Base Image ----
FROM python:3.11-slim

# ---- Install Chromium + dependencies ----
RUN apt-get update && apt-get install -y --no-install-recommends \
    chromium \
    fonts-liberation \
    fonts-noto \
    fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*

# ---- Set working directory ----
WORKDIR /app

# ---- Copy requirements first (for Docker layer caching) ----
COPY backend/requirements.txt ./backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt

# ---- Copy the rest of the project ----
COPY backend/ ./backend/
COPY frontend/ ./frontend/

# ---- Expose port ----
EXPOSE 10000

# ---- Start with Gunicorn ----
# One worker only: each conversion spawns a Chromium tree that peaks around
# 0.7 GB, so two workers can exceed the container memory cap. --timeout must
# stay above CHROME_TIMEOUT in app.py or gunicorn kills the request first.
# Shell form so ${PORT} is expanded, keeping the image portable.
CMD ["sh", "-c", "gunicorn --chdir backend app:app --bind 0.0.0.0:${PORT:-10000} --workers 1 --timeout 180"]
