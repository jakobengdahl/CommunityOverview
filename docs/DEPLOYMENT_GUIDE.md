# Deployment Guide

> Provider-agnostic guide for deploying CommunityOverview

---

## Contents

1. [Overview](#1-overview)
2. [Prerequisites](#2-prerequisites)
3. [Local Deployment (Docker)](#3-local-deployment-docker)
4. [Cloud Deployment](#4-cloud-deployment)
   - [Google Cloud Run](#41-google-cloud-run)
   - [DigitalOcean App Platform](#42-digitalocean-app-platform)
   - [Fly.io](#43-flyio)
   - [Railway](#44-railway)
   - [AWS (ECS/Fargate)](#45-aws-ecsfargate)
5. [CI/CD Pipeline](#5-cicd-pipeline)
6. [Updates & Maintenance](#6-updates--maintenance)
7. [Troubleshooting](#7-troubleshooting)

---

## 1. Overview

CommunityOverview is packaged as a Docker container that can run on any platform that supports containers:

```
┌─────────────────────────────────────────────────┐
│  Docker Image (ghcr.io/owner/communityoverview)  │
│  ├── Frontend (React)                           │
│  ├── Backend (FastAPI/Python)                   │
│  └── MCP Server                                 │
└─────────────────────────────────────────────────┘
                      │
        ┌─────────────┼─────────────┐
        ▼             ▼             ▼
  ┌──────────┐ ┌──────────┐ ┌──────────┐
  │  Docker  │ │  Cloud   │ │   K8s    │
  │  Compose │ │   Run    │ │  Cluster │
  └──────────┘ └──────────┘ └──────────┘
```

### Architecture

| Component | Description |
|-----------|-------------|
| **Frontend** | React SPA served by FastAPI |
| **Backend** | FastAPI with REST API + SSE |
| **MCP Server** | Model Context Protocol for AI integrations |
| **Data** | JSON file (graph.json) with file locking |

### Requirements

- **RAM:** Minimum 512 MB, recommended 2 GB
- **CPU:** 1 vCPU minimum
- **Disk:** 1 GB for application + data
- **Port:** 8000 (configurable)

### User-function temporary storage

The hardened-subprocess user-function runner creates private run directories
under Python's temporary directory (selected by `TMPDIR` at application startup).
Its supervisor checks work-directory usage every 100 ms and after termination,
with defaults of 256 MiB and 10,000 entries per run. Exceeding either quota
terminates the run with `disk_exceeded`. Integrations can lower these defaults
through `HardenedSubprocessRunner(max_disk_bytes=..., max_disk_files=...)`;
the constructor rejects zero, negative, non-integer or above-maximum values
before any run starts. The per-file 16 MiB `RLIMIT_FSIZE` limit also applies.

Polling is best-effort: a function can overshoot between scans. Transient
files closed between scans, memory-mapped files, FIFO or pipe transfers, and
directories renamed or moved while a scan runs may escape accounting; unlinked
regular files the run still holds open are counted once per inode. As defence in depth,
put the temporary directory on storage with an enforced container/host limit:
an ephemeral-storage limit where the platform enforces one, a filesystem quota,
or a size-capped tmpfs with an inode limit. For a container allowing one run at
a time, a dedicated 512 MiB tmpfs with 20,000 inodes is a starting budget;
allow space for function source files and other temporary files too. Size the
shared cap for the allowed number of concurrent runs and leave capacity for
application data and logs. Tmpfs consumes memory, so include it in the container's
memory budget. Use `isolation_minimum: full` when confinement to the private
directory is required; at degraded isolation a function may write elsewhere.

### ARD discovery manifest

An instance can announce its MCP server to crawlers and agent hosts with an
[ARD](design/ard-discovery.md) manifest at `/.well-known/ard.json`. It is off
by default. To turn it on, put a `discovery_config.json` next to the
`schema_config.json` the container uses (the directory of `SCHEMA_FILE`, for
example `/app/config/default/` with the shipped compose files, or the tenant
config directory); the keys are in
[PROFILES.md](PROFILES.md#ard-discovery-discovery_configjson). The file is read
once at startup, so restart after changing it. A missing file means `off`; an
invalid file, or a mode the auth settings do not allow, stops the app at
startup with an error in its log.

Set `public_base_url` to the public origin clients use (for example
`https://graph.example.org`, no trailing slash) and `publisher_domain` to its
host. The published MCP URL is `<public_base_url>/mcp`, so the origin must be
the one that serves `/mcp` and `/.well-known/ard.json`: the backend's own
origin, or the gateway's when clients reach MCP through the OAuth gateway.

| Deployment | `mode` | `mcp_front` | Also set |
|---|---|---|---|
| MCP requires credentials on the backend (`AUTH_ENABLED=true` or `MCP_BASIC_AUTH=true`, and `MCP_AUTH_ENABLED` unset or `true`) | `listed` | `direct` | — |
| MCP open on the backend (`MCP_AUTH_ENABLED` set to anything but `true`, or `AUTH_ENABLED` and `MCP_BASIC_AUTH` both not `true`), `TRUST_FRONT_LAYER_ACTOR` not `true` | `public` (or `listed`, with a startup warning) | `direct` | — |
| Clients reach MCP through the [MCP OAuth gateway](mcp-oauth-gateway.md) | `listed` | `oauth_gateway` | `ARD_DISCOVERY_PASSTHROUGH=true` on the gateway |

These flags count as on only when set to `true` (any case): `MCP_AUTH_ENABLED=1`
or `=yes` turns MCP auth *off* and makes MCP open. `public` is refused at
startup behind the gateway, with `TRUST_FRONT_LAYER_ACTOR=true`, and whenever
MCP is not open by configuration.
Today `public` publishes the same single MCP server entry as `listed`.

Behind the gateway, the backend still builds and serves the manifest; the
gateway answers `/.well-known/ard.json` with `404` unless
`ARD_DISCOVERY_PASSTHROUGH` is on: unlike the backend flags above, the gateway
accepts `1`, `true` or `yes` (any case). With it on, the gateway forwards
`GET`/`HEAD` of the exact path to the upstream without a gateway token, sending
only `If-None-Match` (and its own upstream ID token when `UPSTREAM_USE_ID_TOKEN`
is on), and relays only the status, body, `Content-Type` and the caching
headers (`Cache-Control`, `ETag`, `Last-Modified`), adding
`X-Content-Type-Options: nosniff` itself; see
[mcp-oauth-gateway.md](mcp-oauth-gateway.md#ard-discovery-manifest). The
gateway cannot see the upstream's discovery mode, so turn the flag on only when
the backend runs `listed`; otherwise it relays whatever the backend answers on
that path.

Check the result from outside:

```bash
curl -i https://graph.example.org/.well-known/ard.json
# 200 with Content-Type: application/json, Cache-Control: public, max-age=300,
# ETag, Last-Modified and X-Content-Type-Options: nosniff
```

The body is the same for every caller, so a CDN or reverse proxy in front may
cache it for `cache_max_age_seconds`.

---

## 2. Prerequisites

### 2.1 Clone the Repository

```bash
git clone https://github.com/jakobengdahl/CommunityOverview.git
cd CommunityOverview
```

### 2.2 Configure Environment Variables

Copy and edit `.env`:

```bash
cp config/default/.env.example config/default/.env
```

**Required variables:**

```bash
# LLM Provider (choose one)
LLM_PROVIDER=claude
ANTHROPIC_API_KEY=sk-ant-api03-xxxxx

# OR
LLM_PROVIDER=openai
OPENAI_API_KEY=sk-xxxxx

# Authentication (recommended for production)
AUTH_ENABLED=true
AUTH_USERNAME=<operator-username>
AUTH_PASSWORD=<strong-password>
```

### 2.3 Build Docker Image Locally (Optional)

```bash
docker build -t communityoverview:latest .
```

---

## 3. Local Deployment (Docker)

### Development

```bash
# Start with docker compose
docker compose up -d

# View logs
docker compose logs -f

# Stop
docker compose down
```

### Production (Self-hosted)

```bash
# Use production configuration
docker compose -f docker-compose.prod.yml up -d
```

The production configuration includes:
- Resource limits (CPU/RAM)
- Automatic restart
- Log rotation
- Named volumes for data

---

## 4. Cloud Deployment

### 4.1 Google Cloud Run

**Benefits:** Automatic scaling, pay-per-use, managed SSL

**Prerequisites:**

```bash
# Install gcloud CLI
# https://cloud.google.com/sdk/docs/install

# Log in and set project
gcloud auth login
gcloud config set project YOUR_PROJECT_ID

# Enable services
gcloud services enable run.googleapis.com artifactregistry.googleapis.com
```

**Deployment:**

```bash
# Option 1: Build and deploy directly from source
gcloud run deploy communityoverview \
  --source . \
  --region europe-north1 \
  --allow-unauthenticated \
  --port 8000 \
  --memory 2Gi \
  --cpu 1 \
  --set-env-vars "LLM_PROVIDER=claude,AUTH_ENABLED=true" \
  --set-env-vars "ANTHROPIC_API_KEY=$ANTHROPIC_API_KEY" \
  --set-env-vars "AUTH_PASSWORD=$AUTH_PASSWORD"

# Option 2: Use pre-built image from GHCR
gcloud run deploy communityoverview \
  --image ghcr.io/jakobengdahl/communityoverview:latest \
  --region europe-north1 \
  --allow-unauthenticated \
  --port 8000 \
  --memory 2Gi
```

**Persistent Storage (Cloud Run + Cloud Storage):**

Cloud Run is stateless. For persistent data, use Cloud Storage:

```bash
# Create bucket
gcloud storage buckets create gs://your-project-data --location=europe-north1

# Mount via Cloud Run (requires 2nd gen)
gcloud run deploy communityoverview \
  --execution-environment gen2 \
  --add-volume name=data,type=cloud-storage,bucket=your-project-data \
  --add-volume-mount volume=data,mount-path=/data
```

> **Production deployments:** For managed pilot deployments, the infra repository
> handles Cloud Run configuration, GCS volumes, and per-pilot secrets. See
> [DEPLOYMENT_CONTRACT.md](./DEPLOYMENT_CONTRACT.md) for the image artifact interface.

---

### 4.2 DigitalOcean App Platform

**Benefits:** Simple setup, integrated database, managed SSL

**Via UI:**

1. Go to [DigitalOcean App Platform](https://cloud.digitalocean.com/apps)
2. Click "Create App"
3. Select "GitHub" as source
4. Select repository and branch
5. Configure environment variables
6. Deploy

**Via CLI:**

```bash
# Install doctl
brew install doctl  # or apt install doctl

# Log in
doctl auth init

# Create app.yaml
cat > .do/app.yaml << 'EOF'
name: communityoverview
services:
  - name: web
    dockerfile_path: Dockerfile
    http_port: 8000
    instance_count: 1
    instance_size_slug: basic-xs
    envs:
      - key: LLM_PROVIDER
        value: claude
      - key: ANTHROPIC_API_KEY
        type: SECRET
        value: ${ANTHROPIC_API_KEY}
      - key: AUTH_ENABLED
        value: "true"
      - key: AUTH_PASSWORD
        type: SECRET
        value: ${AUTH_PASSWORD}
EOF

# Deploy
doctl apps create --spec .do/app.yaml
```

---

### 4.3 Fly.io

**Benefits:** Global edge deployment, simple scaling, persistent volumes

**Setup:**

```bash
# Install flyctl
curl -L https://fly.io/install.sh | sh

# Log in
fly auth login

# Initialize app (first time only)
fly launch --no-deploy
```

**Create fly.toml:**

```toml
app = "communityoverview"
primary_region = "arn"  # Stockholm

[build]
  dockerfile = "Dockerfile"

[env]
  LLM_PROVIDER = "claude"
  AUTH_ENABLED = "true"
  PORT = "8000"

[http_service]
  internal_port = 8000
  force_https = true
  auto_start_machines = true
  auto_stop_machines = true
  min_machines_running = 1

[[vm]]
  cpu_kind = "shared"
  cpus = 1
  memory_mb = 1024

[mounts]
  source = "data"
  destination = "/data"
```

**Deployment:**

```bash
# Set secrets
fly secrets set ANTHROPIC_API_KEY=sk-ant-xxx AUTH_PASSWORD=xxx

# Create volume for data
fly volumes create data --region arn --size 1

# Deploy
fly deploy
```

---

### 4.4 Railway

**Benefits:** Extremely simple, GitHub integration, automatic SSL

**Via UI:**

1. Go to [Railway](https://railway.app)
2. "New Project" → "Deploy from GitHub repo"
3. Select repository
4. Add environment variables in Settings
5. Deployment happens automatically

**Via CLI:**

```bash
# Install Railway CLI
npm install -g @railway/cli

# Log in
railway login

# Link to project
railway link

# Set variables
railway variables set LLM_PROVIDER=claude
railway variables set ANTHROPIC_API_KEY=sk-ant-xxx
railway variables set AUTH_ENABLED=true
railway variables set AUTH_PASSWORD=xxx

# Deploy
railway up
```

---

### 4.5 AWS (ECS/Fargate)

**Benefits:** Enterprise-grade, full control, integrated with the AWS ecosystem

**Prerequisites:**

```bash
# Install AWS CLI
# https://aws.amazon.com/cli/

# Configure
aws configure
```

**Create ECS Task Definition (task-definition.json):**

```json
{
  "family": "communityoverview",
  "networkMode": "awsvpc",
  "requiresCompatibilities": ["FARGATE"],
  "cpu": "512",
  "memory": "1024",
  "executionRoleArn": "arn:aws:iam::ACCOUNT:role/ecsTaskExecutionRole",
  "containerDefinitions": [
    {
      "name": "app",
      "image": "ghcr.io/jakobengdahl/communityoverview:latest",
      "portMappings": [
        {
          "containerPort": 8000,
          "protocol": "tcp"
        }
      ],
      "environment": [
        {"name": "LLM_PROVIDER", "value": "claude"},
        {"name": "AUTH_ENABLED", "value": "true"}
      ],
      "secrets": [
        {
          "name": "ANTHROPIC_API_KEY",
          "valueFrom": "arn:aws:secretsmanager:REGION:ACCOUNT:secret:anthropic-key"
        }
      ],
      "logConfiguration": {
        "logDriver": "awslogs",
        "options": {
          "awslogs-group": "/ecs/communityoverview",
          "awslogs-region": "eu-north-1",
          "awslogs-stream-prefix": "ecs"
        }
      }
    }
  ]
}
```

**Deployment:**

```bash
# Register task definition
aws ecs register-task-definition --cli-input-json file://task-definition.json

# Create service
aws ecs create-service \
  --cluster default \
  --service-name communityoverview \
  --task-definition communityoverview \
  --desired-count 1 \
  --launch-type FARGATE \
  --network-configuration "awsvpcConfiguration={subnets=[subnet-xxx],securityGroups=[sg-xxx],assignPublicIp=ENABLED}"
```

---

## 5. CI/CD Pipeline

### Automatic Build & Publish

The project includes GitHub Actions workflows. Images are published to GitHub Container Registry (GHCR) on every successful push to `preview` or `prod` (and on version tags). `main` is the integration branch — pushes to it run the tests but publish no image.

| Workflow | File | Description |
|----------|------|-------------|
| CI | `.github/workflows/ci.yml` | Tests + Docker build + push to GHCR + notify infra repo |
| Deploy | `.github/workflows/deploy.yml` | Deployment stub (actual deployments managed by infra repo) |

### Published Images

| Image | Registry path |
|-------|---------------|
| Core application | `ghcr.io/jakobengdahl/communityoverview` |
| MCP OAuth Gateway | `ghcr.io/jakobengdahl/communityoverview-gateway` |

### Image Tags

| Tag | Description |
|-----|-------------|
| `sha-<commit>` | Immutable — canonical reference for a specific build |
| `dev` | Floating — latest successful build from `preview` branch |
| `latest` | Floating — latest successful build from `prod` branch |

### How a Merge Flows

```
Developer opens a PR → merges to main (integration)
         │
         ▼
CI: tests run — no image is built on main
         │
         ▼
Owner promotes main → preview  (deployment action)
         │
         ▼
CI on preview: build job (on success)
  – builds core image → ghcr.io/jakobengdahl/communityoverview:sha-<sha>
  – builds gateway image → ghcr.io/jakobengdahl/communityoverview-gateway:sha-<sha>
  – pushes floating tag: dev
         │
         ▼
CI: notify-infra job (if INFRA_DISPATCH_TOKEN configured)
  – sends repository_dispatch app-release, channel=preview, to infra repo
         │
         ▼
Owner promotes preview → prod  → same flow with channel=prod, floating tag: latest
```

See [DEPLOYMENT_CONTRACT.md](./DEPLOYMENT_CONTRACT.md) for the full artifact interface specification.

### Before Promoting preview → prod

Promotion stays a manual, owner-only merge. Before making it, look at these
and record what each shows (they are what the owner decides on, not an
automatic gate):

- **Preview healthy.** The preview instance answers `/health` (liveness) and
  its readiness path. `/health` does not report the version, so confirm the
  running image separately: the preview deployment's image tag or the deploy
  run must show the candidate's `sha-<commit>`. Note how long the candidate
  has run in preview; no minimum soak time is mandated.
- **SBOM produced.** The `release-evidence-<commit_sha>-<run_id>-<run_attempt>`
  artifact of the push-to-`preview` CI run that built the candidate holds the
  SPDX and CycloneDX files for both images (see "Release SBOM Evidence" in
  [DEPLOYMENT_CONTRACT.md](./DEPLOYMENT_CONTRACT.md)).
- **No open critical vulnerability.** On the repository's Actions page, the
  latest `Security Scan` run (pull request or weekly) and the latest nightly
  `Gateway Dependency Audit` run are green, CodeQL shows no open critical
  alert, and no critical finding is otherwise known against the candidate.

---

## 6. Updates & Maintenance

### Manual Update

```bash
# Pull latest code
git pull origin main

# Build new image
docker build -t communityoverview:latest .

# Restart container
docker compose down && docker compose up -d
```

### Automatic Updates (Watchtower)

```bash
# Add Watchtower for automatic updates
docker run -d \
  --name watchtower \
  -v /var/run/docker.sock:/var/run/docker.sock \
  containrrr/watchtower \
  --interval 3600 \
  communityoverview
```

### Cloud-specific Updates

**Google Cloud Run:**
```bash
gcloud run deploy communityoverview \
  --image ghcr.io/jakobengdahl/communityoverview:latest
```

**Fly.io:**
```bash
fly deploy
```

**Railway:**
Automatic on push to main (if configured).

### Moving sessions to PostgreSQL (offline cut-over)

With `GRAPH_BACKEND=postgres`, sessions and templates can move from
`SESSIONS_DIR` into the graph's schema (`SESSION_BACKEND=postgres`; see
[PERSISTENCE_BACKENDS.md](PERSISTENCE_BACKENDS.md#migration-export-and-rollback)).
The move is per scope and offline. Every instance of the scope uses one
shared `SESSIONS_DIR` that no other scope uses; merge per-instance
directories into one before you start.

Migration:

1. Stop every instance of the scope.
2. Back up both replicas: a filesystem copy of the whole `SESSIONS_DIR`
   (permissions preserved), and a dump of the graph schema.
3. With the instance's `GRAPH_POSTGRES_DSN`, `GRAPH_POSTGRES_SCHEMA` and
   `GRAPH_POSTGRES_SCOPE` in the environment, run
   `python scripts/migrate_sessions_to_postgres.py --sessions-dir <dir>`;
   re-run until it exits 0.
4. Dump the schema again, set `SESSION_BACKEND=postgres` on every instance,
   and start them.

Back to files (rollback), at any time later:

1. Stop every instance of the scope.
2. Back up both replicas: a dump of the schema and a copy of `SESSIONS_DIR`.
3. Run the script with `--export`; re-run until it exits 0.
4. Copy `SESSIONS_DIR` again, set `SESSION_BACKEND=file` (or unset it) on
   every instance, and start them.

A boot whose `SESSION_BACKEND` does not match the scope's state refuses to
start and names its `remedy`: `migrate` or `export` (run the script that
way), `backups` (restore the replica to drop from step 2's backup, then
re-run), `foreign_marker`, `damaged_marker` or `postgres_settings`. An
interrupted migration may be left as it is once a `file` boot succeeds; an
interrupted export must be finished before any instance starts. Exit code 2
means refused with nothing changed, 1 means re-run to resume.

---

## 7. Troubleshooting

### Container Won't Start

```bash
# Check logs
docker logs communityoverview

# Common causes:
# - Missing ANTHROPIC_API_KEY or OPENAI_API_KEY
# - Wrong PORT configuration
# - Permissions on /data directory
```

Note: the application starts without any LLM key — the chat panel is simply hidden. See [LLM_PROVIDERS.md](../LLM_PROVIDERS.md).

### Health Check Fails

```bash
# Test manually
curl http://localhost:8000/health

# Expected response:
# {"status":"healthy","graph_nodes":X,"graph_edges":Y}
```

### Data Disappears (Cloud)

Cloud platforms are often stateless. Ensure:
- Volume mount is configured correctly
- Cloud Storage / persistent disk is set up
- A backup strategy is in place

### SSL/HTTPS Issues

Most cloud platforms handle SSL automatically. For self-hosted setups, add a reverse proxy such as Caddy or nginx in front of the application.

### Outbound Fetches Fail Behind an Egress Proxy

Requests that reach addresses users or remote servers choose — webhook
delivery, `image_url` ingest, the agent fetch tool, skill fetches, and the
redirect hops of MCP server discovery — do **not** use `HTTP_PROXY` /
`HTTPS_PROXY`. They connect directly, and only to an address they have just
resolved and checked as public, so a name cannot pass the check and then
resolve to an internal address at connect time (DNS rebinding). A proxy would
resolve the name itself and undo that check. In an environment whose only way
out is an egress proxy, these requests fail with a connection error; allow
direct outbound HTTP(S) from the backend for them to work.

---

## Summary

| Platform | Complexity | Cost | Scalability | Persistent Storage |
|-----------|------------|------|------------|-------------------|
| **Docker Compose** | Low | Own server | Manual | Yes (volumes) |
| **Cloud Run** | Low | Pay-per-use | Auto | Cloud Storage |
| **DigitalOcean** | Low | ~$5/month | Manual | Yes |
| **Fly.io** | Low | Free tier | Auto | Volumes |
| **Railway** | Very low | Pay-per-use | Auto | Yes |
| **AWS ECS** | High | Variable | Auto | EFS/EBS |

**Recommendation for PoC / first deployment:**
- **Simplest:** Railway or Fly.io
- **Google ecosystem:** Cloud Run
- **Full control:** Docker Compose on own server
