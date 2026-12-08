import base64
import copy
import unittest

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from coordinator import Coordinator
from dashboard import DashboardClient
from github_store import GitHubStore
from proxy import build_app


class FullFlowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.saved = None
        self.profile_data = {}
        self.keys = []
        self.token = "test-only-token"

        async def repo(request):
            return web.json_response({"private": True})

        async def file(request):
            if request.method == "GET":
                if self.saved is None:
                    return web.Response(status=404)
                return web.json_response({"type": "file", "encoding": "base64", "sha": "x",
                                          "content": base64.b64encode(self.saved).decode()})
            self.saved = base64.b64decode((await request.json())["content"])
            return web.json_response({"ok": True})

        async def profiles(request):
            if request.headers.get("X-Hermes-Session-Token") != "internal":
                return web.Response(status=401)
            if request.method == "GET":
                return web.json_response({"profiles": [
                    {"name": "default", "is_default": True, "model": "auto:smart", "provider": "custom"},
                    *[{"name": name, "description": p["description"], "model": p["model"], "provider": p["provider"]}
                      for name, p in self.profile_data.items()],
                ]})
            body = await request.json()
            name = body["name"]
            self.profile_data[name] = {
                "name": name, "description": body.get("description", ""),
                "soul": body.get("soul", "Default instructions"),
                "model": body.get("model", "auto:smart"), "provider": body.get("provider", "custom"),
            }
            return web.json_response({"ok": True, "name": name, "path": "/opt/data/profiles/" + name,
                                      "model_set": bool(body.get("model"))})

        async def soul(request):
            if request.headers.get("X-Hermes-Session-Token") != "internal":
                return web.Response(status=401)
            name = request.match_info["name"]
            if request.method == "GET":
                return web.json_response({"content": self.profile_data[name]["soul"]})
            self.profile_data[name]["soul"] = (await request.json())["content"]
            return web.json_response({"ok": True})

        async def gateway(request):
            return web.json_response({"status": "ok"})

        self.github = TestServer(web.Application())
        self.github.app.router.add_get("/repos/user/data", repo)
        self.github.app.router.add_route("*", "/repos/user/data/contents/profiles/agents.json", file)
        await self.github.start_server()
        self.dash_server = TestServer(web.Application())
        self.dash_server.app.router.add_route("*", "/api/profiles", profiles)
        self.dash_server.app.router.add_route("*", "/api/profiles/{name}/soul", soul)
        await self.dash_server.start_server()
        self.gateway = TestServer(web.Application())
        self.gateway.app.router.add_route("*", "/{tail:.*}", gateway)
        await self.gateway.start_server()
        self.dashboard = DashboardClient(str(self.dash_server.make_url("/")).rstrip("/"), "internal")
        self.store = GitHubStore(repository="user/data", branch="main", token=self.token,
                                 api_base=str(self.github.make_url("/")).rstrip("/"))
        await self.dashboard.start()
        await self.store.start()
        self.coordinator = Coordinator(self.dashboard, self.store, lambda x: x, ensure_key=self.keys.append)
        self.proxy = TestClient(TestServer(build_app(
            gateway_url=str(self.gateway.make_url("/")).rstrip("/"),
            dashboard_url=str(self.dash_server.make_url("/")).rstrip("/"),
            api_key="external", dashboard_token="internal", coordinator=self.coordinator,
        )))
        await self.proxy.start_server()

    async def asyncTearDown(self):
        await self.proxy.close()
        await self.dashboard.close()
        await self.store.close()
        await self.gateway.close()
        await self.dash_server.close()
        await self.github.close()

    async def test_create_update_backup_and_restore(self):
        await self.coordinator.restore()
        headers = {"Authorization": "Bearer external"}
        response = await self.proxy.post("/_profiles/api/profiles", json={"name": "lia"}, headers=headers)
        self.assertEqual(response.status, 200, await response.text())
        response = await self.proxy.put("/_profiles/api/profiles/lia/soul",
                                        json={"content": "Ajude no planejamento"}, headers=headers)
        self.assertEqual(response.status, 200, await response.text())
        self.assertNotIn(self.token.encode(), self.saved)
        expected = copy.deepcopy(self.profile_data["lia"])
        self.profile_data.clear()
        await self.coordinator.restore()
        self.assertEqual(self.profile_data["lia"], expected)
        self.assertIn("lia", self.keys)


if __name__ == "__main__":
    unittest.main()

