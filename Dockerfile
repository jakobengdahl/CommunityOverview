# =============================================================================
# CommunityOverview - Production Dockerfile
# =============================================================================
# Multi-stage build for optimal image size and security
# Compatible with: Docker, Podman, Cloud Run, App Platform, Fly.io, etc.
# =============================================================================

# -----------------------------------------------------------------------------
# Stage 1: Frontend Builder
# -----------------------------------------------------------------------------
FROM node:20-alpine@sha256:fb4cd12c85ee03686f6af5362a0b0d56d50c58a04632e6c0fb8363f609372293 AS builder

WORKDIR /app

# Copy package files first for better layer caching
COPY package.json package-lock.json ./

# Copy source code for workspaces
COPY packages ./packages
COPY frontend ./frontend

# Install dependencies. Scoped to the two workspaces this stage actually
# builds (plus their local "packages/*" dependency, which npm workspaces
# resolves automatically): frontend/xr is a WebXR spike workspace whose
# ~120 MB of deps (three, @react-three/*, the @iwer/* emulator) never reach
# the runtime image, so installing them here is pure build-time waste.
RUN npm ci --ignore-scripts --workspace @community-graph/web --workspace @community-graph/widget --include-workspace-root

# Build web and widget. BUILD_SHA is shown next to the version in Settings.
ARG BUILD_SHA=
ENV BUILD_SHA=${BUILD_SHA}
RUN npm run build:web && npm run build:widget

# Keep installed production package metadata: minified bundles alone cannot
# identify all npm dependencies for the release SBOM. Do not copy module code.
RUN npm ls --all --omit=dev --parseable \
      --workspace @community-graph/web --workspace @community-graph/widget \
      --include-workspace-root > /tmp/frontend-packages \
    && mkdir -p /frontend-dependencies \
    && while IFS= read -r package_dir; do \
         destination="/frontend-dependencies${package_dir#/app}"; \
         mkdir -p "$destination" \
           && cp "$package_dir/package.json" "$destination/package.json" || exit 1; \
       done < /tmp/frontend-packages

# -----------------------------------------------------------------------------
# Stage 2: Python Runtime
# -----------------------------------------------------------------------------
FROM python:3.15-slim@sha256:614f36057c9e5cc2d5e0f537d9e6986170e27bc010d05aefe969ab3e11da9f5f

# Labels for container metadata (OCI standard)
LABEL org.opencontainers.image.title="CommunityOverview"
LABEL org.opencontainers.image.description="Community Knowledge Graph with MCP support"
LABEL org.opencontainers.image.source="https://github.com/jakobengdahl/CommunityOverview"
LABEL org.opencontainers.image.licenses="MIT"

WORKDIR /app

# Install system dependencies
# curl: for healthchecks
# build-essential: for some Python packages that need compilation
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    curl \
    && rm -rf /var/lib/apt/lists/* \
    && apt-get clean

# Create non-root user for security
# Using UID 1000 for compatibility with most systems
RUN groupadd --gid 1000 appgroup \
    && useradd --uid 1000 --gid appgroup --shell /bin/bash --create-home appuser

# Copy backend requirements and install dependencies.
# The base requirements run the full app (semantic search included). The ML
# extras (torch + sentence-transformers) add embedding *generation* and are
# installed by default; set --build-arg INSTALL_ML=false for a lighter image
# that relies on pre-computed embeddings only.
ARG INSTALL_ML=true
COPY backend/requirements.txt backend/requirements.txt
COPY backend/requirements-ml.txt backend/requirements-ml.txt
RUN pip install --no-cache-dir -r backend/requirements.txt \
    && if [ "$INSTALL_ML" = "true" ]; then \
         pip install --no-cache-dir -r backend/requirements-ml.txt; \
       fi

# Copy backend code and config
COPY backend ./backend
COPY --from=builder /app/frontend/web/dist/signin ./backend/api_host/signin_assets
COPY config ./config

# Copy built frontend assets from builder stage
COPY --from=builder /app/frontend/web/dist ./static/web
COPY --from=builder /app/frontend/widget/dist ./static/widget
COPY --from=builder /frontend-dependencies /usr/share/communityoverview/frontend-dependencies

# Create data directory and set permissions
RUN mkdir -p /data \
    && chown -R appuser:appgroup /app /data

# Environment Variables
ENV PYTHONPATH=/app \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    WEB_STATIC_PATH=/app/static/web \
    WIDGET_STATIC_PATH=/app/static/widget \
    GRAPH_FILE=/data/graph.json \
    PORT=8000 \
    HOST=0.0.0.0

# Switch to non-root user
USER appuser

# Expose port
EXPOSE 8000

# Health check
HEALTHCHECK --interval=30s --timeout=10s --start-period=40s --retries=3 \
    CMD curl -f http://localhost:${PORT:-8000}/health || exit 1

# Start server
CMD ["python", "-c", "from backend.api_host.server import main; main()"]
