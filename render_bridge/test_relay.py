import unittest

from aiohttp.test_utils import TestClient, TestServer

from relay import RelayHub


class MemoryStore:
    def __init__(self):
        self.value = None

    async def start(self):
        pass

    async def close(self):
        pass

    async def read(self):
        return self.value

    async def write(self, value):
        self.value = value


class RelayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.store = MemoryStore()
        self.client = TestClient(TestServer(RelayHub(
            api_key="workspace-key",
            mini_token="worker-key",
            config={
                "api_server_key": "workspace-key",
                "freeapi_api_key": "provider-key",
                "freeapi_base_url": "https://example.invalid/v1",
                "freeapi_model": "auto:smart",
                "plugins": [],
            },
            store=self.store,
        ).app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()

    async def test_health_reports_disconnected_worker(self):
        response = await self.client.get("/health")
        self.assertEqual(response.status, 503)
        self.assertEqual((await response.json())["worker"], "disconnected")

    async def test_authenticated_worker_connects_and_receives_boot_config(self):
        ws = await self.client.ws_connect(
            "/mini/connect", headers={"Authorization": "Bearer worker-key"}
        )
        hello = await ws.receive_json()
        self.assertEqual(hello["type"], "hello")
        self.assertEqual(hello["config"]["freeapi_model"], "auto:smart")
        await ws.send_json({"type": "ready", "snapshot": {"version": 1, "profiles": []}})
        await ws.receive_json()
        response = await self.client.get("/health")
        self.assertEqual(response.status, 200)
        self.assertEqual((await response.json())["worker"], "online")
        await ws.close()


if __name__ == "__main__":
    unittest.main()

