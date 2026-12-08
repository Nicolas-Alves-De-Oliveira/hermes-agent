import copy
import unittest

from coordinator import Coordinator, CoordinatorError


class Dashboard:
    def __init__(self):
        self.profiles = {}

    async def list_profiles(self):
        return [{"name": "default", "is_default": True}] + [
            {"name": name, "description": record["description"],
             "model": record["model"], "provider": record["provider"]}
            for name, record in self.profiles.items()
        ]

    async def get_soul(self, name):
        return self.profiles[name]["soul"]

    async def create(self, record, inherit_model=False):
        self.profiles[record["name"]] = copy.deepcopy(record)


class Store:
    def __init__(self, saved=None):
        self.saved = copy.deepcopy(saved)

    async def read(self):
        return copy.deepcopy(self.saved)

    async def write(self, snapshot):
        self.saved = copy.deepcopy(snapshot)


class CoordinatorTests(unittest.IsolatedAsyncioTestCase):
    def record(self):
        return {"name": "lia", "description": "planner", "model": "auto:smart",
                "provider": "custom", "soul": "Plan"}

    async def test_saves_and_restores_profiles(self):
        dashboard = Dashboard()
        dashboard.profiles["lia"] = self.record()
        store = Store()
        coordinator = Coordinator(dashboard, store, lambda text: text)
        await coordinator.save()
        self.assertEqual(store.saved["profiles"], [self.record()])
        fresh = Dashboard()
        await Coordinator(fresh, store, lambda text: text).restore()
        self.assertEqual(fresh.profiles["lia"], self.record())

    async def test_existing_conflicting_profile_fails_without_overwriting_it(self):
        snapshot = {"version": 1, "profiles": [self.record()]}
        dashboard = Dashboard()
        record = self.record()
        record["soul"] = "Do not overwrite"
        dashboard.profiles["lia"] = record
        with self.assertRaises(CoordinatorError):
            await Coordinator(dashboard, Store(snapshot), lambda text: text).restore()
        self.assertEqual(dashboard.profiles["lia"]["soul"], "Do not overwrite")

    async def test_missing_backup_does_not_destroy_local_profiles(self):
        dashboard = Dashboard()
        dashboard.profiles["lia"] = self.record()
        store = Store()
        await Coordinator(dashboard, store, lambda text: text).restore()
        self.assertIn("lia", dashboard.profiles)
        self.assertEqual(store.saved["profiles"], [self.record()])

    async def test_missing_backup_initializes_empty_storage_before_ready(self):
        store = Store()
        await Coordinator(Dashboard(), store, lambda text: text).restore()
        self.assertEqual(store.saved, {"version": 1, "profiles": []})

    async def test_creates_profile_key_before_backup_and_after_restore(self):
        dashboard = Dashboard()
        dashboard.profiles["lia"] = self.record()
        seen = []
        store = Store()
        await Coordinator(dashboard, store, lambda text: text, ensure_key=seen.append).save()
        self.assertEqual(seen, ["lia"])
        seen.clear()
        fresh = Dashboard()
        await Coordinator(fresh, store, lambda text: text, ensure_key=seen.append).restore()
        self.assertEqual(seen, ["lia"])


if __name__ == "__main__":
    unittest.main()

