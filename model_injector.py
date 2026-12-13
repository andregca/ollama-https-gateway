import json
import os
from aiohttp import web, ClientSession, ClientTimeout

OLLAMA_URL = os.getenv("OLLAMA_URL", "http://ollama:11434")
DEFAULT_MODEL = os.getenv("ACTIVE_MODEL", "qwen3.5:4b")
DISABLE_THINKING = os.getenv("DISABLE_THINKING", "true").lower() == "true"

async def proxy_handler(request: web.Request) -> web.StreamResponse:
    target_url = f"{OLLAMA_URL}{request.path_qs}"
    headers = {k: v for k, v in request.headers.items() if k.lower() not in ("host", "content-length")}
    body = await request.read()

    # Inject default model (and optional think=false) into JSON payloads
    if body and "application/json" in request.headers.get("Content-Type", ""):
        try:
            payload = json.loads(body)
            if isinstance(payload, dict):
                if not payload.get("model"):
                    payload["model"] = DEFAULT_MODEL
                if DISABLE_THINKING and "think" not in payload:
                    payload["think"] = False
                body = json.dumps(payload).encode("utf-8")
        except json.JSONDecodeError:
            pass

    timeout = ClientTimeout(total=3600)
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

            async for chunk in upstream.content.iter_any():
                await resp.write(chunk)

            await resp.write_eof()
            return resp

app = web.Application()
app.router.add_route("*", "/{path:.*}", proxy_handler)

if __name__ == "__main__":
    web.run_app(app, host="0.0.0.0", port=8000)

