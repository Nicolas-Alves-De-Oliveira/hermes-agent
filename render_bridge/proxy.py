"""Restricted, authenticated bridge from Render to the local Hermes dashboard."""
import hmac
import re

from aiohttp import ClientError, ClientSession, ClientTimeout, web
from credentials import derived_profile_key

_PROFILE_PATH = re.compile(r"/api/profiles/[a-z0-9][a-z0-9_-]{0,63}/(?:soul|description|model)")
_PROFILE_GATEWAY = re.compile(r"^/p/([a-z0-9][a-z0-9_-]{0,63})(?:/|$)")
_HOP_HEADERS = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailer", "transfer-encoding", "upgrade", "host",
    "forwarded", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto",
}
_CLIENT = web.AppKey("client", ClientSession)


def _allowed(method, path):
    if path == "/api/profiles":
        return method in {"GET", "POST"}
    if not _PROFILE_PATH.fullmatch(path):
        return False
    if path.endswith("/soul"):
        return method in {"GET", "PUT"}
    return method == "PUT"


def _external_auth(request, expected):
    supplied = request.headers.get("Authorization", "")
    return hmac.compare_digest(supplied.encode(), ("Bearer " + expected).encode())


def build_app(*, gateway_url, api_key, coordinator=None, profile_api=None,
              dashboard_url=None, dashboard_token=None, ready=lambda: True):
    if not api_key or (profile_api is None and (not dashboard_url or not dashboard_token)):
        raise ValueError("Bridge credentials and a profile API must be set")
    app = web.Application(client_max_size=20 * 1024 * 1024)

    async def create_session(app):
        app[_CLIENT] = ClientSession(
            timeout=ClientTimeout(total=None, sock_connect=5, sock_read=180),
            auto_decompress=False,
            trust_env=False,
        )
        yield
        await app[_CLIENT].close()

    app.cleanup_ctx.append(create_session)

    async def forward(request):
        control = request.path == "/_profiles" or request.path.startswith("/_profiles/")
        if control:
            if not _external_auth(request, api_key):
                return web.json_response({"error": "Unauthorized"}, status=401)
            if not ready():
                return web.json_response({"error": "Profiles are still starting"}, status=503)
            target_path = request.path[len("/_profiles"):]
            if not _allowed(request.method, target_path):
                return web.json_response({"error": "Not found"}, status=404)
            if profile_api is not None:
                return await _handle_local_profiles(request, target_path, profile_api, coordinator)
            base = dashboard_url
        else:
            target_path = request.path
            base = gateway_url
        named_gateway = _PROFILE_GATEWAY.match(target_path) if not control else None
        if not control and target_path.startswith("/p/") and not named_gateway:
            return web.json_response({"error": "Not found"}, status=404)
        if named_gateway and (named_gateway.group(1) == "default" or not _external_auth(request, api_key)):
            return web.json_response({"error": "Unauthorized"}, status=401)

        headers = {
            k: v for k, v in request.headers.items()
            if k.lower() not in _HOP_HEADERS
            and not (control and k.lower() in {"authorization", "x-hermes-session-token", "cookie"})
            and not (named_gateway and k.lower() == "authorization")
        }
        if control:
            headers["X-Hermes-Session-Token"] = dashboard_token
        elif named_gateway:
            headers["Authorization"] = "Bearer " + derived_profile_key(api_key, named_gateway.group(1))
        if control and request.method in {"POST", "PUT", "DELETE"}:
            if coordinator is None:
                return web.json_response({"error": "Profile backup is unavailable"}, status=503)
            async with coordinator.lock:
                try:
                    await coordinator.store.read()
                except Exception:
                    return web.json_response({"error": "Profile backup is unavailable; no changes were made"}, status=503)
                try:
                    async with app[_CLIENT].request(
                        request.method, base + target_path, params=request.query,
                        headers=headers, data=await request.read(), allow_redirects=False,
                    ) as upstream:
                        data = await upstream.content.read(1024 * 1024 + 1)
                        if len(data) > 1024 * 1024:
                            return web.json_response({"error": "Dashboard response too large"}, status=502)
                        if 200 <= upstream.status < 300:
                            try:
                                await coordinator.save()
                            except Exception:
                                return web.json_response({
                                    "error": "Profile may have changed, but backup failed; do not retry creation before checking"
                                }, status=503)
                        return web.Response(status=upstream.status, body=data, content_type="application/json")
                except (ClientError, TimeoutError, ConnectionError):
                    return web.json_response({"error": "Dashboard unavailable; operation may have been applied"}, status=502)
        try:
            async with app[_CLIENT].request(
                request.method, base + target_path, params=request.query,
                headers=headers, data=await request.read(), allow_redirects=False,
            ) as upstream:
                outgoing = web.StreamResponse(status=upstream.status, headers={
                    k: v for k, v in upstream.headers.items()
                    if k.lower() not in _HOP_HEADERS and k.lower() != "set-cookie"
                })
                await outgoing.prepare(request)
                async for chunk in upstream.content.iter_chunked(64 * 1024):
                    await outgoing.write(chunk)
                await outgoing.write_eof()
                return outgoing
        except (ClientError, TimeoutError, ConnectionError):
            return web.json_response({"error": "Upstream unavailable"}, status=502)

    app.router.add_route("*", "/{tail:.*}", forward)
    return app


async def _handle_local_profiles(request, path, profile_api, coordinator):
    writes = request.method in {"POST", "PUT", "DELETE"}
    if writes:
        if coordinator is None:
            return web.json_response({"error": "Profile backup is unavailable"}, status=503)
        async with coordinator.lock:
            try:
                await coordinator.store.read()
            except Exception:
                return web.json_response({
                    "error": "Profile backup is unavailable; no changes were made"
                }, status=503)
            response = await _call_profile_api(request, path, profile_api)
            status, data = response
            if 200 <= status < 300:
                try:
                    await coordinator.save()
                except Exception:
                    return web.json_response({
                        "error": "Profile may have changed, but backup failed; check before retrying"
                    }, status=503)
            return web.json_response(data, status=status)
    status, data = await _call_profile_api(request, path, profile_api)
    return web.json_response(data, status=status)


async def _call_profile_api(request, path, profile_api):
    body = None
    if request.method in {"POST", "PUT", "PATCH"}:
        try:
            body = await request.json()
        except (ValueError, web.HTTPException):
            return 400, {"error": "Invalid JSON body"}
    return await profile_api.handle_request(request.method, path, body)

