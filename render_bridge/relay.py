"""Lightweight Render relay for a Hermes Agent running on a user's PC."""
import asyncio
import base64
import hmac
import json
import os
import re
import uuid

from aiohttp import web

from credentials import derived_profile_key
from github_store import GitHubStore

_MAX_BODY = 10 * 1024 * 1024
_HOP_HEADERS = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailer", "transfer-encoding", "upgrade", "host",
    "forwarded", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto",
}
_PROFILE_PATH = re.compile(r"/api/profiles/[a-z0-9][a-z0-9_-]{0,63}/(?:soul|description|model)")
_PROFILE_GATEWAY = re.compile(r"^/p/([a-z0-9][a-z0-9_-]{0,63})(?:/|$)")


def _allowed_profile_route(method, path):
    if path == "/api/profiles":
        return method in {"GET", "POST"}
    if not _PROFILE_PATH.fullmatch(path):
        return False
    if path.endswith("/soul"):
        return method in {"GET", "PUT"}
    return method == "PUT"


def _bearer_matches(request, expected):
    supplied = request.headers.get("Authorization", "")
    return hmac.compare_digest(supplied.encode(), ("Bearer " + expected).encode())


def _clean_headers(headers, *, control=False):
    cleaned = []
    for key, value in headers.items():
        lowered = key.lower()
        if lowered in _HOP_HEADERS or lowered == "set-cookie":
            continue
        if control and lowered in {"authorization", "cookie", "x-hermes-session-token"}:
            continue
        cleaned.append((key, value))
    return cleaned


class RelayHub:
    def __init__(self, *, api_key, mini_token, config, store):
        if not api_key or not mini_token:
            raise ValueError("Relay credentials are required")
        self.api_key = api_key
        self.mini_token = mini_token
        self.config = config
        self.store = store
        self.worker = None
        self.worker_ready = False
        self.backup_ready = False
        self.pending = {}
        self.send_lock = asyncio.Lock()
        self.profile_lock = asyncio.Lock()
        self.app = web.Application(client_max_size=_MAX_BODY)
        self.app.on_startup.append(self._startup)
        self.app.on_cleanup.append(self._cleanup)
        self.app.router.add_get("/mini/connect", self._connect_worker)
        self.app.router.add_route("*", "/{tail:.*}", self._http)

    async def _startup(self, _app):
        await self.store.start()

    async def _cleanup(self, _app):
        await self._disconnect_worker()
        await self.store.close()

    async def _connect_worker(self, request):
        if not _bearer_matches(request, self.mini_token):
            return web.json_response({"error": "Unauthorized"}, status=401)
        if self.worker is not None and not self.worker.closed:
            return web.json_response({"error": "Hermes Mini already connected"}, status=409)

        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=2 * _MAX_BODY)
        await ws.prepare(request)
        self.worker = ws
        self.worker_ready = False
        self.backup_ready = False
        try:
            try:
                saved = await self.store.read()
                backup_read_ok = True
            except Exception:
                saved = None
                backup_read_ok = False
            await ws.send_json({
                "type": "hello",
                "version": 1,
                "config": self.config,
                "snapshot": saved,
                "backup_read_ok": backup_read_ok,
            })
            async for message in ws:
                if message.type == web.WSMsgType.TEXT:
                    await self._worker_message(ws, message.data, backup_read_ok)
                elif message.type in {web.WSMsgType.ERROR, web.WSMsgType.CLOSE}:
                    break
        finally:
            if self.worker is ws:
                await self._disconnect_worker()
        return ws

    async def _worker_message(self, ws, raw, backup_read_ok):
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError):
            return
        if payload.get("type") == "ready":
            backup_ok = backup_read_ok
            if backup_ok:
                try:
                    await self.store.write(payload.get("snapshot"))
                except Exception:
                    backup_ok = False
            self.worker_ready = True
            self.backup_ready = backup_ok
            await ws.send_json({"type": "ready_ack", "backup_ready": backup_ok})
            return
        request_id = payload.get("id")
        queue = self.pending.get(request_id) if isinstance(request_id, str) else None
        if queue is not None:
            queue.put_nowait(payload)

    async def _disconnect_worker(self):
        self.worker_ready = False
        self.backup_ready = False
        worker, self.worker = self.worker, None
        for queue in self.pending.values():
            queue.put_nowait({"type": "error", "error": "worker-disconnected"})
        if worker is not None and not worker.closed:
            await worker.close()

    def _offline(self):
        return web.json_response({
            "error": "Hermes Mini está desconectado. Inicie iniciar.bat na máquina do agente.",
            "code": "HERMES_MINI_OFFLINE",
        }, status=503)

    async def _status(self, _request):
        online = bool(self.worker_ready and self.worker is not None and not self.worker.closed)
        body = {
            "status": "ok" if online else "offline",
            "platform": "hermes-agent",
            "worker": "online" if online else "disconnected",
            "backup": "ready" if self.backup_ready else "unavailable",
        }
        return web.json_response(body, status=200 if online else 503)

    async def _http(self, request):
        if request.path in {"/health", "/mini/status"} and request.method == "GET":
            return await self._status(request)

        control = request.path == "/_profiles" or request.path.startswith("/_profiles/")
        if control:
            if not _bearer_matches(request, self.api_key):
                return web.json_response({"error": "Unauthorized"}, status=401)
            target_path = request.path[len("/_profiles"):] or "/"
            if not _allowed_profile_route(request.method, target_path):
                return web.json_response({"error": "Not found"}, status=404)
        else:
            target_path = request.path
            named_profile = _PROFILE_GATEWAY.match(target_path)
            if target_path.startswith("/p/") and not named_profile:
                return web.json_response({"error": "Not found"}, status=404)
            if named_profile and (
                named_profile.group(1) == "default" or not _bearer_matches(request, self.api_key)
            ):
                return web.json_response({"error": "Unauthorized"}, status=401)

        if not self.worker_ready or self.worker is None or self.worker.closed:
            return self._offline()

        writing_profile = control and request.method in {"POST", "PUT", "DELETE"}
        if writing_profile and not self.backup_ready:
            return web.json_response({"error": "Backup do GitHub indisponível; nenhuma alteração foi enviada."}, status=503)
        if writing_profile:
            async with self.profile_lock:
                try:
                    await self.store.read()
                except Exception:
                    self.backup_ready = False
                    return web.json_response({"error": "Backup do GitHub indisponível; nenhuma alteração foi enviada."}, status=503)
                return await self._exchange(request, target_path, control, named_profile=None, write_profile=True)
        return await self._exchange(
            request, target_path, control,
            named_profile=None if control else _PROFILE_GATEWAY.match(target_path),
            write_profile=False,
        )

    async def _exchange(self, request, target_path, control, named_profile, write_profile):
        body = await request.read()
        if len(body) > _MAX_BODY:
            return web.json_response({"error": "Request too large"}, status=413)
        headers = _clean_headers(request.headers, control=control)
        if named_profile:
            headers = [(k, v) for k, v in headers if k.lower() != "authorization"]
            headers.append(("Authorization", "Bearer " + derived_profile_key(self.api_key, named_profile.group(1))))
        request_id = uuid.uuid4().hex
        queue = asyncio.Queue()
        self.pending[request_id] = queue
        message = {
            "type": "request",
            "id": request_id,
            "method": request.method,
            "path": target_path + (("?" + request.rel_url.raw_query_string) if request.rel_url.raw_query_string else ""),
            "headers": headers,
            "body": base64.b64encode(body).decode("ascii"),
            "profile": control,
        }
        try:
            async with self.send_lock:
                worker = self.worker
                if worker is None or worker.closed or not self.worker_ready:
                    return self._offline()
                await worker.send_json(message)
            first = await asyncio.wait_for(queue.get(), timeout=300)
            if first.get("type") == "error":
                return self._offline()
            if first.get("type") != "response":
                return web.json_response({"error": "Invalid response from Hermes Mini"}, status=502)
            status = int(first.get("status", 502))
            response_headers = {
                key: value for key, value in first.get("headers", [])
                if key.lower() not in _HOP_HEADERS and key.lower() != "set-cookie"
            }
            if control:
                try:
                    response_body = base64.b64decode(first.get("body", ""), validate=True)
                except (ValueError, TypeError):
                    return web.json_response({"error": "Invalid response from Hermes Mini"}, status=502)
                if write_profile and 200 <= status < 300:
                    try:
                        await self.store.write(first.get("snapshot"))
                    except Exception:
                        self.backup_ready = False
                        return web.json_response({
                            "error": "O perfil pode ter sido criado localmente, mas o backup falhou. Confira antes de repetir.",
                            "code": "HERMES_BACKUP_FAILED",
                        }, status=503)
                return web.Response(status=status, body=response_body, headers=response_headers)

            outgoing = web.StreamResponse(status=status, headers=response_headers)
            await outgoing.prepare(request)
            while True:
                chunk = await asyncio.wait_for(queue.get(), timeout=300)
                if chunk.get("type") == "error":
                    break
                if chunk.get("type") == "end":
                    break
                if chunk.get("type") != "chunk":
                    continue
                try:
                    data = base64.b64decode(chunk.get("data", ""), validate=True)
                except (ValueError, TypeError):
                    break
                await outgoing.write(data)
            await outgoing.write_eof()
            return outgoing
        except (asyncio.TimeoutError, ConnectionError, RuntimeError, web.HTTPException):
            return web.json_response({"error": "Hermes Mini não respondeu a tempo."}, status=504)
        finally:
            self.pending.pop(request_id, None)


def main():
    def required(name):
        value = os.environ.get(name, "").strip()
        if not value:
            raise RuntimeError("Missing environment variable " + name)
        return value

    api_key = required("API_SERVER_KEY")
    mini_token = required("HERMES_MINI_TOKEN")
    store = GitHubStore(
        repository=required("HERMES_DATA_REPOSITORY"),
        branch=required("HERMES_DATA_BRANCH"),
        token=required("HERMES_DATA_GITHUB_TOKEN"),
    )
    config = {
        "api_server_key": api_key,
        "freeapi_api_key": required("FREEAPI_API_KEY"),
        "freeapi_base_url": required("FREEAPI_BASE_URL"),
        "freeapi_model": required("FREEAPI_MODEL"),
        "telegram_bot_token": os.environ.get("TELEGRAM_BOT_TOKEN", ""),
        "telegram_allowed_users": os.environ.get("TELEGRAM_ALLOWED_USERS", ""),
    }
    app = RelayHub(api_key=api_key, mini_token=mini_token, config=config, store=store).app
    web.run_app(app, host="0.0.0.0", port=int(os.environ.get("PORT", "10000")), access_log=None)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("[hermes-mini-relay] Startup failed: " + type(exc).__name__, flush=True)
        raise SystemExit(1)

