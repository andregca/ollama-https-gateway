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
    raw_header_lines = "\n".join(f"{k}: {redact(v)}" for k, v in request.headers.items())
    decoded_body = redact(raw_body.decode("utf-8", errors="replace"))
    raw_http_message = (
        f"{request.method} {redact(request.path_qs)} HTTP/{request.version.major}.{request.version.minor}\n"
        f"{raw_header_lines}\n\n"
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
    header_lines = "\n".join(f"{k}: {redact(v)}" for k, v in resp_headers.items())
    decoded_body = redact(resp_body.decode("utf-8", errors="replace"))
    raw_http_response = (
        f"HTTP/1.1 {status}\n"
        f"{header_lines}\n\n"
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
