import base64
import json
import unittest

from aiohttp import web
from aiohttp.test_utils import TestServer

from github_store import GitHubStore, StoreError


class GitHubStoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.private = True
        self.saved = None
        self.sha = "revision-1"
        self.authorizations = []

        async def repo(request):
            self.authorizations.append(request.headers.get("Authorization"))
            return web.json_response({"private": self.private})

        async def contents(request):
            self.authorizations.append(request.headers.get("Authorization"))
            if request.method == "GET":
                if self.saved is None:
                    return web.Response(status=404)
                return web.json_response({
                    "encoding": "base64", "content": base64.b64encode(self.saved).decode(),
                    "sha": self.sha, "type": "file",
                })
            body = await request.json()
            if self.saved is not None and body.get("sha") != self.sha:
                return web.Response(status=409)
            self.saved = base64.b64decode(body["content"])
            return web.json_response({"content": {"sha": self.sha}})

        self.server = TestServer(web.Application())
        self.server.app.router.add_get("/repos/user/data", repo)
        self.server.app.router.add_route("*", "/repos/user/data/contents/profiles/agents.json", contents)
        await self.server.start_server()
        self.store = GitHubStore(
            repository="user/data", branch="main", token="fake-token",
            api_base=str(self.server.make_url("/")).rstrip("/"),
        )
        await self.store.start()
        self.snapshot = {"version": 1, "profiles": [{"name": "lia", "description": "planner",
                         "model": "", "provider": "", "soul": "Plan"}]}

    async def asyncTearDown(self):
        await self.store.close()
        await self.server.close()

    async def test_writes_and_reads_private_repository(self):
        self.assertIsNone(await self.store.read())
        await self.store.write(self.snapshot)
        self.assertEqual(await self.store.read(), self.snapshot)
        self.assertNotIn(b"fake-token", self.saved)
        self.assertTrue(all(x == "Bearer fake-token" for x in self.authorizations))

    async def test_refuses_public_repo_before_sending_data(self):
        self.private = False
        with self.assertRaises(StoreError):
            await self.store.write(self.snapshot)
        self.assertIsNone(self.saved)

    async def test_does_not_replace_nonempty_backup_with_empty_snapshot(self):
        await self.store.write(self.snapshot)
        previous = self.saved
        with self.assertRaises(StoreError):
            await self.store.write({"version": 1, "profiles": []})
        self.assertEqual(self.saved, previous)

    async def test_rejects_invalid_repository(self):
        with self.assertRaises(ValueError):
            GitHubStore(repository="../bad", branch="main", token="x")


if __name__ == "__main__":
    unittest.main()

