# Self-Hosted Ollama HTTPS Gateway for Cato AI Gateway & Kubernetes

A production-ready Docker Compose stack running **Ollama** (`qwen3.5:4b`) behind **Caddy** (with automatic Let's Encrypt DNS-01 TLS via DuckDNS) and a lightweight **OpenTelemetry-logging Python reverse proxy** that normalizes OpenAI-compatible paths, preserves caller-specified models (falling back to a default when omitted), disables slow reasoning chains by default, and records full request/response OpenTelemetry JSON logs.

Designed and tuned for a **4-vCPU ARM64 (`aarch64` / AWS Graviton2) instance with 15 GiB RAM and 0 swap**, reserving 1 CPU core and ~8 GiB RAM for a co-located Kubernetes (`k3s`) cluster and lightweight agent.

---

## Architecture

```text
Internet / Cato AI Gateway / k8s Agent
                 │
                 ▼  HTTPS (TCP ${EXT_PORT:-15443})
        ┌─────────────────┐
        │      Caddy      │  Let's Encrypt DNS-01 TLS (DuckDNS)
        │ (serfriz/caddy) │  Bearer Token Auth Enforcement
        └────────┬────────┘
                 │  HTTP (internal :8000)
                 ▼
        ┌─────────────────┐
        │   model-proxy   │  Normalizes */chat/completions -> /v1/chat/completions
        │ (Python/aiohttp)│  Preserves "model" (or injects ACTIVE_MODEL if missing)
        │                 │  Sets think=false & reasoning_effort="none" by default
        │                 │  Logs Request & Response in OpenTelemetry NDJSON
        └────────┬────────┘
                 │  HTTP (internal :11434)
                 ▼
        ┌─────────────────┐
        │     Ollama      │  Serves qwen3.5:4b (3 CPUs / 7 GiB RAM cap)
        │ (+ model-init)  │  Auto-pulls & warms model on startup
        └─────────────────┘
```

---

## Directory Structure

```text
ollama-https/
├── .env                  # Secrets and runtime configuration (chmod 600)
├── docker-compose.yml    # Service orchestration, resource caps, volumes
├── Caddyfile             # TLS DNS-01 config, Bearer auth, reverse proxy
├── model_injector.py     # Path normalizer, model fallback & OTel req/resp logger
├── rotate-api-key.sh     # Helper script to rotate OLLAMA_API_KEY
├── logs/
│   └── proxy.log         # Rotating OpenTelemetry JSON request/response logs
└── README.md             # Project documentation
```

---

## Prerequisites

1. **AWS EC2 / Linux Host:**
   * ARM64 (`aarch64`, e.g., Graviton2 `m6g.large` or `t4g.xlarge`) or x86_64 with Docker & Docker Compose v2 installed.
   * **AWS Security Group:** Allow inbound **TCP port `15443`** (or your chosen `EXT_PORT`) restricted to authorized source IPs (Cato AI Gateway PoP/Outpost IPs, k8s node/VPN IPs). Ports `80`, `443`, and `11434` remain closed externally.
   * Allow all outbound traffic (required for Let's Encrypt ACME, DuckDNS API, and pulling Ollama models).
2. **DuckDNS Domain:**
   * Register a subdomain (e.g., `my-cato-ollama.duckdns.org`) and point it to your server's public IPv4 address (Elastic IP recommended).
   * Copy your account token from the DuckDNS dashboard.

---

## Configuration Files

### 1. `.env`
Create `.env` in the project root and restrict permissions (`chmod 600 .env`):

```env
EXT_PORT=15443
ACTIVE_MODEL=qwen3.5:4b
DUCKDNS_TOKEN=your_duckdns_token_here
OLLAMA_API_KEY=sk-ollama-your_generated_secret_key_here
REDACT_API_KEY=true
```

### 2. `docker-compose.yml`

```yaml
name: ollama-pod

services:
  ollama:
    image: ollama/ollama:latest
    container_name: ollama-server
    restart: unless-stopped
    mem_limit: 7g
    cpus: 3.0
    environment:
      - OLLAMA_HOST=0.0.0.0:11434
      - OLLAMA_MAX_LOADED_MODELS=1
      - OLLAMA_NUM_PARALLEL=1
      - OLLAMA_NUM_THREAD=3
      - OLLAMA_KEEP_ALIVE=15m
    volumes:
      - ollama_data:/root/.ollama
    networks:
      - ollama_net
    healthcheck:
      test: ["CMD", "ollama", "list"]
      interval: 5s
      timeout: 3s
      retries: 10

  model-init:
    image: ollama/ollama:latest
    container_name: ollama-model-init
    restart: "no"
    depends_on:
      ollama:
        condition: service_healthy
    environment:
      - OLLAMA_HOST=http://ollama:11434
      - ACTIVE_MODEL=${ACTIVE_MODEL:-qwen3.5:4b}
    networks:
      - ollama_net
    entrypoint: ["/bin/sh", "-c"]
    command:
      - |
        echo "Pulling $${ACTIVE_MODEL}..."
        ollama pull "$${ACTIVE_MODEL}"
        echo "Warming up $${ACTIVE_MODEL} in RAM..."
        ollama run "$${ACTIVE_MODEL}" "ready" >/dev/null 2>&1 || true
        echo "Done! $${ACTIVE_MODEL} is ready."

  model-proxy:
    image: python:3.12-alpine
    container_name: ollama-model-proxy
    restart: unless-stopped
    mem_limit: 128m
    depends_on:
      ollama:
        condition: service_healthy
    environment:
      - OLLAMA_URL=http://ollama:11434
      - ACTIVE_MODEL=${ACTIVE_MODEL:-qwen3.5:4b}
      - DISABLE_THINKING=true
      - OLLAMA_API_KEY=${OLLAMA_API_KEY}
      - REDACT_API_KEY=${REDACT_API_KEY:-true}
    volumes:
      - ./model_injector.py:/app/model_injector.py:ro
      - ./logs:/app/logs
    working_dir: /app
    command: ["sh", "-c", "pip install --root-user-action=ignore --no-cache-dir -q aiohttp && python model_injector.py"]
    networks:
      - ollama_net

  caddy:
    image: serfriz/caddy-duckdns:latest
    container_name: caddy
    restart: unless-stopped
    depends_on:
      - model-proxy
    ports:
      - "${EXT_PORT:-15443}:443/tcp"
    environment:
      - DUCKDNS_TOKEN=${DUCKDNS_TOKEN}
      - OLLAMA_API_KEY=${OLLAMA_API_KEY}
    volumes:
      - ./Caddyfile:/etc/caddy/Caddyfile:ro
      - caddy_data:/data
      - caddy_config:/config
    networks:
      - ollama_net

volumes:
  ollama_data:
  caddy_data:
  caddy_config:

networks:
  ollama_net:
    driver: bridge
```

### 3. `Caddyfile`

```caddyfile
{
    auto_https disable_redirects
}

my-cato-ollama.duckdns.org {
    tls {
        dns duckdns {env.DUCKDNS_TOKEN}
    }

    @unauthorized {
        not header Authorization "Bearer {env.OLLAMA_API_KEY}"
    }
    respond @unauthorized "Unauthorized" 401

    reverse_proxy model-proxy:8000 {
        flush_interval -1
        transport http {
            read_timeout 1h
            write_timeout 1h
        }
    }
}
```

### 4. `model_injector.py`

```python
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import time
from aiohttp import web, ClientSession, ClientTimeout, ClientConnectionResetError

OLLAMA_URL = os.getenv("OLLAMA_URL", "http://ollama:11434")
DEFAULT_MODEL = os.getenv("ACTIVE_MODEL", "qwen3.5:4b")
DISABLE_THINKING = os.getenv("DISABLE_THINKING", "true").lower() == "true"
LOG_FILE = os.getenv("LOG_FILE", "/app/logs/proxy.log")
SERVICE_NAME = os.getenv("OTEL_SERVICE_NAME", "ollama-model-proxy")
OLLAMA_API_KEY = os.getenv("OLLAMA_API_KEY", "")
REDACT_API_KEY = os.getenv("REDACT_API_KEY", "false").lower() in ("1", "true", "yes")

os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
logger = logging.getLogger("otel-model-proxy")
logger.setLevel(logging.INFO)
handler = RotatingFileHandler(LOG_FILE, maxBytes=10_000_000, backupCount=5)
handler.setFormatter(logging.Formatter("%(message)s"))
logger.addHandler(handler)

def redact(text: str) -> str:
    if REDACT_API_KEY and OLLAMA_API_KEY:
        return text.replace(OLLAMA_API_KEY, "[REDACTED]")
    return text

def normalize_path(path: str, query_string: str) -> str:
    # Normalize any OpenAI-style chat completions path to Ollama's /v1/chat/completions
    if path.endswith("/chat/completions"):
        normalized = "/v1/chat/completions"
    elif path.endswith("/models"):
        normalized = "/v1/models"
    else:
        normalized = path

    return f"{normalized}?{query_string}" if query_string else normalized

def emit_otel_request_log(request: web.Request, raw_body: bytes, routed_path: str) -> None:
    now_ns = time.time_ns()
    raw_headers = {k: redact(v) for k, v in request.headers.items()}
    raw_header_lines = "
".join(f"{k}: {redact(v)}" for k, v in request.headers.items())
    decoded_body = redact(raw_body.decode("utf-8", errors="replace"))
    raw_http_message = (
        f"{request.method} {redact(request.path_qs)} HTTP/{request.version.major}.{request.version.minor}
"
        f"{raw_header_lines}

"
        f"{decoded_body}"
    )

    otel_record = {
        "Timestamp": now_ns,
        "ObservedTimestamp": time.time_ns(),
        "SeverityText": "INFO",
        "SeverityNumber": 9,
        "Resource": {
            "service.name": SERVICE_NAME,
            "host.name": os.uname().nodename,
        },
        "Scope": {
            "name": "ollama.model_injector",
            "version": "1.2.0",
        },
        "Body": raw_http_message,
        "Attributes": {
            "event.name": "http.server.request",
            "http.request.method": request.method,
            "url.path": redact(request.path),
            "url.routed_path": redact(routed_path),
            "url.query": redact(request.query_string),
            "network.protocol.version": f"{request.version.major}.{request.version.minor}",
            "client.address": request.headers.get("X-Forwarded-For", request.remote),
            "http.request.headers": raw_headers,
            "http.request.body": decoded_body,
            "http.request.body.size": len(raw_body),
        },
    }
    logger.info(redact(json.dumps(otel_record, separators=(",", ":"))))
    handler.flush()

def emit_otel_response_log(request: web.Request, status: int, resp_headers: dict, resp_body: bytes, duration_ms: int) -> None:
    now_ns = time.time_ns()
    header_lines = "
".join(f"{k}: {redact(v)}" for k, v in resp_headers.items())
    decoded_body = redact(resp_body.decode("utf-8", errors="replace"))
    raw_http_response = (
        f"HTTP/1.1 {status}
"
        f"{header_lines}

"
        f"{decoded_body}"
    )

    otel_record = {
        "Timestamp": now_ns,
        "ObservedTimestamp": time.time_ns(),
        "SeverityText": "INFO" if status < 400 else "ERROR",
        "SeverityNumber": 9 if status < 400 else 17,
        "Resource": {
            "service.name": SERVICE_NAME,
            "host.name": os.uname().nodename,
        },
        "Scope": {
            "name": "ollama.model_injector",
            "version": "1.2.0",
        },
        "Body": raw_http_response,
        "Attributes": {
            "event.name": "http.server.response",
            "http.request.method": request.method,
            "url.path": redact(request.path),
            "http.response.status_code": status,
            "http.response.headers": {k: redact(v) for k, v in resp_headers.items()},
            "http.response.body": decoded_body,
            "http.response.body.size": len(resp_body),
            "http.server.request.duration_ms": duration_ms,
        },
    }
    logger.info(redact(json.dumps(otel_record, separators=(",", ":"))))
    handler.flush()

async def proxy_handler(request: web.Request) -> web.StreamResponse:
    start_time = time.monotonic()
    raw_body = await request.read()
    routed_path = normalize_path(request.path, request.query_string)
    emit_otel_request_log(request, raw_body, routed_path)

    target_url = f"{OLLAMA_URL}{routed_path}"
    headers = {k: v for k, v in request.headers.items() if k.lower() not in ("host", "content-length", "accept-encoding")}
    body = raw_body

    if raw_body and "application/json" in request.headers.get("Content-Type", ""):
        try:
            payload = json.loads(raw_body)
            if isinstance(payload, dict):
                # Keep the caller's model if provided; only fall back to DEFAULT_MODEL when omitted/empty
                if "model" not in payload or not payload["model"]:
                    payload["model"] = DEFAULT_MODEL
                if DISABLE_THINKING:
                    payload.setdefault("think", False)
                    payload.setdefault("reasoning_effort", "none")
                body = json.dumps(payload).encode("utf-8")
        except json.JSONDecodeError:
            pass

    timeout = ClientTimeout(total=3600)
    try:
        async with ClientSession(timeout=timeout) as session:
            async with session.request(
                method=request.method,
                url=target_url,
                headers=headers,
                data=body,
            ) as upstream:
                resp_headers = {
                    k: v for k, v in upstream.headers.items()
                    if k.lower() not in ("transfer-encoding", "content-encoding", "content-length")
                }
                resp = web.StreamResponse(status=upstream.status, headers=resp_headers)
                await resp.prepare(request)

                chunks = bytearray()
                async for chunk in upstream.content.iter_any():
                    chunks.extend(chunk)
                    await resp.write(chunk)

                await resp.write_eof()
                duration_ms = int((time.monotonic() - start_time) * 1000)
                emit_otel_response_log(request, upstream.status, resp_headers, bytes(chunks), duration_ms)
                return resp
    except (ClientConnectionResetError, ConnectionResetError):
        duration_ms = int((time.monotonic() - start_time) * 1000)
        emit_otel_response_log(request, 499, {}, b"Client Closed Request", duration_ms)
        return web.Response(status=499, text="Client Closed Request")

app = web.Application()
app.router.add_route("*", "/{path:.*}", proxy_handler)

if __name__ == "__main__":
    web.run_app(app, host="0.0.0.0", port=8000)
```

---

## Deployment & API Key Rotation

### Initial Startup
```bash
mkdir -p logs
sudo docker compose up -d
```

Monitor certificate issuance and model initialization:
```bash
sudo docker compose logs -f caddy ollama-model-init
```

### API Key Generation & Rotation (`rotate-api-key.sh`)
```bash
#!/usr/bin/env bash
set -euo pipefail

ENV_FILE="${1:-.env}"

if [[ ! -f "$ENV_FILE" ]]; then
  echo "Error: $ENV_FILE not found." >&2
  exit 1
fi

NEW_KEY="sk-ollama-$(openssl rand -base64 36 | tr -dc 'A-Za-z0-9' | head -c 48)"

if grep -q '^OLLAMA_API_KEY=' "$ENV_FILE"; then
  sed -i "s|^OLLAMA_API_KEY=.*|OLLAMA_API_KEY=${NEW_KEY}|" "$ENV_FILE"
else
  echo "OLLAMA_API_KEY=${NEW_KEY}" >> "$ENV_FILE"
fi

chmod 600 "$ENV_FILE"
echo "Updated OLLAMA_API_KEY in $ENV_FILE:"
echo "$NEW_KEY"
```

After rotating the key, recreate Caddy and `model-proxy` so both pick up the new secret:
```bash
./rotate-api-key.sh
sudo docker compose up -d --force-recreate caddy model-proxy
```

---

## Cato AI Gateway & Client Integration

Configure **Cato AI Gateway** (Custom Provider) or your **Kubernetes Agent** with:

* **OpenAI-Compatible Base URL:** `https://my-cato-ollama.duckdns.org:15443/v1`
* **Native Ollama Base URL:** `https://my-cato-ollama.duckdns.org:15443`
* **Authentication Header:** `Authorization: Bearer <OLLAMA_API_KEY>`
* **Model Name:** `qwen3.5:4b` (preserved when sent by the client; automatically injected if omitted)

---

## Verification & Operations

### 1. Test Authentication & Inference
```bash
# Should return 401 Unauthorized
curl -i https://my-cato-ollama.duckdns.org:15443/api/tags

# Should return 200 OK (works with or without "model" in payload)
curl -s -X POST "https://my-cato-ollama.duckdns.org:15443/v1/chat/completions"   -H "Authorization: Bearer ${OLLAMA_API_KEY}"   -H "Content-Type: application/json"   -d '{
    "model": "qwen3.5:4b",
    "messages": [{"role": "user", "content": "Reply with OK if ready."}]
  }'
```

### 2. Inspect OpenTelemetry Request & Response Logs
```bash
sudo tail -f ./logs/proxy.log | jq .
```

Each transaction emits two correlated OpenTelemetry JSON lines:
1. `"event.name": "http.server.request"` (contains `url.path`, `url.routed_path`, redacted headers, and raw request body)
2. `"event.name": "http.server.response"` (contains `http.response.status_code`, response body, and `http.server.request.duration_ms`)

### 3. Operational Caveats
* **Editing Bind-Mounted Files:** Docker tracks single-file bind mounts (`Caddyfile`, `model_injector.py`) by inode. After editing either file, run:
  ```bash
  sudo docker compose up -d --force-recreate caddy model-proxy
  ```
* **Clearing Logs Safely:** Do not `rm ./logs/proxy.log` while `model-proxy` is running, as that unlinks the active file descriptor. Truncate it instead:
  ```bash
  sudo truncate -s 0 ./logs/proxy.log
  ```
* **Changing Models:** Update `ACTIVE_MODEL` in `.env` and run `sudo docker compose up -d --force-recreate model-init model-proxy`.
