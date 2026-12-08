"""Minimal private GitHub-backed storage for selected profile fields."""
import base64
import json
import re

from aiohttp import ClientError, ClientSession, ClientTimeout

from snapshot import SnapshotError, parse_snapshot

_REPOSITORY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}$")
_LIMIT = 512 * 1024
_PATH = "profiles/agents.json"


class StoreError(RuntimeError):
    pass


class GitHubStore:
    def __init__(self, *, repository, branch, token, api_base="https://api.github.com", redact=lambda value: value):
        if not _REPOSITORY.fullmatch(repository) or not branch or not token or len(branch) > 255:
            raise ValueError("Invalid repository, branch or token")
        self.repository = repository
        self.branch = branch
        self.token = token
        self.api_base = api_base.rstrip("/")
        self.redact = redact
        self.client = None

    async def start(self):
        self.client = ClientSession(
            headers={
                "Authorization": "Bearer " + self.token,
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            timeout=ClientTimeout(total=30),
            trust_env=False,
        )

    async def close(self):
        if self.client:
            await self.client.close()
            self.client = None

    async def _json(self, method, path, *, params=None, body=None, allow_missing=False):
        try:
            async with self.client.request(
                method, self.api_base + path, params=params, json=body, allow_redirects=False
            ) as response:
                if response.status == 404 and allow_missing:
                    return None
                if response.status < 200 or response.status >= 300:
                    raise StoreError("GitHub request failed (HTTP %d)" % response.status)
                if response.content_length and response.content_length > 2 * _LIMIT:
                    raise StoreError("GitHub response too large")
                raw = await response.content.read(2 * _LIMIT + 1)
                if len(raw) > 2 * _LIMIT:
                    raise StoreError("GitHub response too large")
                return json.loads(raw)
        except (ClientError, TimeoutError, ValueError) as exc:
            raise StoreError("GitHub request could not be completed") from exc

    async def _private_repository(self):
        repo = await self._json("GET", "/repos/" + self.repository)
        if not isinstance(repo, dict) or repo.get("private") is not True:
            raise StoreError("Backup repository must be private")

    async def _read_file(self):
        obj = await self._json(
            "GET", "/repos/" + self.repository + "/contents/" + _PATH,
            params={"ref": self.branch}, allow_missing=True,
        )
        if obj is None:
            return None, None
        if not isinstance(obj, dict) or obj.get("type") != "file" or obj.get("encoding") != "base64":
            raise StoreError("Invalid backup file")
        sha = obj.get("sha")
        if not isinstance(sha, str) or not sha:
            raise StoreError("Invalid backup revision")
        try:
            encoded = "".join(obj["content"].split())
            raw = base64.b64decode(encoded, validate=True)
            if len(raw) > _LIMIT:
                raise StoreError("Backup too large")
            snapshot = parse_snapshot(json.loads(raw), self.redact)
        except (ValueError, KeyError, TypeError, SnapshotError) as exc:
            raise StoreError("Invalid backup contents") from exc
        return snapshot, sha

    async def read(self):
        await self._private_repository()
        snapshot, _ = await self._read_file()
        return snapshot

    async def write(self, snapshot):
        try:
            validated = parse_snapshot(snapshot, self.redact)
        except SnapshotError as exc:
            raise StoreError("Invalid backup contents") from exc
        raw = json.dumps(validated, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(raw) > _LIMIT:
            raise StoreError("Backup too large")
        await self._private_repository()
        previous, sha = await self._read_file()
        if previous == validated:
            return
        if previous and previous["profiles"] and not validated["profiles"]:
            raise StoreError("Refusing to replace a nonempty backup with an empty backup")
        body = {
            "message": "Atualiza perfis de agentes Hermes",
            "branch": self.branch,
            "content": base64.b64encode(raw).decode("ascii"),
        }
        if sha:
            body["sha"] = sha
        await self._json("PUT", "/repos/" + self.repository + "/contents/" + _PATH, body=body)

