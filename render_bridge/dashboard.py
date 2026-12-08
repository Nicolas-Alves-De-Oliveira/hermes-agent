"""Small authenticated client for the dashboard on the local container."""
import json
import re
from urllib.parse import quote

from aiohttp import ClientError, ClientSession, ClientTimeout

_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


class DashboardError(RuntimeError):
    pass


class DashboardClient:
    def __init__(self, base, session_token):
        if not session_token:
            raise ValueError("Missing dashboard session token")
        self.base = base.rstrip("/")
        self.session_token = session_token
        self.client = None

    async def start(self):
        self.client = ClientSession(
            headers={"X-Hermes-Session-Token": self.session_token},
            timeout=ClientTimeout(total=60), trust_env=False,
        )

    async def close(self):
        if self.client:
            await self.client.close()
            self.client = None

    async def _request(self, method, path, body=None):
        try:
            async with self.client.request(
                method, self.base + path, json=body, allow_redirects=False
            ) as response:
                if response.status < 200 or response.status >= 300:
                    raise DashboardError("Dashboard request failed (HTTP %d)" % response.status)
                raw = await response.content.read(1024 * 1024 + 1)
                if len(raw) > 1024 * 1024:
                    raise DashboardError("Dashboard response too large")
                value = json.loads(raw)
                if not isinstance(value, dict) or value.get("ok") is False:
                    raise DashboardError("Dashboard refused profile operation")
                return value
        except (ClientError, TimeoutError, ValueError) as exc:
            raise DashboardError("Dashboard request could not be completed") from exc

    async def list_profiles(self):
        result = await self._request("GET", "/api/profiles")
        if not isinstance(result.get("profiles"), list):
            raise DashboardError("Invalid profile list")
        return result["profiles"]

    async def get_soul(self, name):
        if not isinstance(name, str) or not _NAME.fullmatch(name):
            raise DashboardError("Invalid profile name")
        result = await self._request("GET", "/api/profiles/" + quote(name, safe="") + "/soul")
        if not isinstance(result.get("content"), str):
            raise DashboardError("Invalid profile instructions")
        return result["content"]

    async def create(self, record, inherit_model=False):
        body = {
            "name": record["name"], "description": record["description"],
            "soul": record["soul"], "clone_from_default": True,
        }
        if record["model"] and record["provider"] and not inherit_model:
            body["model"] = record["model"]
            body["provider"] = record["provider"]
        result = await self._request("POST", "/api/profiles", body)
        if "model" in body and result.get("model_set") is False:
            raise DashboardError("Profile was created, but its model could not be assigned")

