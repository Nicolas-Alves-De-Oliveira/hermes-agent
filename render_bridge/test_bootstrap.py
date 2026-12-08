import unittest

from bootstrap import initialize


class BootstrapTests(unittest.IsolatedAsyncioTestCase):
    async def test_configures_restores_then_starts_gateway(self):
        events = []
        class Coordinator:
            async def restore(self):
                events.append("restore")
        async def configure():
            events.append("configure")
        async def start_dashboard():
            events.append("dashboard")
        async def wait_dashboard():
            events.append("ready")
        async def start_gateway():
            events.append("gateway")
        await initialize(configure, start_dashboard, wait_dashboard, Coordinator(), start_gateway)
        self.assertEqual(events, ["configure", "dashboard", "ready", "restore", "gateway"])

    async def test_does_not_start_gateway_if_restore_fails(self):
        events = []
        class Coordinator:
            async def restore(self):
                raise RuntimeError("restore failed")
        async def noop():
            pass
        async def start_gateway():
            events.append("gateway")
        with self.assertRaises(RuntimeError):
            await initialize(noop, noop, noop, Coordinator(), start_gateway)
        self.assertEqual(events, [])


if __name__ == "__main__":
    unittest.main()

