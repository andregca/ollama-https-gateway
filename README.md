# Self-Hosted Ollama HTTPS Gateway for Cato AI Gateway & Kubernetes

[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](https://opensource.org/licenses/Apache-2.0)
[![Docker Compose](https://img.shields.io/badge/Docker-Compose_v2-2496ED?logo=docker&logoColor=white)](https://docs.docker.com/compose/)
[![Architecture](https://img.shields.io/badge/Arch-ARM64_%7C_x86__64-lightgrey)]()

A production-ready Docker Compose stack (`ollama-pod`) running **Ollama** (`qwen3.5:4b`) behind **Caddy** (with automatic Let's Encrypt DNS-01 TLS via DuckDNS) and a lightweight **OpenTelemetry-logging Python reverse proxy** (`model-proxy`).

The proxy normalizes OpenAI-compatible paths, preserves caller-specified models (falling back to a default when omitted), disables slow reasoning chains by default, and records structured request/response OpenTelemetry NDJSON logs. It is tuned for a **4-vCPU ARM64 (`aarch64` / AWS Graviton2) instance with 15 GiB RAM and 0 swap**, reserving 1 CPU core and ~8 GiB RAM for a co-located Kubernetes (`k3s`) cluster and lightweight agent.

---

## Table of Contents

- [Architecture](#architecture)
- [Repository Structure](#repository-structure)
- [Prerequisites](#prerequisites)
- [Quick Start](#quick-start)
- [Pod Management (`manage.sh`)](#pod-management-managesh)
- [Verification & Testing](#verification--testing)
- [Security & Operations](#security--operations)
- [Troubleshooting](#troubleshooting)
- [Author](#author)
- [License](#license)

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

## Repository Structure

```text
ollama-https/
├── .env                  # Secrets and runtime configuration (chmod 600, gitignored)
├── docker-compose.yml    # Service orchestration, resource caps, healthchecks, volumes
├── Caddyfile             # TLS DNS-01 config, Bearer auth, reverse proxy rules
├── model_injector.py     # Path normalizer, model fallback & OTel req/resp logger
├── manage.sh             # CLI helper to start, stop, restart, rebuild & inspect stack
├── rotate-api-key.sh     # Helper script to rotate OLLAMA_API_KEY
├── logs/
│   └── proxy.log         # Rotating OpenTelemetry NDJSON request/response logs
├── LICENSE               # Apache License 2.0
└── README.md             # Project documentation
```

---

## Prerequisites

1. **Compute Host (AWS EC2 / Linux):**
   * **Hardware:** 4+ vCPUs (ARM64 `aarch64` such as AWS Graviton2 `m6g.large` / `t4g.xlarge`, or `x86_64`) and 15+ GiB RAM.
   * **Software:** Docker Engine, Docker Compose v2 (`docker compose` plugin), Git (`>= 2.29`), and `sudo` privileges.
   * **Network & Firewall (Security Group):**
     * Allow **inbound TCP port `15443`** (or your custom `EXT_PORT`) restricted to authorized source IPs (Cato AI Gateway PoP/Outpost IPs, Kubernetes node/VPN IPs).
     * Keep ports `80`, `443`, and `11434` closed externally.
     * Allow **all outbound traffic** (required for Let's Encrypt ACME DNS-01 verification, DuckDNS updates, and pulling Ollama models).
2. **DuckDNS Subdomain:**
   * Register a subdomain (e.g., `my-cato-ollama.duckdns.org`) and point it to your server's public IPv4 address (Elastic IP recommended).
   * Obtain your account token from the DuckDNS dashboard.

---

## Quick Start

### 1. Clone the Repository
```bash
git clone git@github.com:<YOUR_USERNAME>/<YOUR_REPO>.git
cd <YOUR_REPO>
```
> **Note:** This repository uses **SHA-256** Git object formatting. Ensure your local Git client is version `2.29` or newer.

### 2. Configure Environment Variables
Create a `.env` file in the project root and restrict file permissions:

```bash
cat << 'EOF' > .env
EXT_PORT=15443
ACTIVE_MODEL=qwen3.5:4b
DUCKDNS_TOKEN=your_duckdns_token_here
OLLAMA_API_KEY=sk-ollama-your_generated_secret_key_here
REDACT_API_KEY=true
EOF

chmod 600 .env
```

| Variable | Description | Default |
| :--- | :--- | :--- |
| `EXT_PORT` | External HTTPS port exposed by Caddy | `15443` |
| `ACTIVE_MODEL` | Default Ollama model pulled on startup and injected when omitted | `qwen3.5:4b` |
| `DUCKDNS_TOKEN` | DuckDNS API token used for Let's Encrypt DNS-01 TLS challenges | *(Required)* |
| `OLLAMA_API_KEY` | Bearer token required in incoming `Authorization` headers | *(Required)* |
| `REDACT_API_KEY` | Masks `OLLAMA_API_KEY` as `[REDACTED]` inside `logs/proxy.log` | `true` |

### 3. Configure Hostname & Permissions
1. Update the site address in `Caddyfile` to match your DuckDNS subdomain (e.g., `my-cato-ollama.duckdns.org`).
2. Ensure management scripts are executable:
   ```bash
   chmod +x manage.sh rotate-api-key.sh
   ```

### 4. Start the Stack
```bash
./manage.sh start
```
On first boot, `ollama-model-init` pulls `ACTIVE_MODEL` and warms it into RAM while Caddy provisions the TLS certificate.

---

## Pod Management (`manage.sh`)

Use `./manage.sh` to operate the `ollama-pod` stack. The script automatically executes from the repository root and prefixes Docker Compose commands with `sudo`.

| Command | Action |
| :--- | :--- |
| `./manage.sh start` | Start all services in detached mode (`-d`) and display container status |
| `./manage.sh stop` | Stop and remove containers and `ollama_net` (persistent volumes `ollama_data` and `caddy_data` are preserved) |
| `./manage.sh restart` | Cleanly tear down (`down`) and recreate (`up -d`) all containers |
| `./manage.sh rebuild` | Rebuild container images and recreate the stack (`up -d --build`) |
| `./manage.sh status` | Display current container state and health (`sudo docker compose ps`) |
| `./manage.sh logs` | Stream the last 50 lines of combined container logs (`Ctrl+C` to exit) |

---

## Verification & Testing

1. **Verify Container Health:**
   ```bash
   ./manage.sh status
   ```
   Confirm `ollama-server`, `ollama-model-proxy`, and `caddy` show `Up` (and `ollama-model-init` shows `Exited (0)` once warmup completes).

2. **Test the HTTPS Endpoint:**
   ```bash
   curl -sS https://<YOUR_DOMAIN>:15443/v1/chat/completions \
     -H "Authorization: Bearer $OLLAMA_API_KEY" \
     -H "Content-Type: application/json" \
     -d '{
       "messages": [{"role": "user", "content": "Reply with OK"}]
     }'
   ```

3. **Monitor OpenTelemetry Logs:**
   ```bash
   tail -f logs/proxy.log
   ```

---

## Security & Operations

* **API Key Rotation:** Execute `./rotate-api-key.sh` to generate a new `OLLAMA_API_KEY`, update `.env`, and reload services cleanly.
* **Resource Isolation:** Ollama is capped at `3.0` CPUs (`OLLAMA_NUM_THREAD=3`) and `7 GiB` RAM (`OLLAMA_MAX_LOADED_MODELS=1`, `OLLAMA_NUM_PARALLEL=1`), while `model-proxy` is capped at `128 MiB` RAM to prevent contention with co-located Kubernetes workloads.
* **Log Rotation:** `model_injector.py` automatically rotates `logs/proxy.log` at `10 MB` per file, retaining up to `5` historical backups.

---

## Troubleshooting

* **`401 Unauthorized` response:** Verify the `Authorization: Bearer <OLLAMA_API_KEY>` header matches the value in `.env` and restart Caddy (`./manage.sh restart`) if `.env` was recently edited.
* **TLS certificate failure:** Check `./manage.sh logs` for Caddy ACME errors, verify `DUCKDNS_TOKEN` is valid, and confirm outbound DNS/HTTPS access is permitted by your firewall.
* **Slow initial response:** Ensure `ollama-model-init` finished warming the model (`./manage.sh status`) and check `OLLAMA_KEEP_ALIVE` (`15m`) if the model unloaded after inactivity.

---

## Author

**Name:** `Gustavo Albuquerque`  
**GitHub:** [@andregca](https://github.com/andregca)  
**Role / Project:** Cloud & AI Infrastructure Engineering

---

## License

This project is licensed under the **Apache License, Version 2.0**. See the [LICENSE](LICENSE) file for the full text, or view it online at [http://www.apache.org/licenses/LICENSE-2.0](http://www.apache.org/licenses/LICENSE-2.0).

```text
Copyright 2026 Gustavo Albuquerque (Cato Networks)

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.
```
