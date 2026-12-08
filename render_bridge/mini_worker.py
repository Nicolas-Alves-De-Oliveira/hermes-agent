"""Hermes Mini: runs Hermes locally and maintains an authenticated Render tunnel."""
import asyncio
import base64
import json
import os
import shutil
import sys
from pathlib import Path

from aiohttp import ClientSession, ClientTimeout, WSMsgType

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coordinator import Coordinator
from profile_api import LocalProfileAPI
from snapshot import parse_snapshot

_HOP_HEADERS = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailer", "transfer-encoding", "upgrade", "host",
    "forwarded", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto",
    "set-cookie",
}
_MAX_BODY = 10 * 1024 * 1024


class MemoryStore:
    def __init__(self, snapshot, redact):
        self.redact = redact
        self.value = parse_snapshot(snapshot, redact) if snapshot is not None else None

    async def read(self):
        return self.value

    async def write(self, value):
        self.value = parse_snapshot(value, self.redact)


def _load_env(path):
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _header_list(headers):
    return [
        (key, value) for key, value in headers
        if key.lower() not in _HOP_HEADERS
    ]


class HermesMini:
    def __init__(self, home):
        self.home = Path(home)
        self.home.mkdir(parents=True, exist_ok=True)
        self.gateway = None
        self.gateway_log = None
        self.profile_api = None
        self.coordinator = None
        self.session = ClientSession(
            timeout=ClientTimeout(total=None, sock_connect=10, sock_read=None),
            auto_decompress=False,
            trust_env=False,
        )
        self.send_lock = asyncio.Lock()

    async def close(self):
        await self._stop_gateway()
        await self.session.close()

    async def run(self, url, token):
        delay = 3
        while True:
            try:
                async with self.session.ws_connect(
                    url,
                    headers={"Authorization": "Bearer " + token},
                    heartbeat=20,
                    max_msg_size=2 * _MAX_BODY,
                    timeout=ClientTimeout(total=None, sock_connect=15),
                ) as ws:
                    print("Conexão com Hermes Cloud aberta; aguardando sincronização.", flush=True)
                    delay = 3
                    await self._serve(ws)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print("Hermes Cloud indisponível; nova tentativa em %s s (%s)." % (delay, type(exc).__name__), flush=True)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)

    async def _serve(self, ws):
        async for message in ws:
            if message.type == WSMsgType.TEXT:
                try:
                    payload = json.loads(message.data)
                except (TypeError, ValueError):
                    continue
                if payload.get("type") == "hello":
                    await self._initialize(payload, ws)
                elif payload.get("type") == "ready_ack":
                    backup = "pronto" if payload.get("backup_ready") else "indisponível"
                    print("Hermes Mini online. Backup GitHub: " + backup + ".", flush=True)
                elif payload.get("type") == "request":
                    asyncio.create_task(self._handle_request(ws, payload))
            elif message.type in {WSMsgType.ERROR, WSMsgType.CLOSE}:
                break

    async def _initialize(self, hello, ws):
        config = hello.get("config")
        if not isinstance(config, dict):
            raise RuntimeError("Invalid cloud configuration")
        required = ("api_server_key", "freeapi_api_key", "freeapi_base_url", "freeapi_model")
        if any(not isinstance(config.get(key), str) or not config[key] for key in required):
            raise RuntimeError("Cloud configuration is incomplete")
        if self.gateway is not None:
            await self._stop_gateway()

        env = dict(os.environ)
        env.update({
            "HOME": str(self.home),
            "HERMES_HOME": str(self.home),
            "API_SERVER_KEY": config["api_server_key"],
            "API_SERVER_ENABLED": "true",
            "API_SERVER_HOST": "127.0.0.1",
            "API_SERVER_PORT": "8642",
            "HERMES_MODEL_API_KEY": config["freeapi_api_key"],
        })
        os.environ["HOME"] = str(self.home)
        os.environ["HERMES_HOME"] = str(self.home)
        telegram = config.get("telegram_bot_token") or ""
        if telegram:
            env["TELEGRAM_BOT_TOKEN"] = telegram
            env["TELEGRAM_ALLOWED_USERS"] = config.get("telegram_allowed_users", "")
            plugins = ["telegram-platform"]
        else:
            env.pop("TELEGRAM_BOT_TOKEN", None)
            plugins = []

        from agent.redact import redact_sensitive_text
        redact = lambda value: redact_sensitive_text(value, force=True)
        await self._config("plugins.enabled", json.dumps(plugins), env)
        for key, value in (
            ("model.provider", "custom"),
            ("model.default", config["freeapi_model"]),
            ("model.base_url", config["freeapi_base_url"]),
            ("model.api_key", "${HERMES_MODEL_API_KEY}"),
            ("gateway.multiplex_profiles", "true"),
        ):
            await self._config(key, value, env)

        self.profile_api = LocalProfileAPI(self.home, redact)
        initial = hello.get("snapshot") if hello.get("backup_read_ok") else None
        self.memory_store = MemoryStore(initial, redact)
        self.coordinator = Coordinator(
            self.profile_api, self.memory_store, redact,
            ensure_key=lambda name: self._ensure_profile_key(name, config["api_server_key"]),
        )
        await self.coordinator.restore()
        self._start_gateway(env)
        await self._wait_gateway()
        await ws.send_json({"type": "ready", "snapshot": await self.coordinator.current()})

    async def _config(self, key, value, env):
        executable = shutil.which("hermes")
        if not executable:
            candidate = Path(sys.executable).parent / ("hermes.exe" if os.name == "nt" else "hermes")
            executable = str(candidate) if candidate.exists() else None
        if not executable:
            raise RuntimeError("Hermes CLI was not found in the local environment")
        process = await asyncio.create_subprocess_exec(
            executable, "config", "set", key, value,
            env=env,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        if await process.wait() != 0:
            raise RuntimeError("Hermes could not save local model configuration")

    def _start_gateway(self, env):
        executable = shutil.which("hermes")
        if not executable:
            executable = str(Path(sys.executable).parent / ("hermes.exe" if os.name == "nt" else "hermes"))
        log_dir = self.home / "logs"
        log_dir.mkdir(exist_ok=True)
        self.gateway_log = (log_dir / "gateway.log").open("ab")
        self.gateway = asyncio.create_task(self._spawn_gateway(executable, env))

    async def _spawn_gateway(self, executable, env):
        self.gateway_process = await asyncio.create_subprocess_exec(
            executable, "gateway", "run", env=env,
            stdout=self.gateway_log,
            stderr=asyncio.subprocess.STDOUT,
        )
        return await self.gateway_process.wait()

    async def _wait_gateway(self):
        deadline = asyncio.get_running_loop().time() + 120
        while asyncio.get_running_loop().time() < deadline:
            if self.gateway is not None and self.gateway.done():
                raise RuntimeError("Hermes Gateway stopped during startup")
            process = getattr(self, "gateway_process", None)
            if process is not None and process.returncode is not None:
                raise RuntimeError("Hermes Gateway stopped during startup")
            try:
                reader, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", 8642), 1)
                writer.close()
                await writer.wait_closed()
                return
            except (OSError, asyncio.TimeoutError):
                await asyncio.sleep(1)
        raise RuntimeError("Hermes Gateway did not open its local API port")

    async def _stop_gateway(self):
        process = getattr(self, "gateway_process", None)
        if process is not None and process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=10)
            except asyncio.TimeoutError:
                process.kill()
                await process.wait()
        task = self.gateway
        if task is not None and not task.done():
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=1)
            except asyncio.TimeoutError:
                pass
        self.gateway = None
        self.gateway_process = None
        if self.gateway_log:
            self.gateway_log.close()
            self.gateway_log = None

    def _ensure_profile_key(self, name, api_key):
        from credentials import ensure_profile_key
        ensure_profile_key(self.home, name, api_key)

    async def _handle_request(self, ws, message):
        request_id = message.get("id")
        try:
            if message.get("profile"):
                await self._handle_profile(ws, message)
            else:
                await self._handle_gateway(ws, message)
        except Exception:
            await self._send(ws, {
                "type": "response", "id": request_id, "status": 502,
                "headers": [["Content-Type", "application/json"]],
                "body": base64.b64encode(b'{"error":"Hermes Mini request failed"}').decode("ascii"),
            })

    async def _handle_profile(self, ws, message):
        method, path = message.get("method", ""), message.get("path", "")
        if not isinstance(path, str) or "?" in path:
            path = path.split("?", 1)[0]
        body = self._decode_body(message.get("body", ""))
        body_obj = None
        if method in {"POST", "PUT", "PATCH"}:
            try:
                body_obj = json.loads(body) if body else {}
            except (TypeError, ValueError):
                await self._profile_response(ws, message, 400, {"error": "Invalid JSON body"})
                return
        if method in {"POST", "PUT", "DELETE"}:
            async with self.coordinator.lock:
                status, data = await self.profile_api.handle_request(method, path, body_obj)
                snapshot = None
                if 200 <= status < 300:
                    await self.coordinator.save()
                    snapshot = await self.coordinator.current()
                await self._profile_response(ws, message, status, data, snapshot)
        else:
            status, data = await self.profile_api.handle_request(method, path, body_obj)
            await self._profile_response(ws, message, status, data)

    async def _profile_response(self, ws, request, status, data, snapshot=None):
        response = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        payload = {
            "type": "response", "id": request.get("id"), "status": status,
            "headers": [["Content-Type", "application/json; charset=utf-8"], ["Content-Length", str(len(response))]],
            "body": base64.b64encode(response).decode("ascii"),
        }
        if snapshot is not None:
            payload["snapshot"] = snapshot
        await self._send(ws, payload)

    async def _handle_gateway(self, ws, message):
        path = message.get("path", "")
        if not isinstance(path, str) or not path.startswith("/") or path.startswith("//"):
            raise ValueError("Invalid gateway path")
        body = self._decode_body(message.get("body", ""))
        headers = _header_list(message.get("headers", []))
        async with self.session.request(
            message.get("method", "GET"),
            "http://127.0.0.1:8642" + path,
            headers=headers,
            data=body,
            allow_redirects=False,
        ) as response:
            response_headers = _header_list(response.headers.items())
            await self._send(ws, {
                "type": "response", "id": message.get("id"),
                "status": response.status, "headers": response_headers,
            })
            async for chunk in response.content.iter_chunked(64 * 1024):
                await self._send(ws, {
                    "type": "chunk", "id": message.get("id"),
                    "data": base64.b64encode(chunk).decode("ascii"),
                })
        await self._send(ws, {"type": "end", "id": message.get("id")})

    @staticmethod
    def _decode_body(value):
        if not isinstance(value, str):
            raise ValueError("Invalid request body")
        body = base64.b64decode(value, validate=True)
        if len(body) > _MAX_BODY:
            raise ValueError("Request body too large")
        return body

    async def _send(self, ws, message):
        async with self.send_lock:
            if not ws.closed:
                await ws.send_json(message)


async def main():
    project_dir = Path(__file__).resolve().parents[2]
    _load_env(project_dir / ".env")
    url = os.environ.get("HERMES_MINI_URL", "").strip()
    token = os.environ.get("HERMES_MINI_TOKEN", "").strip()
    if not url or not token:
        raise RuntimeError("Set HERMES_MINI_URL and HERMES_MINI_TOKEN in the local .env file")
    home = Path(os.environ.get("HERMES_HOME", str(project_dir / "data")))
    app = HermesMini(home)
    try:
        await app.run(url, token)
    finally:
        await app.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        print("Hermes Mini parou: " + type(exc).__name__, file=sys.stderr, flush=True)
        raise SystemExit(1)

