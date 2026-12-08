import asyncio
import unittest

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from proxy import build_app
from credentials import derived_profile_key


class FakeStore:
    async def read(self):
        return None


class FakeCoordinator:
    def __init__(self):
        self.lock = asyncio.Lock()
        self.store = FakeStore()
        self.saves = 0
        self.fail_save = False

    async def save(self):
        if self.fail_save:
            raise RuntimeError("private data must not be exposed")
        self.saves += 1


class ProxyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls = []

        async def gateway(req):
            self.calls.append(("gateway", req.path, req.headers.get("Authorization")))
            return web.json_response({"gateway": True})

        async def dashboard(req):
            self.calls.append(("dashboard", req.path, req.headers.get("X-Hermes-Session-Token")))
            return web.json_response({"profiles": [{"name": "lia"}]})

        self.gateway = TestServer(web.Application())
        self.gateway.app.router.add_route("*", "/{tail:.*}", gateway)
        await self.gateway.start_server()
        self.dashboard = TestServer(web.Application())
        self.dashboard.app.router.add_route("*", "/{tail:.*}", dashboard)
        await self.dashboard.start_server()
        self.coordinator = FakeCoordinator()
        self.proxy = TestClient(TestServer(build_app(
            gateway_url=str(self.gateway.make_url("/")).rstrip("/"),
            dashboard_url=str(self.dashboard.make_url("/")).rstrip("/"),
            api_key="external-secret",
            dashboard_token="internal-secret",
            coordinator=self.coordinator,
        )))
        await self.proxy.start_server()

    async def asyncTearDown(self):
        await self.proxy.close()
        await self.gateway.close()
        await self.dashboard.close()

    async def test_gateway_preserves_auth(self):
        response = await self.proxy.get("/health", headers={"Authorization": "Bearer external-secret"})
        self.assertEqual(response.status, 200)
        self.assertEqual(self.calls, [("gateway", "/health", "Bearer external-secret")])

    async def test_profile_routes_require_auth_and_never_leak_internal_token(self):
        response = await self.proxy.get("/_profiles/api/profiles")
        self.assertEqual(response.status, 401)
        self.assertEqual(self.calls, [])
        response = await self.proxy.get("/_profiles/api/profiles", headers={"Authorization": "Bearer external-secret"})
        self.assertEqual(response.status, 200)
        self.assertEqual(await response.json(), {"profiles": [{"name": "lia"}]})
        self.assertEqual(self.calls, [("dashboard", "/api/profiles", "internal-secret")])
        self.assertNotIn("internal-secret", str(response.headers))

    async def test_restricts_dashboard_surface(self):
        for path in ("/_profiles/", "/_profiles/api/config", "/_profiles/api/profiles/lia/open-terminal"):
            response = await self.proxy.get(path, headers={"Authorization": "Bearer external-secret"})
            self.assertEqual(response.status, 404)
        self.assertEqual(self.calls, [])

    async def test_forwards_allowed_profile_writes(self):
        response = await self.proxy.put(
            "/_profiles/api/profiles/lia/soul",
            json={"content": "Planeje o dia"},
            headers={"Authorization": "Bearer external-secret"},
        )
        self.assertEqual(response.status, 200)
        self.assertEqual(self.calls, [("dashboard", "/api/profiles/lia/soul", "internal-secret")])
        self.assertEqual(self.coordinator.saves, 1)

    async def test_reports_failed_backup_without_leaking_error(self):
        self.coordinator.fail_save = True
        response = await self.proxy.put(
            "/_profiles/api/profiles/lia/soul", json={"content": "Plan"},
            headers={"Authorization": "Bearer external-secret"},
        )
        self.assertEqual(response.status, 503)
        self.assertNotIn("private data", await response.text())
        self.assertEqual(len(self.calls), 1)

    async def test_proxy_refuses_empty_key(self):
        with self.assertRaises(ValueError):
            build_app(gateway_url="http://localhost:1", dashboard_url="http://localhost:2", api_key="", dashboard_token="x")

    async def test_named_profile_chat_uses_derived_scoped_key(self):
        response = await self.proxy.post("/p/lia/v1/chat/completions",
            headers={"authorization": "Bearer external-secret"}, json={"messages": []})
        self.assertEqual(response.status, 200)
        self.assertEqual(self.calls, [(
            "gateway", "/p/lia/v1/chat/completions",
            "Bearer " + derived_profile_key("external-secret", "lia"),
        )])
        self.calls.clear()
        response = await self.proxy.post("/p/lia/v1/chat/completions", json={"messages": []})
        self.assertEqual(response.status, 401)
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()

