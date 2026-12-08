"""Create and restore minimal agent profiles without copying credential files."""
import asyncio

from snapshot import build_snapshot, parse_snapshot


class CoordinatorError(RuntimeError):
    pass


class Coordinator:
    def __init__(self, profiles, store, redact, ensure_key=lambda name: None):
        self.profiles = profiles
        self.store = store
        self.redact = redact
        self.ensure_key = ensure_key
        self.lock = asyncio.Lock()

    async def current(self):
        profiles = await self.profiles.list_profiles()
        # Validate names before using them to build URL paths.
        preliminary = build_snapshot(profiles, {}, self.redact)
        souls = {}
        for record in preliminary["profiles"]:
            souls[record["name"]] = await self.profiles.get_soul(record["name"])
        return build_snapshot(profiles, souls, self.redact)

    async def save(self):
        snapshot = await self.current()
        for profile in snapshot["profiles"]:
            self.ensure_key(profile["name"])
        await self.store.write(snapshot)

    async def restore(self):
        saved = await self.store.read()
        if saved is None:
            current = await self.current()
            for profile in current["profiles"]:
                self.ensure_key(profile["name"])
            await self.store.write(current)
            return
        saved = parse_snapshot(saved, self.redact)
        listed = await self.profiles.list_profiles()
        default = next((p for p in listed if p.get("is_default")), {})
        existing = {item["name"]: item for item in (await self.current())["profiles"]}
        for record in saved["profiles"]:
            if record["name"] in existing:
                if existing[record["name"]] != record:
                    raise CoordinatorError("Existing profile differs from saved backup")
                continue
            inherit_model = (
                (default.get("model") or "") == record["model"]
                and (default.get("provider") or "") == record["provider"]
            )
            await self.profiles.create(record, inherit_model=inherit_model)
        current = {item["name"]: item for item in (await self.current())["profiles"]}
        for record in saved["profiles"]:
            if current.get(record["name"]) != record:
                raise CoordinatorError("Restored profile could not be verified")
        for name in current:
            self.ensure_key(name)

