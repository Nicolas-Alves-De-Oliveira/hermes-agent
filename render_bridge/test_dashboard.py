import unittest

from aiohttp import web
from aiohttp.test_utils import TestServer

from dashboard import DashboardClient, DashboardError


class DashboardTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls = []
        self.model_set = True

        async def profiles(request):
            self.calls.append((request.method, request.path, request.headers.get("X-Hermes-Session-Token")))
            if request.method == "GET":
                return web.json_response({"profiles": [{"name": "lia"}]})
            self.created = await request.json()
            return web.json_response({"ok": True, "model_set": self.model_set})

        async def soul(request):
            self.calls.append((request.method, request.path, request.headers.get("X-Hermes-Session-Token")))
            return web.json_response({"content": "Planeje"})

        self.server = TestServer(web.Application())
        self.server.app.router.add_route("*", "/api/profiles", profiles)
        self.server.app.router.add_get("/api/profiles/{name}/soul", soul)
        await self.server.start_server()
        self.dashboard = DashboardClient(str(self.server.make_url("/")).rstrip("/"), "internal")
        await self.dashboard.start()

    async def asyncTearDown(self):
        await self.dashboard.close()
        await self.server.close()

    async def test_authenticated_list_and_soul(self):
        self.assertEqual(await self.dashboard.list_profiles(), [{"name": "lia"}])
        self.assertEqual(await self.dashboard.get_soul("lia"), "Planeje")
        self.assertEqual(self.calls, [("GET", "/api/profiles", "internal"),
                                      ("GET", "/api/profiles/lia/soul", "internal")])

    async def test_restores_profile_from_default(self):
        await self.dashboard.create({"name": "lia", "description": "planner", "soul": "Plan",
                                     "model": "auto:smart", "provider": "custom"})
        self.assertEqual(self.created["name"], "lia")
        self.assertEqual(self.created["soul"], "Plan")
        self.assertTrue(self.created["clone_from_default"])
        self.assertEqual(self.created["model"], "auto:smart")

    async def test_rejects_bad_profile_name(self):
        with self.assertRaises(DashboardError):
            await self.dashboard.get_soul("../secret")

    async def test_default_model_restore_does_not_require_explicit_assignment(self):
        self.model_set = False
        await self.dashboard.create({"name": "lia", "description": "", "soul": "",
                                     "model": "auto:smart", "provider": "custom"}, inherit_model=True)
        self.assertNotIn("model", self.created)


if __name__ == "__main__":
    unittest.main()

