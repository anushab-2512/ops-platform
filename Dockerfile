# Railway-only production image (local Windows development does NOT use Docker).
# Stage 1: build the React dashboard with same-origin relative API URLs.
FROM node:20-alpine AS frontend-builder
WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
# "/" strips trailing slash in client.js to produce same-origin relative paths
# (and works identically across Linux/Docker and Windows shells).
ENV VITE_API_URL="/"
RUN npm run build

# Stage 2: slim Python runtime with backend, workers, notifier, simulator, and built UI.
FROM python:3.13-slim AS runtime
WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SERVE_FRONTEND=true \
    FRONTEND_DIST_DIR=frontend/dist \
    NOTIFIER_ADMIN_PROXY_ENABLED=true \
    APP_ENV=railway

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY alembic.ini ./
COPY backend/ ./backend/
COPY notifier/ ./notifier/
COPY simulator/ ./simulator/
COPY scripts/ ./scripts/
COPY --from=frontend-builder /build/frontend/dist ./frontend/dist

# Ensure the simulator buffer directory exists inside the image.
RUN mkdir -p /app/simulator/buffer

CMD ["python", "scripts/run_railway.py"]
